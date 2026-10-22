"""Business orchestration: requirements, DAG, dispatch, review, and handoff."""

from __future__ import annotations

import os
import shlex
import subprocess
import uuid

from conductor.adapters.base import WorkerHandle, build_envelope, parse_delivery, render_prompt
from conductor.adapters.herdr import CliHerdrBackend
from conductor.adapters.registry import AdapterRegistry, ref_prefix, ref_target
from conductor.config import ConductorConfig, load_or_create_config, resolve_herdr_bin
from conductor.context import BrainContext, brain_id_for
from conductor.errors import ConductorError
from conductor.idempotency import IdempotencyStore
from conductor.ledger import Ledger
from conductor.models import PRIORITIES, REQUIREMENT_STATUSES, check_id
from conductor.planner import ready_ids, topo_sort
from conductor.review.policy import (
    assert_reviewer_separated,
    build_review_brief,
    normalize_findings,
    prepare_evidence,
)


def default_command_runner(command: str, cwd: str) -> tuple[int, str]:
    args = shlex.split(command, posix=(os.name != "nt"))
    if not args:
        raise ConductorError("invalid_args", "空命令")
    completed = subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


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


class Gateway:
    def __init__(self, context: BrainContext, ledger: Ledger, registry: AdapterRegistry, config: ConductorConfig, command_runner=None):
        self.context = context
        self.ledger = ledger
        self.registry = registry
        self.config = config
        self.command_runner = command_runner or default_command_runner
        self.connected = False
        self.idempotency = IdempotencyStore(ledger, context.owner_scope)

    def connect(self) -> dict:
        if self.context.session_binding != "user_bound" or not self.context.session_id:
            raise ConductorError("session_unbound", "需要显式 user_bound session_id，变更工具才会放行")
        self.ledger.register_brain(self.context.public())
        self.connected = True
        return {"connected": True, **self.context.public()}

    def describe(self) -> dict:
        return {
            "server": "conductor",
            "version": "0.1.0",
            "connected": self.connected,
            "brain": self.context.public(),
            "policy": self.config.public(),
            "executors": self.registry.executor_names(),
            "reviewers": self.registry.reviewer_names(),
            "brains": self.ledger.list_brains() if self.connected else [],
        }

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
            )
            self.ledger.archive_plan(plan_revision, payload)
            return result

        return self.idempotency.run("plan_apply", request_id, payload, effect)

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

    def dispatch(self, request_id: str, task_id: str, executor_override: str | None = None) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        payload = {"task_id": task_id, "executor_override": executor_override}

        def effect():
            self.ledger.promote_ready()
            task = self._require_task(task_id)
            self._need_task_write(task)
            executor_ref = executor_override or task["executor"]
            self.registry.executor_for(executor_ref)
            assert_reviewer_separated(executor_ref, task["reviewer"])
            token = uuid.uuid4().hex
            self.ledger.try_claim(task_id, token, self.config.single_active_worker)
            try:
                return self._send(task, executor_ref, token, request_id)
            except Exception:
                self.ledger.release_claim(task_id, token)
                raise

        return self.idempotency.run("dispatch", request_id, payload, effect)

    def status(self, task_id: str | None = None) -> dict:
        self._need_connect()
        if task_id:
            check_id(task_id, "task_id")
            task = self._sync(self._require_task(task_id))
            return {"tasks": [self._public_task(task)]}
        self._sync_all()
        return {"tasks": [self._public_task(task) for task in self.ledger.list_tasks()]}

    def delivery_get(self, task_id: str) -> dict:
        self._need_connect()
        check_id(task_id, "task_id")
        self._sync(self._require_task(task_id))
        found = self.ledger.latest_delivery(task_id)
        if found is None:
            raise ConductorError("delivery_missing", "执行器还没有可解析的交付")
        attempt, delivery = found
        return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "delivery": delivery}

    def review_start(self, request_id: str, task_id: str, reviewer_ref: str | None = None) -> dict:
        self._need_write()
        check_id(task_id, "task_id")

        def effect():
            task = self._require_task(task_id)
            self._need_task_write(task)
            if task["status"] != "completed":
                raise ConductorError("review_state", f"任务是 {task['status']}，只有 completed 可以开始验收")
            found = self.ledger.latest_delivery(task_id)
            if found is None:
                raise ConductorError("delivery_missing", "没有交付物，不能验收")
            attempt, delivery = found
            reviewer = reviewer_ref or task["reviewer"]
            self.registry.ensure_reviewer(reviewer)
            assert_reviewer_separated(attempt["executor_ref"], reviewer)
            brief = build_review_brief(
                task=task,
                attempt=attempt,
                delivery=delivery,
                criteria=task["acceptance_criteria"],
            )
            draft = self._spawn_reviewer(reviewer, brief)
            review_id = f"{task_id}-r{uuid.uuid4().hex[:8]}"
            self.ledger.insert_review(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "attempt_id": attempt["attempt_id"],
                    "reviewer_ref": reviewer,
                    "status": "pending",
                    "draft_text": draft,
                }
            )
            self.ledger.set_task_status(task_id, "in_review")
            return {
                "task_id": task_id,
                "review_id": review_id,
                "status": "in_review",
                "reviewer_ref": reviewer,
                "brief": draft,
            }

        return self.idempotency.run(
            "review_start",
            request_id,
            {"task_id": task_id, "reviewer_ref": reviewer_ref},
            effect,
        )

    def review_submit(self, request_id: str, task_id: str, decision: str, evidence, findings) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        if decision not in {"accept", "reject"}:
            raise ConductorError("invalid_args", "decision 只能是 accept 或 reject")

        def effect():
            task = self._require_task(task_id)
            self._need_task_write(task)
            if task["status"] != "in_review":
                raise ConductorError("review_state", f"任务是 {task['status']}，不能提交验收")
            review = self.ledger.latest_review(task_id)
            if review is None or review["status"] != "pending":
                raise ConductorError("review_state", "没有待提交的验收")
            normalized_findings = normalize_findings(findings)
            if decision == "reject" and not normalized_findings:
                raise ConductorError("invalid_args", "reject 至少要有一条 finding")
            normalized_evidence = prepare_evidence(self._execute_allowlisted(evidence), decision=decision)
            if decision == "accept":
                self.ledger.finish_review(review["review_id"], "passed", normalized_findings, normalized_evidence)
                self.ledger.set_task_status(task_id, "accepted", blocked_reason=None)
                unlocked = self.ledger.promote_ready()
                return {
                    "task_id": task_id,
                    "status": "accepted",
                    "review_status": "passed",
                    "ready": unlocked,
                }
            self.ledger.finish_review(review["review_id"], "failed", normalized_findings, normalized_evidence)
            self.ledger.set_task_status(task_id, "rework")
            return {"task_id": task_id, "status": "rework", "review_status": "failed"}

        return self.idempotency.run(
            "review_submit",
            request_id,
            {"task_id": task_id, "decision": decision, "evidence": evidence, "findings": findings},
            effect,
        )

    def rework(self, request_id: str, task_id: str) -> dict:
        self._need_write()
        check_id(task_id, "task_id")

        def effect():
            task = self._require_task(task_id)
            self._need_task_write(task)
            if task["status"] != "rework":
                raise ConductorError("review_state", "只有验收失败的任务可以整改")
            if task["rework_count"] >= task["rework_limit"]:
                raise ConductorError("rework_limit", "已达到整改次数上限")
            seq = self.ledger.next_seq(task_id)
            attempt_id = f"{task_id}-a{seq}"
            self.ledger.insert_attempt(
                {
                    "attempt_id": attempt_id,
                    "task_id": task_id,
                    "seq": seq,
                    "request_id": request_id,
                    "executor_ref": task["executor"],
                    "prompt_snapshot": "",
                    "status": "queued",
                }
            )
            updated = self.ledger.set_task_status(
                task_id,
                "ready",
                rework_count=task["rework_count"] + 1,
                blocked_reason=None,
            )
            return {
                "task_id": task_id,
                "status": updated["status"],
                "attempt_id": attempt_id,
                "rework_count": updated["rework_count"],
            }

        return self.idempotency.run("rework", request_id, {"task_id": task_id}, effect)

    def cancel(self, request_id: str, task_id: str) -> dict:
        self._need_write()
        check_id(task_id, "task_id")

        def effect():
            task = self._require_task(task_id)
            self._need_task_write(task)
            if task["status"] == "accepted":
                raise ConductorError("illegal_transition", "已验收的任务不能取消")
            self.ledger.release_claim(task_id, task["dispatch_claim"] or "")
            updated = self.ledger.set_task_status(task_id, "cancelled")
            return {"task_id": task_id, "status": updated["status"]}

        return self.idempotency.run("cancel", request_id, {"task_id": task_id}, effect)

    def handoff(self, request_id: str, to_host: str, to_owner: str, to_session_id: str, task_id: str | None = None) -> dict:
        self._need_write()
        if to_host not in {"codex", "dsh", "pi", "workbuddy"}:
            raise ConductorError("invalid_args", "未知目标 host")
        if not to_owner or not to_session_id:
            raise ConductorError("invalid_args", "handoff 需要目标 owner 和 session_id")
        if task_id:
            check_id(task_id, "task_id")

        def effect():
            if task_id:
                task = self._require_task(task_id)
                self._need_task_write(task)
            else:
                for task in self.ledger.list_tasks():
                    if task["status"] == "cancelled":
                        continue
                    self._need_task_write(task)
            target = brain_id_for(self.context.project_id, to_host, to_owner, to_session_id)
            saved = self.ledger.add_handoff(self.context.brain_id, target, task_id)
            return saved

        return self.idempotency.run(
            "handoff",
            request_id,
            {
                "to_host": to_host,
                "to_owner": to_owner,
                "to_session_id": to_session_id,
                "task_id": task_id,
            },
            effect,
        )

    def audit_export(self) -> dict:
        self._need_connect()
        self._sync_all()
        return {"markdown": self._render_audit()}

    def _send(self, task: dict, executor_ref: str, token: str, request_id: str) -> dict:
        latest = self.ledger.latest_attempt(task["task_id"])
        if latest and latest["status"] == "queued":
            attempt_id = latest["attempt_id"]
            seq = latest["seq"]
        else:
            seq = self.ledger.next_seq(task["task_id"])
            attempt_id = f"{task['task_id']}-a{seq}"
        prompt, handle, dispatch_ref = self._prompt_worker(
            task,
            attempt_id,
            executor_ref,
            role="exec",
        )
        self.ledger.commit_running(
            task["task_id"],
            token,
            {
                "attempt_id": attempt_id,
                "seq": seq,
                "request_id": request_id,
                "executor_ref": executor_ref,
                "prompt_snapshot": prompt,
                "agent_name": handle.name,
                "pane_id": handle.pane_id,
                "dispatch_ref": dispatch_ref,
            },
        )
        return {
            "task_id": task["task_id"],
            "attempt_id": attempt_id,
            "status": "running",
            "executor": executor_ref,
            "dispatch_ref": dispatch_ref,
        }

    def _prompt_worker(self, task: dict, attempt_id: str, executor_ref: str, role: str):
        requirement_ids = self.ledger.linked_requirements(task["task_id"]) or ["unlinked"]
        envelope = build_envelope(
            task_id=task["task_id"],
            attempt_id=attempt_id,
            requirement_ids=requirement_ids,
            goal=task["description"] or task["title"],
            scope=task["scope"],
            out_of_scope=task["out_of_scope"],
            acceptance_criteria=task["acceptance_criteria"],
            executor=executor_ref,
        )
        prompt = render_prompt(envelope)
        adapter = self.registry.executor_for(executor_ref)
        if ref_prefix(executor_ref) == "intercom":
            peer = ref_target(executor_ref)
            dispatch_ref = adapter.send(peer, prompt)
            handle = WorkerHandle(peer, "intercom", "", str(self.context.project_path), "intercom")
            return prompt, handle, dispatch_ref
        handle = adapter.open_for(
            project_id=self.context.project_id,
            cwd=str(self.context.project_path),
            ref=executor_ref,
            role=role,
        )
        dispatch_ref = adapter.dispatch_attempt(handle, prompt)
        return prompt, handle, dispatch_ref

    def _spawn_reviewer(self, reviewer_ref: str, brief: str) -> str:
        prefix = ref_prefix(reviewer_ref)
        target = ref_target(reviewer_ref)
        if prefix == "acp":
            return self.registry.acp.run(brief)["draft"]
        if prefix == "codex" and target != "pane":
            return brief
        if prefix == "codex":
            name = f"cond-{self.context.project_id[:8]}-review-codex"
            self.registry.herdr.ensure_worker(
                workspace=f"cond-{self.context.project_id[:8]}",
                worker_name=name,
                kind="codex",
                cwd=str(self.context.project_path),
                launch_cmd="codex",
                use_shell_launch=False,
            )
            self.registry.herdr.prompt(name, brief)
            return brief
        adapter = self.registry.executor_for(reviewer_ref)
        handle = adapter.open_for(
            project_id=self.context.project_id,
            cwd=str(self.context.project_path),
            ref=reviewer_ref,
            role="review",
        )
        adapter.dispatch_attempt(handle, brief)
        return brief

    def _sync_all(self) -> None:
        for task in self.ledger.list_tasks():
            if task["status"] in {"dispatched", "running", "blocked"}:
                self._sync(task)

    def _sync(self, task: dict) -> dict:
        if task["status"] not in {"dispatched", "running", "blocked"}:
            return task
        attempt = self.ledger.latest_attempt(task["task_id"])
        if attempt is None:
            return task
        adapter = self.registry.executor_for(attempt["executor_ref"])
        try:
            if ref_prefix(attempt["executor_ref"]) == "intercom":
                peer = ref_target(attempt["executor_ref"])
                text = adapter.collect_text(peer)
                runtime = adapter.poll(peer)
            else:
                handle = WorkerHandle(
                    name=attempt["agent_name"] or "",
                    kind=getattr(adapter, "kind", ""),
                    pane_id=attempt["pane_id"] or "",
                    cwd=str(self.context.project_path),
                    harness=getattr(adapter, "harness", ""),
                )
                text = adapter.collect_text(handle)
                runtime = adapter.poll(handle)
        except ConductorError as exc:
            self.ledger.set_mirror(task["task_id"], "unknown", exc.code)
            return self._require_task(task["task_id"])
        self.ledger.set_mirror(task["task_id"], runtime, None)
        try:
            delivery = parse_delivery(text) if text else None
        except ConductorError:
            self._move_blocked(task, "delivery_unparseable")
            self._notify(task["task_id"], "delivery_unparseable")
            return self._require_task(task["task_id"])
        if delivery is not None:
            self._complete(task, attempt, delivery)
            return self._require_task(task["task_id"])
        if runtime == "blocked":
            self._move_blocked(task, "herdr_blocked")
            self._notify(task["task_id"], "herdr_blocked")
        elif runtime in {"working", "running"} and task["status"] == "blocked":
            self.ledger.set_task_status(task["task_id"], "running", blocked_reason=None)
        elif runtime in {"working", "running"} and task["status"] == "dispatched":
            self.ledger.set_task_status(task["task_id"], "running")
        return self._require_task(task["task_id"])

    def _complete(self, task: dict, attempt: dict, delivery: dict) -> None:
        current = self._require_task(task["task_id"])["status"]
        if current == "blocked":
            self.ledger.set_task_status(task["task_id"], "running", blocked_reason=None)
            current = "running"
        if current == "dispatched":
            self.ledger.set_task_status(task["task_id"], "running")
            current = "running"
        if current == "running":
            self.ledger.save_delivery(attempt["attempt_id"], delivery)
            self.ledger.set_task_status(task["task_id"], "completed", blocked_reason=None)

    def _move_blocked(self, task: dict, reason: str) -> None:
        current = task["status"]
        if current == "dispatched":
            self.ledger.set_task_status(task["task_id"], "running")
            current = "running"
        if current == "running":
            self.ledger.set_task_status(task["task_id"], "blocked", blocked_reason=reason)
        elif current == "blocked":
            self.ledger.set_blocked_reason(task["task_id"], reason)

    def _notify(self, task_id: str, reason: str) -> None:
        try:
            self.registry.herdr.notify("conductor", f"{task_id} {reason}")
        except Exception:
            return

    def _execute_allowlisted(self, evidence):
        if evidence is None:
            return []
        if not isinstance(evidence, list):
            return evidence
        prepared = []
        for item in evidence:
            if not isinstance(item, dict) or not item.get("execute"):
                prepared.append(item)
                continue
            copied = dict(item)
            command = copied.get("command")
            if not isinstance(command, str) or command not in self.config.review_commands:
                raise ConductorError("allowlist_rejected", "要代跑的命令必须完整出现在 review_commands")
            code, text = self.command_runner(command, str(self.context.project_path))
            digest = uuid.uuid4().hex[:8]
            path = self.ledger.root / "artifacts" / f"review-{digest}.log"
            path.write_text(text, encoding="utf-8")
            copied["exit_code"] = code
            copied["path"] = str(path)
            copied.pop("execute", None)
            prepared.append(copied)
        return prepared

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
            },
            {"task_id", "title", "description", "scope", "acceptance_criteria", "requirement_ids"},
            "task",
        )
        criteria = data["acceptance_criteria"]
        if not isinstance(criteria, list) or not criteria or not all(isinstance(item, str) and item.strip() for item in criteria):
            raise ConductorError("invalid_args", "acceptance_criteria 至少要有一条非空字符串")
        requirement_ids = data["requirement_ids"]
        if not isinstance(requirement_ids, list) or not requirement_ids:
            raise ConductorError("invalid_args", "任务至少关联一个需求")
        requirement_ids = [check_id(item, "requirement_id") for item in requirement_ids]
        executor = data.get("executor") or self.config.default_executor
        reviewer = data.get("reviewer") or self.config.default_reviewer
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
            "status": task["status"],
            "executor": task["executor"],
            "reviewer": task["reviewer"],
            "owner_brain_id": task["owner_brain_id"],
            "rework_count": task["rework_count"],
            "rework_limit": task["rework_limit"],
            "blocked_reason": task["blocked_reason"],
            "requirement_ids": self.ledger.linked_requirements(task["task_id"]),
            "herdr_status": mirror.get("herdr_status"),
            "attempt": public_attempt,
        }

    def _render_audit(self) -> str:
        lines = [
            "# Conductor 审计",
            "",
            f"- 项目: `{self.context.project_path}`",
            f"- 项目 ID: `{self.context.project_id}`",
            "",
            "## 需求",
        ]
        tasks = {task["task_id"]: task for task in self.ledger.list_tasks()}
        for requirement in self.ledger.list_requirements():
            public = self._public_requirement(requirement)
            lines.append(
                f"- `{public['requirement_id']}` [{public['status']}] {public['title']}（优先级 {public['priority']}）"
            )
            for task_id in public["task_ids"]:
                status = tasks.get(task_id, {}).get("status", "missing")
                lines.append(f"  - 任务 `{task_id}`：{status}")
        lines.extend(["", "## 依赖"])
        edges = self.ledger.list_edges()
        if not edges:
            lines.append("- （无）")
        for edge in edges:
            lines.append(f"- `{edge['from_task']}` -[{edge['edge_type']}]-> `{edge['to_task']}`")
        lines.extend(["", "## 任务"])
        for task in self.ledger.list_tasks():
            lines.append(f"### {task['task_id']} · {task['status']}")
            lines.append("")
            lines.append(task["title"])
            lines.append("")
            lines.append(f"- 执行器: `{task['executor']}`")
            lines.append(f"- 验收者: `{task['reviewer']}`")
            lines.append(f"- 主控: `{task['owner_brain_id']}`")
            for attempt in self.ledger.list_attempts(task["task_id"]):
                lines.append(
                    f"- 尝试 {attempt['seq']} `{attempt['attempt_id']}` {attempt['status']}，执行器 `{attempt['executor_ref']}`"
                )
                delivery = self.ledger.get_delivery_by_attempt(attempt["attempt_id"])
                if delivery:
                    lines.append(f"  - 交付: {delivery['summary']}")
            for review in self.ledger.list_reviews(task["task_id"]):
                lines.append(f"- 验收 `{review['review_id']}` {review['status']}，验收者 `{review['reviewer_ref']}`")
                for finding in review["findings"]:
                    lines.append(f"  - 发现 [{finding['severity']}] {finding['message']}")
        lines.extend(["", "## Handoff"])
        handoffs = self.ledger.list_handoffs()
        if not handoffs:
            lines.append("- （无）")
        for handoff in handoffs:
            target = handoff["task_id"] or "整个项目"
            lines.append(f"- `{handoff['from_brain_id']}` -> `{handoff['to_brain_id']}`：{target}")
        lines.append("")
        return "\n".join(lines)

    def _require_task(self, task_id: str) -> dict:
        task = self.ledger.get_task(task_id)
        if task is None:
            raise ConductorError("not_found", f"任务不存在: {task_id}")
        return task

    def _need_connect(self) -> None:
        if not self.connected:
            raise ConductorError("not_connected", "先调用 conductor_connect")

    def _need_write(self) -> None:
        self._need_connect()
        if not self.context.can_mutate():
            raise ConductorError("access_denied", "当前连接不能修改账本")

    def _need_task_write(self, task: dict) -> None:
        self._need_write()
        if task["owner_brain_id"] == self.context.brain_id:
            return
        if self.ledger.has_handoff(self.context.brain_id, task["task_id"]):
            return
        raise ConductorError("not_owner", "任务属于其他主控；需要 handoff 后才能派发或验收")

    @staticmethod
    def _text(value, label: str, allow_empty: bool = False) -> str:
        if not isinstance(value, str):
            raise ConductorError("invalid_args", f"{label} 必须是字符串")
        if not allow_empty and not value.strip():
            raise ConductorError("invalid_args", f"{label} 不能为空")
        return value

    @staticmethod
    def _unique(values: list[str], label: str) -> None:
        if len(values) != len(set(values)):
            raise ConductorError("invalid_args", f"{label} 重复")


def build_gateway(
    context: BrainContext,
    *,
    backend=None,
    intercom=None,
    acp_runner=None,
    command_runner=None,
) -> Gateway:
    ledger = Ledger(context.project_path)
    config = load_or_create_config(ledger.root / "config.toml")
    config.herdr_bin = resolve_herdr_bin(config.herdr_bin)
    env_pane = os.environ.get("CONDUCTOR_HERDR_PANE")
    if env_pane:
        config.herdr_pane = env_pane
    if backend is None:
        backend = CliHerdrBackend(
            command=[config.herdr_bin],
            pane_id=config.herdr_pane,
            cwd=str(context.project_path),
        )
    registry = AdapterRegistry(backend, config, intercom=intercom, acp_runner=acp_runner)
    return Gateway(context, ledger, registry, config, command_runner=command_runner)
