"""Planning, requirement normalization, dependency updates, and public projections."""

from __future__ import annotations

import json

from conductor.errors import ConductorError
from conductor.models import PRIORITIES, REQUIREMENT_STATUSES, check_id, load_schema, validate_schema
from conductor.planner import ready_ids, topo_sort
from conductor.review.policy import assert_reviewer_separated


def _object(raw, allowed: set[str], required: set[str], label: str) -> dict:
    if not isinstance(raw, dict):
        raise ConductorError("invalid_args", f"{label} 必须是对象")
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ConductorError("unknown_field", f"{label} 含未知字段: {', '.join(extra)}")
    missing = sorted(key for key in required if key not in raw)
    if missing:
        raise ConductorError("missing_field", f"{label} 缺少字段: {', '.join(missing)}")
    return raw


class GatewayPlanningMixin:
    def requirement_list(self) -> dict:
        self._need_connect()
        return {"requirements": [self._public_requirement(item) for item in self.ledger.list_requirements()]}

    def requirement_upsert(self, request_id: str, fields: dict) -> dict:
        self._need_write()
        normalized = self._normalize_requirement(fields)
        payload = {"requirement": normalized}

        def effect():
            saved = self.ledger.upsert_requirement(normalized)
            return self._public_requirement(saved)

        return self.idempotency.run("requirement_upsert", request_id, payload, effect)

    def requirement_link_task(self, request_id: str, requirement_id: str, task_id: str) -> dict:
        self._need_write()
        check_id(requirement_id, "requirement_id")
        check_id(task_id, "task_id")
        task = self._require_task(task_id)
        self._need_task_write(task)

        def effect():
            self.ledger.link_task(requirement_id, task_id)
            return {"requirement_id": requirement_id, "task_id": task_id, "linked": True}

        return self.idempotency.run(
            "requirement_link_task",
            request_id,
            {"requirement_id": requirement_id, "task_id": task_id},
            effect,
        )

    def plan_apply(self, request_id: str, plan_revision: str, requirements, tasks, edges) -> dict:
        self._need_write()
        check_id(plan_revision, "plan_revision")
        normalized = self._normalize_plan(requirements, tasks, edges)
        payload = {"plan_revision": plan_revision, **normalized}

        def effect():
            result = self.ledger.apply_plan(
                owner_brain_id=self.context.brain_id,
                plan_revision=plan_revision,
                requirements=normalized["requirements"],
                tasks=normalized["tasks"],
                edges=normalized["edges"],
                rework_limit=self.config.rework_limit,
                infra_retry_limit=self.config.infra_retry_limit,
            )
            self.ledger.archive_plan(plan_revision, payload)
            return result

        return self.idempotency.run("plan_apply", request_id, payload, effect)

    def dependencies_update(
        self,
        request_id: str,
        task_id: str,
        expected_blockers: list[str],
        blockers: list[str],
        reason: str,
    ) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        for label, values in (("expected_blockers", expected_blockers), ("blockers", blockers)):
            if not isinstance(values, list) or len(values) > 1024:
                raise ConductorError("invalid_args", f"{label} 必须是不超过 1024 项的任务 ID 数组")
            for value in values:
                check_id(value, label)
            self._unique(values, label)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 8192:
            raise ConductorError("invalid_args", "依赖调整需要非空且不超过 8192 字符的原因")
        expected, desired = sorted(expected_blockers), sorted(blockers)

        def check(current):
            self._check_config_current()
            self._need_task_write(self._require_task(task_id))
            for source in sorted(set(current) | set(desired)):
                upstream = self._require_task(source)
                self._need_task_write(upstream)
                if source not in desired:
                    self._check_dependency_removal(upstream)

        def effect():
            return self.ledger.update_dependencies(task_id, expected, desired, self.context.brain_id, reason, check)

        return self.idempotency.run(
            "dependencies_update",
            request_id,
            {"task_id": task_id, "expected_blockers": expected, "blockers": desired, "reason": reason},
            effect,
        )

    def _check_dependency_removal(self, task):
        if task["status"] in {"dispatched", "running", "blocked", "cancelling"} or task["dispatch_claim"]:
            raise ConductorError("dependency_source_busy", "前置任务仍有执行、审批或取消占位；先跟踪原尝试排空")
        attempt = self.ledger.latest_attempt(task["task_id"])
        if not attempt:
            return
        runtime = json.loads(attempt.get("runtime_json") or "{}")
        if runtime.get("dispatch_state") in {"sending", "unknown"}:
            raise ConductorError("dependency_source_busy", "前置任务派发结果未知；保留原依赖")
        adapter = self.registry.executor_for(attempt["executor_ref"])
        if not runtime.get("agent_name"):
            if runtime.get("dispatch_state") not in {"prepared", "not_delivered"}:
                raise ConductorError("dependency_source_busy", "无法核验前置任务是否已排空")
            return
        if adapter.poll(self._handle(attempt, runtime)) not in {"idle", "done", "failed", "cancelled"}:
            raise ConductorError("dependency_source_busy", "前置任务原生执行尚未结束；保留原依赖")
        if hasattr(adapter, "failure_evidence"):
            try:
                state = adapter.failure_evidence(self._handle(attempt, runtime))["state"]
            except ConductorError as exc:
                if exc.code == "retry_not_drained":
                    raise ConductorError("dependency_source_busy", "前置任务仍有待消费请求；保留原依赖") from exc
                raise
            if (
                state.get("drained") is not True
                or state.get("status") not in {"completed", "failed", "cancelled"}
                or state.get("pending_approval_ids") != []
                or state.get("pending_approvals") != []
            ):
                raise ConductorError("dependency_source_busy", "前置任务尚未明确排空或仍有审批；保留原依赖")

    def graph_get(self) -> dict:
        self._need_connect()
        self._sync_all()
        self.ledger.promote_ready()
        tasks = self.ledger.list_tasks()
        edges = self.ledger.list_edges()
        return {
            "tasks": [self._public_task(task) for task in tasks],
            "edges": [
                {"from_task": edge["from_task"], "to_task": edge["to_task"], "edge_type": edge["edge_type"]}
                for edge in edges
            ],
            "ready": ready_ids(tasks, edges),
            "order": topo_sort(tasks, edges),
            "requirements": [self._public_requirement(item) for item in self.ledger.list_requirements()],
        }

    def _normalize_plan(self, requirements, tasks, edges) -> dict:
        if not isinstance(requirements, list) or not isinstance(tasks, list) or not isinstance(edges, list):
            raise ConductorError("invalid_args", "requirements、tasks、edges 都必须是数组")
        if not requirements and not tasks and not edges:
            raise ConductorError("invalid_args", "计划不能为空")
        normalized_requirements = [self._normalize_requirement(item) for item in requirements]
        normalized_tasks = [self._normalize_task(item) for item in tasks]
        normalized_edges = [self._normalize_edge(item) for item in edges]
        self._unique([item["requirement_id"] for item in normalized_requirements], "requirement_id")
        self._unique([item["task_id"] for item in normalized_tasks], "task_id")
        return {
            "requirements": normalized_requirements,
            "tasks": normalized_tasks,
            "edges": normalized_edges,
        }

    def _normalize_requirement(self, raw: dict) -> dict:
        data = _object(
            raw,
            {"requirement_id", "title", "description", "priority", "status", "parent_id"},
            {"requirement_id", "title", "description", "priority", "status"},
            "requirement",
        )
        parent_id = data.get("parent_id")
        if parent_id is not None:
            check_id(parent_id, "parent_id")
        if data["priority"] not in PRIORITIES:
            raise ConductorError("invalid_args", "priority 只能是 p0、p1、p2 或 p3")
        if data["status"] not in REQUIREMENT_STATUSES:
            raise ConductorError("invalid_args", "需求状态无效")
        title = self._text(data["title"], "title")
        description = self._text(data.get("description", ""), "description", allow_empty=True)
        return {
            "requirement_id": check_id(data["requirement_id"], "requirement_id"),
            "title": title,
            "description": description,
            "priority": data["priority"],
            "status": data["status"],
            "parent_id": parent_id,
        }

    def _normalize_task(self, raw: dict) -> dict:
        data = _object(
            raw,
            {
                "task_id",
                "title",
                "description",
                "scope",
                "out_of_scope",
                "acceptance_criteria",
                "requirement_ids",
                "executor",
                "reviewer",
                "task_type",
                "inputs",
                "media_spec",
            },
            {"task_id", "title", "description", "scope", "acceptance_criteria", "requirement_ids"},
            "task",
        )
        validate_schema(load_schema("tasks.json"), data, "task")
        criteria = data["acceptance_criteria"]
        if not isinstance(criteria, list) or not criteria or not all(isinstance(item, str) and item.strip() for item in criteria):
            raise ConductorError("invalid_args", "acceptance_criteria 至少要有一条非空字符串")
        requirement_ids = data["requirement_ids"]
        if not isinstance(requirement_ids, list) or not requirement_ids:
            raise ConductorError("invalid_args", "任务至少关联一个需求")
        requirement_ids = [check_id(item, "requirement_id") for item in requirement_ids]
        executor = data.get("executor") or self.config.default_executor
        reviewer = data.get("reviewer") or self._default_reviewer()
        self.registry.executor_for(executor)
        self.registry.ensure_reviewer(reviewer)
        assert_reviewer_separated(executor, reviewer)
        return {
            "task_id": check_id(data["task_id"], "task_id"),
            "title": self._text(data["title"], "title"),
            "description": self._text(data["description"], "description", allow_empty=True),
            "scope": self._text(data["scope"], "scope", allow_empty=True),
            "out_of_scope": self._text(data.get("out_of_scope", ""), "out_of_scope", allow_empty=True),
            "acceptance_criteria": [item.strip() for item in criteria],
            "requirement_ids": requirement_ids,
            "executor": executor,
            "reviewer": reviewer,
            "task_type": data.get("task_type") or "code",
            "inputs": data.get("inputs") or [],
            "media_spec": data.get("media_spec") or {},
        }

    def _normalize_edge(self, raw: dict) -> dict:
        data = _object(
            raw,
            {"from_task", "to_task", "edge_type"},
            {"from_task", "to_task"},
            "edge",
        )
        edge_type = data.get("edge_type", "blocks")
        if edge_type not in {"blocks", "soft"}:
            raise ConductorError("invalid_args", "edge_type 只能是 blocks 或 soft")
        return {
            "from_task": check_id(data["from_task"], "from_task"),
            "to_task": check_id(data["to_task"], "to_task"),
            "edge_type": edge_type,
        }

    def _public_requirement(self, requirement: dict) -> dict:
        linked = self.ledger.linked_tasks(requirement["requirement_id"])
        tasks = {task["task_id"]: task for task in self.ledger.list_tasks()}
        closable = bool(linked) and all(tasks.get(task_id, {}).get("status") == "accepted" for task_id in linked)
        return {
            "requirement_id": requirement["requirement_id"],
            "parent_id": requirement["parent_id"],
            "title": requirement["title"],
            "description": requirement["description"],
            "priority": requirement["priority"],
            "status": requirement["status"],
            "task_ids": linked,
            "closable": closable,
        }

    def _public_task(self, task: dict) -> dict:
        attempt = self.ledger.latest_attempt(task["task_id"])
        mirror = self.ledger.get_mirror(task["task_id"]) or {}
        runtime = (
            self._failure_runtime(attempt)
            if attempt and task["status"] == "failed"
            else json.loads((attempt or {}).get("runtime_json") or "{}")
        )
        public_attempt = None
        if attempt is not None:
            public_attempt = {
                "attempt_id": attempt["attempt_id"],
                "seq": attempt["seq"],
                "status": attempt["status"],
                "executor_ref": attempt["executor_ref"],
                "agent_name": attempt["agent_name"],
                "pane_id": attempt["pane_id"],
            }
        return {
            "task_id": task["task_id"],
            "title": task["title"],
            "task_type": task.get("task_type") or "code",
            "inputs": task.get("inputs") or [],
            "media_spec": task.get("media_spec") or {},
            "status": task["status"],
            "executor": task["executor"],
            "reviewer": task["reviewer"],
            "owner_brain_id": task["owner_brain_id"],
            "rework_count": task["rework_count"],
            "rework_limit": task["rework_limit"],
            "infra_retry_count": task["infra_retry_count"],
            "infra_retry_limit": task["infra_retry_limit"],
            "blocked_reason": task["blocked_reason"],
            "requirement_ids": self.ledger.linked_requirements(task["task_id"]),
            "herdr_status": mirror.get("herdr_status"),
            "runtime": runtime,
            "attempt": public_attempt,
            "failure_assessment": self.ledger.latest_failure_assessment(attempt["attempt_id"]) if attempt else None,
        }
