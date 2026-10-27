"""Business orchestration: requirements, DAG, dispatch, review, and handoff."""

from __future__ import annotations

import os
import shlex
import subprocess
import uuid
import json
import time
import hashlib
from pathlib import Path

from conductor.models import dumps, validate_delivery
from conductor.workspaces import WorkspaceManager, snapshot

from conductor.adapters.base import WorkerHandle, build_envelope, parse_delivery, render_prompt
from conductor.adapters.herdr import CliHerdrBackend
from conductor.adapters.registry import AdapterRegistry, ref_prefix, ref_target
from conductor.config import ConductorConfig, load_or_create_config, resolve_herdr_bin, config_revision, patch_config
from conductor.failures import INFRA_FAILURES, MANUAL_RECOVERY_FAILURES, CLASSIFIER_REVISION, classify_failure
from conductor.context import PARENT_HOSTS, BrainContext, brain_id_for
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
    args = ([r"C:\Program Files\PowerShell\7\pwsh.exe", "-Command", command]
            if os.name == "nt" else shlex.split(command))
    if not args:
        raise ConductorError("invalid_args", "空命令")
    completed = subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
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
        self.workspaces = WorkspaceManager(context.project_path, config.workspace_mode)
        self.connected = False
        self.idempotency = IdempotencyStore(ledger, context.owner_scope)
        from conductor.approvals import ApprovalBroker
        self.approvals = ApprovalBroker(self)

    def connect(self) -> dict:
        if self.context.session_binding != "user_bound" or not self.context.session_id:
            raise ConductorError("session_unbound", "需要显式 user_bound session_id，变更工具才会放行")
        self.ledger.register_brain(self.context.public())
        self.connected = True
        return {"connected": True, **self.context.public()}

    def describe(self) -> dict:
        return {
            "server": "conductor",
            "version": "0.2.0",
            "connected": self.connected,
            "brain": self.context.public(),
            "policy": self.config.public(),
            "configuration": {"effective_revision": self.config.revision,
                "disk_revision": config_revision(self.ledger.root / "config.toml"),
                "stale": self.config.revision != config_revision(self.ledger.root / "config.toml")},
            "executors": self.registry.executor_names(),
            "availability": self.registry.availability(),
            "reviewers": self.registry.reviewer_names(),
            "dsh_route": {"parent_session_id": self.config.dsh_session_id, "provider": self.config.dsh_provider,
                "model": self.config.dsh_model, "reasoning_effort": self.config.dsh_reasoning_effort},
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
                infra_retry_limit=self.config.infra_retry_limit,
            )
            self.ledger.archive_plan(plan_revision, payload)
            return result

        return self.idempotency.run("plan_apply", request_id, payload, effect)

    def dependencies_update(self, request_id: str, task_id: str, expected_blockers: list[str],
                            blockers: list[str], reason: str) -> dict:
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

        return self.idempotency.run("dependencies_update", request_id,
            {"task_id": task_id, "expected_blockers": expected, "blockers": desired, "reason": reason}, effect)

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
            if (state.get("drained") is not True or state.get("status") not in {"completed", "failed", "cancelled"}
                    or state.get("pending_approval_ids") != [] or state.get("pending_approvals") != []):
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

    def dispatch(self, request_id: str, task_id: str, executor_override: str | None = None) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        payload = {"task_id": task_id, "executor_override": executor_override}

        def effect():
            self._check_config_current()
            self._sync_all()
            self.ledger.promote_ready()
            task = self._require_task(task_id)
            self._need_task_write(task)
            executor_ref = executor_override or task["executor"]
            self.registry.executor_for(executor_ref)
            assert_reviewer_separated(executor_ref, task["reviewer"])
            self.workspaces.preflight()
            adapter = self.registry.executor_for(executor_ref)
            frozen = self._frozen_route(task_id) if executor_ref == "dsh:desktop" else None
            if executor_ref == "dsh:desktop" and not frozen:
                self._assert_session_bridge()
            if hasattr(adapter, "preflight"):
                adapter.preflight(frozen) if frozen else adapter.preflight()
            token = uuid.uuid4().hex
            single = self.config.single_active_worker or not self.workspaces.isolated
            self.ledger.try_claim(task_id, token, single, self.config.max_active_workers,
                                  executor_ref=executor_ref, request_id=request_id, precondition=self._check_config_current)
            return self._send(task, executor_ref, token, request_id)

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
            attempt = self.ledger.latest_attempt(task_id)
            diagnostic = json.loads((attempt or {}).get("runtime_json") or "{}").get("delivery_error")
            if diagnostic:
                raise ConductorError(diagnostic["code"], diagnostic["message"] + "；原始交付已保留：" + str(diagnostic.get("path")))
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
            cwd = Path(json.loads(attempt.get("runtime_json") or "{}").get("cwd", str(self.context.project_path)))
            self.ledger.insert_review(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "attempt_id": attempt["attempt_id"],
                    "reviewer_ref": reviewer,
                    "status": "pending",
                    "draft_text": draft,
                    "source_snapshot": snapshot(cwd),
                }
            )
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
            if decision == "accept" and any(f["severity"] in {"major", "blocker"} for f in normalized_findings):
                raise ConductorError("blocking_findings", "仍有阻断发现，不能 accept")
            if decision == "reject" and not normalized_findings:
                raise ConductorError("invalid_args", "reject 至少要有一条 finding")
            attempt = self.ledger.latest_attempt(task_id)
            runtime = json.loads(attempt.get("runtime_json") or "{}")
            cwd = Path(runtime.get("cwd", str(self.context.project_path)))
            if decision == "accept" and review.get("source_snapshot") != snapshot(cwd):
                self.ledger.finish_review(review["review_id"], "stale", [], [])
                raise ConductorError("source_changed", "审查后源码发生变化，请重新审查")
            normalized_evidence = self._verify_evidence(self._execute_allowlisted(evidence, cwd), decision, attempt, cwd)
            if decision == "accept":
                if review.get("source_snapshot") != snapshot(cwd):
                    self.ledger.finish_review(review["review_id"], "stale", [], [])
                    raise ConductorError("source_changed", "验证命令改变了源码，请重新审查")
                runtime["result_commit"] = self.workspaces.record_result(runtime, attempt["attempt_id"])
                self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
                self.ledger.finish_review(review["review_id"], "passed", normalized_findings, normalized_evidence)
                unlocked = self.ledger.promote_ready()
                return {
                    "task_id": task_id,
                    "status": "accepted",
                    "review_status": "passed",
                    "ready": unlocked,
                }
            self.ledger.finish_review(review["review_id"], "failed", normalized_findings, normalized_evidence)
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
            old = self.ledger.latest_attempt(task_id)
            if task["status"] == "failed" and old:
                runtime = self._failure_runtime(old)
                current_class = classify_failure(runtime.get("error", ""))["failure_class"]
                if runtime.get("failure_class") in INFRA_FAILURES or current_class in INFRA_FAILURES | MANUAL_RECOVERY_FAILURES | {"upstream_denied"}:
                    raise ConductorError("infra_retry_required", "这是基础设施/上游请求失败，不消耗质量整改额度；按失败类别重评估后使用 conductor_retry")
            if task["status"] not in {"rework", "failed", "blocked"}:
                raise ConductorError("review_state", "只有失败或执行已结束但交付无效的任务可以整改")
            if task["rework_count"] >= task["rework_limit"]:
                raise ConductorError("rework_limit", "已达到整改次数上限")
            old = self.ledger.latest_attempt(task_id)
            if old is None:
                raise ConductorError("review_state", "任务没有执行尝试，不能整改")
            runtime = json.loads(old.get("runtime_json") or "{}")
            self._check_rework_drained(old, runtime)
            if task["status"] == "blocked":
                runtime["failure_reason"] = task["blocked_reason"] or "invalid_delivery"
            runtime["result_commit"] = self.workspaces.record_result(runtime, old["attempt_id"])
            def check():
                self._check_config_current()
                self._need_task_write(self._require_task(task_id))
                self._check_rework_drained(old, runtime)
            return self.ledger.enqueue_rework(task_id, old["attempt_id"], request_id, runtime, check)

        return self.idempotency.run("rework", request_id, {"task_id": task_id}, effect)

    def _check_rework_drained(self, attempt, runtime):
        def reject():
            raise ConductorError("rework_not_drained", "原执行仍在运行、审批或结果未知，不能整改重派")
        if runtime.get("dispatch_state") in {"sending", "unknown"}:
            reject()
        if not runtime.get("agent_name"):
            if runtime.get("dispatch_state") not in {"prepared", "not_delivered"}:
                reject()
            return
        adapter = self.registry.executor_for(attempt["executor_ref"])
        handle = self._handle(attempt, runtime)
        if adapter.poll(handle) not in {"idle", "done", "failed", "cancelled"}:
            reject()
        if hasattr(adapter, "failure_evidence"):
            try:
                state = adapter.failure_evidence(handle)["state"]
            except ConductorError as exc:
                if exc.code == "retry_not_drained":
                    reject()
                raise
            if state.get("drained") is not True or state.get("pending_approval_ids") or state.get("pending_approvals"):
                reject()

    def _check_config_current(self):
        if config_revision(self.ledger.root / "config.toml") != self.config.revision:
            raise ConductorError("config_stale", "磁盘配置已变化；先调用 conductor_config_reload，禁止用旧策略派发")

    def _assert_quiescent(self, *, sync=True):
        if sync:
            self._sync_all()
        for task in self.ledger.list_tasks():
            attempt = self.ledger.latest_attempt(task["task_id"])
            runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
            if task["status"] in {"dispatched", "running", "cancelling"} or runtime.get("dispatch_state") in {"sending", "unknown"}:
                raise ConductorError("project_busy", "仍有原执行、取消或未知派发；不能切换执行策略")
            if task["status"] == "blocked":
                adapter = self.registry.executor_for(attempt["executor_ref"])
                if not runtime.get("agent_name") or adapter.poll(self._handle(attempt, runtime)) not in {"idle", "done", "failed", "cancelled"}:
                    raise ConductorError("project_busy", "仍有原执行、审批或未知状态；不能切换执行策略")

    def configure(self, values: dict | None = None) -> dict:
        self._need_write()
        self._sync_all()
        with self.ledger.configuration_guard():
            self._assert_quiescent(sync=False)
            path = self.ledger.root / "config.toml"
            if values:
                patch_config(path, values)
            fresh = load_or_create_config(path)
            fresh.herdr_bin = resolve_herdr_bin(fresh.herdr_bin)
            self.config.__dict__.update(fresh.__dict__)
            self.workspaces = WorkspaceManager(self.context.project_path, self.config.workspace_mode)
            from conductor.adapters.dsh_desktop import DshDesktopAdapter
            self.registry.desktop = DshDesktopAdapter(self.context.project_path, self.config)
            if isinstance(self.registry.herdr, CliHerdrBackend):
                self.registry.herdr.command = [self.config.herdr_bin]
                self.registry.herdr.pane_id = self.config.herdr_pane
        return self.describe()

    def _failure_runtime(self, attempt):
        runtime = json.loads(attempt.get("runtime_json") or "{}")
        adapter = self.registry.executor_for(attempt["executor_ref"])
        if hasattr(adapter, "details") and runtime.get("agent_name"):
            runtime.update(adapter.details(self._handle(attempt, runtime)))
        return runtime

    def _native_failure_evidence(self, attempt, runtime):
        if runtime.get("dispatch_state") in {"sending", "unknown"}:
            raise ConductorError("retry_not_drained", "原派发结果未知，不能重评估为可恢复")
        adapter = self.registry.executor_for(attempt["executor_ref"])
        if not runtime.get("agent_name") or not hasattr(adapter, "failure_evidence"):
            raise ConductorError("assessment_unsupported", "当前执行器没有可核验的原生失败证据")
        evidence = adapter.failure_evidence(self._handle(attempt, runtime))
        state = evidence["state"]
        if state.get("status") != "failed" or state.get("drained") is not True:
            raise ConductorError("retry_not_drained", "原生失败尚未明确排空；保留原尝试")
        if (type(state.get("native_tool_calls")) is not int or state["native_tool_calls"] != 0
                or state.get("pending_approval_ids") != [] or state.get("pending_approvals") != []):
            raise ConductorError("assessment_not_pre_execution", "不能确认零工具调用且无待审批；不能按调用前请求拒绝恢复")
        return evidence

    def failure_reassess(self, request_id: str, task_id: str, expected_attempt_id: str, reason: str) -> dict:
        self._need_write()
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 8192:
            raise ConductorError("invalid_args", "失败重评估需要非空且不超过 8192 字符的原因")
        def check():
            self._check_config_current()
            self._need_task_write(self._require_task(task_id))
        def effect():
            check()
            task = self._sync(self._require_task(task_id))
            attempt = self.ledger.latest_attempt(task_id)
            if task["status"] != "failed" or not attempt or attempt["attempt_id"] != expected_attempt_id:
                raise ConductorError("assessment_state", "只能重评估当前失败尝试；活跃/历史尝试不能恢复")
            runtime = self._failure_runtime(attempt)
            evidence = self._native_failure_evidence(attempt, runtime)
            classified = classify_failure(evidence["error"])
            allowed = classified["failure_class"] in MANUAL_RECOVERY_FAILURES
            assessment = {"original_failure_class": evidence["state"].get("failure_class", runtime.get("failure_class")),
                "reassessed_failure_class": classified["failure_class"], "classifier_revision": CLASSIFIER_REVISION,
                "source_sha256": evidence["source_sha256"], "state_path": evidence["state_path"],
                "configuration_revision": self.config.revision, "recovery_allowed": allowed,
                "reason": reason, "blocking_reasons": [] if allowed else ["failure_class_not_recoverable"]}
            return self.ledger.append_failure_assessment(task_id, expected_attempt_id, self.context.brain_id, assessment, check)
        return self.idempotency.run("failure_reassess", request_id,
            {"task_id": task_id, "expected_attempt_id": expected_attempt_id, "reason": reason}, effect)

    def _validated_failure_assessment(self, attempt, runtime):
        assessment = self.ledger.latest_failure_assessment(attempt["attempt_id"])
        if not assessment or not assessment["recovery_allowed"]:
            raise ConductorError("retry_reassessment_required", f"drained=true，但 failure_class={runtime.get('failure_class')} 不允许直接重试；先 conductor_failure_reassess，不追加预算")
        evidence = self._native_failure_evidence(attempt, runtime)
        if (assessment["classifier_revision"] != CLASSIFIER_REVISION
                or assessment["source_sha256"] != evidence["source_sha256"]
                or assessment["configuration_revision"] != self.config.revision
                or classify_failure(evidence["error"])["failure_class"] not in MANUAL_RECOVERY_FAILURES):
            raise ConductorError("retry_assessment_stale", "重评估绑定的证据、规则或执行配置已变化；须重新评估，不扣重试次数")
        return assessment

    def retry_authorize(self, request_id: str, task_id: str, additional_attempts: int, user_reply: str) -> dict:
        self._need_write()
        if isinstance(additional_attempts, bool) or not isinstance(additional_attempts, int) or not 1 <= additional_attempts <= 10 or not user_reply.strip() or len(user_reply) > 8192:
            raise ConductorError("invalid_args", "追加 1-10 次基础设施重试必须记录本次用户明确授权原文")
        def effect():
            self._need_task_write(self._require_task(task_id))
            return self.ledger.authorize_retry(task_id, self.context.brain_id, additional_attempts, user_reply)
        return self.idempotency.run("retry_authorize", request_id, {"task_id": task_id, "additional_attempts": additional_attempts, "user_reply": user_reply}, effect)

    def rework_authorize(self, request_id: str, task_id: str, additional_attempts: int, user_reply: str) -> dict:
        self._need_write()
        if (type(additional_attempts) is not int or not 1 <= additional_attempts <= 10
                or not isinstance(user_reply, str) or not user_reply.strip() or len(user_reply) > 8192):
            raise ConductorError("invalid_args", "追加 1-10 次质量整改必须记录用户明确授权原文；不重置已有次数")
        def check():
            self._need_task_write(self._require_task(task_id))
        def effect():
            return self.ledger.authorize_rework(task_id, self.context.brain_id, additional_attempts, user_reply, check)
        return self.idempotency.run("rework_authorize", request_id,
            {"task_id": task_id, "additional_attempts": additional_attempts, "user_reply": user_reply}, effect)

    def retry(self, request_id: str, task_id: str, expected_attempt_id: str) -> dict:
        self._need_write()
        def effect():
            self._check_config_current()
            task = self._sync(self._require_task(task_id))
            self._need_task_write(task)
            old = self.ledger.latest_attempt(task_id)
            if task["status"] == "cancelled":
                raise ConductorError("retry_state", "任务已取消。cancelled 且原生已排空时用 conductor_resume；failed 且已排空才用 retry。取消不会被当成基础设施失败")
            if task["status"] != "failed" or not old or old["attempt_id"] != expected_attempt_id:
                raise ConductorError("retry_state", "仅当前已失败并排空的尝试可以准备重试；活跃、审批中或未知派发不能重派")
            runtime = self._failure_runtime(old)
            if not runtime.get("drained"):
                raise ConductorError("retry_not_drained", "原执行尚未确认排空；不能创建新尝试")
            current_class = classify_failure(runtime.get("error", ""))["failure_class"]
            assessment = None
            needs_assessment = current_class in MANUAL_RECOVERY_FAILURES or runtime.get("failure_class") in MANUAL_RECOVERY_FAILURES
            legacy_configuration = current_class == "configuration" and runtime.get("failure_class") not in INFRA_FAILURES
            if needs_assessment:
                assessment = self._validated_failure_assessment(old, runtime)
            elif legacy_configuration:
                self._native_failure_evidence(old, runtime)
            elif runtime.get("failure_class") not in INFRA_FAILURES or current_class == "upstream_denied":
                raise ConductorError("retry_failure_class", f"drained=true，但 failure_class={runtime.get('failure_class')} 不允许基础设施重试；原始证据需人工诊断")
            original_route = runtime.get("execution_options") or runtime
            previous = (original_route.get("provider"), original_route.get("model"))
            selected = (self.config.dsh_provider, self.config.dsh_model)
            route_changed = old["executor_ref"] == "dsh:desktop" and all(previous + selected) and previous != selected
            if not route_changed and runtime.get("retry_at", 0) > time.time():
                raise ConductorError("retry_backoff", f"上游仍在退避，最早重试时间 {runtime['retry_at']}")
            if task["infra_retry_count"] >= task["infra_retry_limit"]:
                raise ConductorError("infra_retry_limit", "基础设施重试额度已用完；需要用户明确追加授权")
            runtime["result_commit"] = self.workspaces.record_result(runtime, old["attempt_id"])
            self.ledger.update_attempt(old["attempt_id"], runtime_json=dumps(runtime))
            def check():
                self._check_config_current()
                self._need_task_write(self._require_task(task_id))
                if needs_assessment:
                    self._validated_failure_assessment(old, self._failure_runtime(old))
                if legacy_configuration:
                    self._native_failure_evidence(old, self._failure_runtime(old))
            result = self.ledger.enqueue_infra_retry(task_id, expected_attempt_id, request_id, precondition=check)
            if assessment:
                result["failure_assessment_id"] = assessment["assessment_id"]
            return result
        return self.idempotency.run("retry", request_id, {"task_id": task_id, "expected_attempt_id": expected_attempt_id}, effect)

    def resume(self, request_id: str, task_id: str, reason: str, user_reply: str, expected_attempt_id: str | None = None) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        if expected_attempt_id:
            check_id(expected_attempt_id, "expected_attempt_id")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 8192:
            raise ConductorError("invalid_args", "恢复需要非空且不超过 8192 字符的原因")
        if not isinstance(user_reply, str) or not user_reply.strip() or len(user_reply) > 8192:
            raise ConductorError("invalid_args", "恢复必须记录用户明确授权继续该任务的原文")

        def effect():
            self._check_config_current()
            task = self._require_task(task_id)
            self._need_task_write(task)
            self._assert_resume_slot(task_id)
            task = self._require_task(task_id)
            if task["status"] == "failed":
                raise ConductorError("resume_state", "任务是 failed。已排空的失败用 retry 或 failure_reassess，不能把失败改记成取消恢复")
            if task["status"] != "cancelled":
                raise ConductorError("resume_state", f"任务是 {task['status']}。只有已取消的任务可以恢复；活跃、审批中或未知派发不能重派")
            old = self.ledger.latest_attempt(task_id)
            evidence = None
            if old:
                runtime = json.loads(old.get("runtime_json") or "{}")
                evidence = self._resume_evidence(old, runtime)
            elif expected_attempt_id:
                raise ConductorError("resume_state", "任务没有可恢复的尝试")
            if task["executor"] == "dsh:desktop" and not (self.config.dsh_session_id and self.config.dsh_provider and self.config.dsh_model):
                raise ConductorError("executor_unconfigured", "恢复前要先配置要冻结的 DSH 父会话、provider 和 model")
            record = {"brain_id": self.context.brain_id, "reason": reason.strip(), "user_reply": user_reply,
                      "frozen_execution_options": self._current_execution_options(),
                      "native_tool_calls": None if evidence is None else evidence["state"].get("native_tool_calls"),
                      "source_sha256": None if evidence is None else evidence.get("source_sha256"),
                      "budget": "none"}
            return self.ledger.enqueue_resume(task_id, expected_attempt_id, request_id, record, precondition=lambda: self._need_task_write(self._require_task(task_id)))

        return self.idempotency.run("resume", request_id, {"task_id": task_id, "expected_attempt_id": expected_attempt_id,
            "reason": reason, "user_reply": user_reply}, effect)

    def _default_reviewer(self) -> str:
        if self.context.host == "cursor" and self.config.default_reviewer == "codex:default":
            return "cursor:default"
        return self.config.default_reviewer

    def _current_execution_options(self) -> dict:
        return {"provider": self.config.dsh_provider, "model": self.config.dsh_model,
                "parent_session_id": self.config.dsh_session_id, "reasoning_effort": self.config.dsh_reasoning_effort,
                "config_revision": self.config.revision}

    def _assert_session_bridge(self):
        marker = self.ledger.root / 'session-bridge.json'
        if not marker.exists():
            return
        binding = json.loads(marker.read_text(encoding='utf-8'))
        if (self.context.host != 'codex' or self.context.session_id != binding.get('codex_session_id')
                or self.config.dsh_session_id != binding.get('native_session_id')):
            raise ConductorError('session_bridge_mismatch', '当前主控不是桌面所选 Codex 会话，或 DSH 路由已变化；请重新选择会话桥接')

    def _frozen_route(self, task_id: str) -> dict | None:
        attempt = self.ledger.latest_attempt(task_id)
        runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
        frozen = runtime.get("frozen_execution_options")
        return frozen if isinstance(frozen, dict) else None

    def _assert_resume_slot(self, task_id: str) -> None:
        if self.workspaces.isolated and not self.config.single_active_worker:
            return
        for task in self.ledger.list_tasks():
            if task["task_id"] == task_id:
                continue
            attempt = self.ledger.latest_attempt(task["task_id"])
            runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
            if task["status"] in {"dispatched", "running", "cancelling"} or runtime.get("dispatch_state") in {"sending", "unknown"}:
                raise ConductorError("resume_busy", "共享或单写入工作区仍有其他执行；不能并行恢复")

    def _resume_evidence(self, attempt: dict, runtime: dict) -> dict:
        if runtime.get("dispatch_state") in {"sending", "unknown"}:
            raise ConductorError("resume_not_drained", "原派发结果未知；不能从取消恢复")
        if (attempt["status"] == "cancelled" and runtime.get("cancelled_before_dispatch")
                and runtime.get("dispatch_state") == "not_delivered" and not runtime.get("agent_name")):
            return {"state": runtime, "source_sha256": None}
        if attempt["executor_ref"] == "dsh:desktop":
            try:
                evidence = self.registry.desktop.failure_evidence(self._handle(attempt, runtime))
            except ConductorError as exc:
                if exc.code == "retry_not_drained":
                    raise ConductorError("resume_not_drained", "原尝试仍有待消费请求或尚未排空；不能从取消恢复") from exc
                raise
            state = evidence["state"]
            if state.get("status") != "cancelled":
                raise ConductorError("resume_state", f"原生状态是 {state.get('status')}，不是 cancelled。failed/drained 使用 retry，不能把取消和失败混用")
            if state.get("drained") is not True:
                raise ConductorError("resume_not_drained", "原生取消尚未确认排空；保留原尝试")
            if state.get("pending_approval_ids") or state.get("pending_approvals"):
                raise ConductorError("resume_approval", "原尝试仍有待审批；不能恢复")
            return evidence
        approvals = runtime.get("pending_approval_ids") or runtime.get("pending_approvals")
        if attempt["status"] != "cancelled" or runtime.get("drained") is not True or approvals:
            raise ConductorError("resume_not_drained", "原尝试尚未明确取消并排空；保留原记录")
        return {"state": runtime, "source_sha256": None}

    def cancel(self, request_id: str, task_id: str) -> dict:
        self._need_write()
        check_id(task_id, "task_id")
        def effect():
            self._require_task(task_id)
            task = self.ledger.request_cancel(task_id, self._need_task_write)
            if task["status"] == "cancelling":
                task = self._sync(task)
            return {"task_id": task_id, "status": task["status"]}
        return self.idempotency.run("cancel", request_id, {"task_id": task_id}, effect)

    def wait(self, task_ids: list[str], timeout_seconds: int = 30) -> dict:
        self._need_connect()
        if not isinstance(task_ids, list) or not task_ids or not 0 <= timeout_seconds <= 50:
            raise ConductorError("invalid_args", "task_ids 非空，等待时间为 0-50 秒")
        for task_id in task_ids:
            check_id(task_id, "task_id")
        deadline = time.monotonic() + timeout_seconds
        while True:
            tasks = [self._public_task(self._sync(self._require_task(tid))) for tid in task_ids]
            settled = all(t["status"] not in {"dispatched", "running", "cancelling"} for t in tasks)
            approvals = [a for a in self.approvals.list(parent_brain_id=self.context.brain_id)
                         if a["task_id"] in task_ids and a["status"] == "pending"]
            if settled or approvals or time.monotonic() >= deadline:
                return {"tasks": tasks, "timed_out": not settled and not approvals, "resubmit": False,
                        "attention_required": bool(approvals), "approvals": approvals}
            time.sleep(min(.25, max(0, deadline-time.monotonic())))

    def reconcile(self, task_id: str) -> dict:
        self._need_write()
        task = self._require_task(task_id)
        self._need_task_write(task)
        attempt = self.ledger.latest_attempt(task_id)
        runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
        if runtime.get("dispatch_state") == "sending":
            runtime["dispatch_state"] = "unknown"
            self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
        if task["status"] == "dispatched" and not runtime.get("agent_name"):
            self.ledger.set_task_status(task_id, "failed", dispatch_claim=None, blocked_reason="not_delivered")
            if attempt:
                self.ledger.update_attempt(attempt["attempt_id"], status="failed")
        return self.status(task_id)

    def handoff(self, request_id: str, to_host: str, to_owner: str, to_session_id: str, task_id: str | None = None) -> dict:
        self._need_write()
        if to_host not in PARENT_HOSTS:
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
        attempt = self.ledger.latest_attempt(task["task_id"])
        attempt_id = attempt["attempt_id"]
        existing = json.loads(attempt.get("runtime_json") or "{}")
        runtime = {"dispatch_state": "prepared"}
        frozen = existing.get("frozen_execution_options") if isinstance(existing.get("frozen_execution_options"), dict) else None
        if frozen:
            runtime["frozen_execution_options"] = frozen
            runtime["resumed_from"] = existing.get("resumed_from")
        sending = False
        try:
            deps = []
            for edge in self.ledger.list_edges():
                if edge["to_task"] == task["task_id"] and edge["edge_type"] == "blocks":
                    upstream = self.ledger.latest_attempt(edge["from_task"])
                    deps.append(json.loads(upstream.get("runtime_json") or "{}"))
            previous = None
            if attempt["seq"] > 1:
                rows = self.ledger.list_attempts(task["task_id"])
                previous = json.loads(rows[-2].get("runtime_json") or "{}")
            runtime.update(self.workspaces.prepare(attempt_id, deps, previous,
                native_windows_acl=executor_ref == "dsh:desktop"))
            directory = Path(runtime["cwd"]) / ".conductor" / "artifacts" / attempt_id
            directory.mkdir(parents=True, exist_ok=True)
            from importlib.resources import files
            (directory / "delivery.schema.json").write_text(files("conductor").joinpath("schemas/delivery.json").read_text(encoding="utf-8"), encoding="utf-8")
            (directory / "delivery-context.json").write_text(dumps({"task_id": task["task_id"], "attempt_id": attempt_id}), encoding="utf-8")
            validator = directory / "validate-delivery.ps1"
            validator.write_text(files("conductor").joinpath("validation/validate-delivery.ps1").read_text(encoding="utf-8"), encoding="utf-8")
            runtime["delivery_path"] = str(directory / "delivery.json")
            envelope = build_envelope(task_id=task["task_id"], attempt_id=attempt_id,
                requirement_ids=self.ledger.linked_requirements(task["task_id"]),
                goal=task["description"] or task["title"], scope=task["scope"],
                out_of_scope=task["out_of_scope"], acceptance_criteria=task["acceptance_criteria"],
                executor=executor_ref, delivery_path=runtime["delivery_path"])
            prompt = render_prompt(envelope)
            quote = lambda value: "'" + str(value).replace("'", "''") + "'"
            prompt += ("\n## delivery_preflight\n先写 delivery.draft.json，完成全部操作后用当前权威 schema 做只读预检：\n"
                "& 'C:\\Program Files\\PowerShell\\7\\pwsh.exe' -File " + quote(validator)
                + " -Path " + quote(directory / "delivery.draft.json")
                + "\n只在预检退出0后，将本次 draft 原子替换到上述 delivery_path；检查失败先修正格式。"
                "预检通过不代表验收通过。未完成的检查标记false，未知退出码省略，不能填null或添加note字段。\n")
            if executor_ref == "dsh:desktop":
                runtime["execution_options"] = frozen or self._current_execution_options()
                prompt += "\n## 本次生效执行选项\n" + dumps(runtime["execution_options"]) + "\n以上是本次执行路由；reasoning_effort=null 表示不声明。任务历史文字中的旧执行选项已被本次配置替代，业务范围与验收标准仍须遵守。\n"
            review = self.ledger.latest_review(task["task_id"])
            if review and review["status"] == "failed":
                prompt += "\n## rework_findings\n" + dumps(review["findings"]) + "\n针对上述发现整改，逐条报告复验结果。\n"
            elif previous and previous.get("failure_reason"):
                prompt += "\n## rework_findings\n上次原生执行已结束，但交付无效：" + previous["failure_reason"] + "。修正本次交付，使用新的 task/attempt 标识和 delivery_path。\n"
            adapter = self.registry.executor_for(executor_ref)
            if ref_prefix(executor_ref) == "intercom":
                raise ConductorError("executor_unavailable", "Intercom 尚未提供可恢复的运行与取消契约")
            route = frozen if executor_ref == "dsh:desktop" else None
            open_kwargs = {"project_id": self.context.project_id, "cwd": runtime["cwd"],
                           "ref": executor_ref, "role": "exec", "run_id": attempt_id}
            if route:
                open_kwargs["route"] = route
            handle = adapter.open_for(**open_kwargs)
            runtime.update(agent_name=handle.name, pane_id=handle.pane_id, dispatch_state="sending")
            self.ledger.update_attempt(attempt_id, runtime_json=dumps(runtime), prompt_snapshot=prompt,
                agent_name=handle.name, pane_id=handle.pane_id, executor_ref=executor_ref)
            sending = True
            dispatch_ref = adapter.dispatch_attempt(handle, prompt, route=route) if route else adapter.dispatch_attempt(handle, prompt)
            runtime["dispatch_state"] = "delivered"
            self.ledger.update_attempt(attempt_id, runtime_json=dumps(runtime))
            if self._require_task(task["task_id"])["status"] == "cancelling":
                self._sync(self._require_task(task["task_id"]))
                return {"task_id": task["task_id"], "attempt_id": attempt_id, "status": self._require_task(task["task_id"])["status"]}
            self.ledger.commit_running(task["task_id"], token, {**attempt, "executor_ref": executor_ref,
                "prompt_snapshot": prompt, "agent_name": handle.name, "pane_id": handle.pane_id,
                "dispatch_ref": dispatch_ref, "request_id": request_id})
            return {"task_id": task["task_id"], "attempt_id": attempt_id, "status": "running",
                    "executor": executor_ref, "dispatch_ref": dispatch_ref, "workspace": runtime["cwd"]}
        except Exception as exc:
            runtime["dispatch_state"] = "unknown" if sending else "not_delivered"
            if not sending:
                runtime.update(drained=True, failure_class="configuration", error=str(exc), failure_reason=str(exc))
            self.ledger.update_attempt(attempt_id, runtime_json=dumps(runtime), status="unknown" if sending else "failed")
            self.ledger.set_task_status(task["task_id"], "blocked" if sending else "failed",
                blocked_reason="dispatch_unknown" if sending else str(exc), **({"dispatch_claim": None} if not sending else {}))
            if sending:
                raise ConductorError("dispatch_unknown", f"派发结果未知，保留原 attempt，禁止重复提交: {attempt_id}") from exc
            raise

    @staticmethod
    def _handle(attempt: dict, runtime: dict) -> WorkerHandle:
        return WorkerHandle(name=runtime.get("agent_name", attempt.get("agent_name") or ""),
            kind="", pane_id=runtime.get("pane_id", ""), cwd=runtime.get("cwd", ""),
            harness=ref_prefix(attempt["executor_ref"]))

    def _spawn_reviewer(self, reviewer_ref: str, brief: str) -> str:
        prefix = ref_prefix(reviewer_ref)
        target = ref_target(reviewer_ref)
        if prefix == "acp":
            return self.registry.acp.run(brief)["draft"]
        if prefix in {"codex", "cursor"} and target != "pane":
            return brief
        if prefix == "cursor":
            raise ConductorError("invalid_args", "Cursor 验收在当前主控聊天完成，不启动 pane")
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
            if task["status"] in {"dispatched", "running", "blocked", "cancelling"}:
                self._sync(task)

    def _sync(self, task: dict) -> dict:
        if task["status"] not in {"dispatched", "running", "blocked", "cancelling"}:
            return task
        attempt = self.ledger.latest_attempt(task["task_id"])
        if attempt is None:
            return task
        runtime = json.loads(attempt.get("runtime_json") or "{}")
        if not runtime.get("agent_name"):
            return task
        adapter = self.registry.executor_for(attempt["executor_ref"])
        if runtime.get("dispatch_state") == "sending":
            return task
        try:
            if task["status"] == "cancelling" and not runtime.get("cancel_sent"):
                adapter.cancel(self._handle(attempt, runtime))
                runtime["cancel_sent"] = True
                self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
            state = adapter.poll(self._handle(attempt, runtime))
            if hasattr(adapter, "details"):
                details = adapter.details(self._handle(attempt, runtime))
                if any(runtime.get(key) != value for key, value in details.items()):
                    runtime.update(details)
                    self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
            self.ledger.set_mirror(task["task_id"], state, None)
            if task["status"] == "cancelling":
                if state in {"idle", "done", "cancelled", "failed"}:
                    self.ledger.set_task_status(task["task_id"], "cancelled", dispatch_claim=None)
                    self.ledger.update_attempt(attempt["attempt_id"], status="cancelled")
                return self._require_task(task["task_id"])
            if state in {"failed", "cancelled"}:
                self.ledger.set_task_status(task["task_id"], "failed", blocked_reason=runtime.get("failure_class") or "executor_"+state, dispatch_claim=None)
                self.ledger.update_attempt(attempt["attempt_id"], status=state)
            elif state == "blocked":
                self._move_blocked(task, "executor_blocked")
            elif state in {"idle", "done"}:
                path = Path(runtime.get("delivery_path", ""))
                if not path.is_file():
                    self._move_blocked(task, "delivery_missing")
                else:
                    if path.stat().st_size > 2 * 1024 * 1024:
                        raise ConductorError("delivery_unparseable", "交付超过 2 MiB")
                    try:
                        delivery = validate_delivery(json.loads(path.read_text(encoding="utf-8")))
                    except (ValueError, ConductorError) as exc:
                        raise ConductorError("delivery_unparseable", str(exc)) from exc
                    if delivery["task_id"] != task["task_id"] or delivery["attempt_id"] != attempt["attempt_id"]:
                        raise ConductorError("stale_delivery", "交付不属于当前 task/attempt")
                    self.ledger.save_delivery(attempt["attempt_id"], delivery)
                    if runtime.pop("delivery_error", None) is not None:
                        self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
            elif state in {"working", "running"} and task["status"] == "blocked" and task["blocked_reason"] != "dispatch_unknown":
                self.ledger.set_task_status(task["task_id"], "running", blocked_reason=None)
        except ConductorError as exc:
            if exc.code in {"delivery_unparseable", "stale_delivery"}:
                runtime["delivery_error"] = {"code": exc.code, "message": exc.message,
                    "path": runtime.get("delivery_path"), "raw_preserved": True}
                self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
                self._move_blocked(task, exc.code)
                self.ledger.set_mirror(task["task_id"], state, exc.message)
            else:
                self.ledger.set_mirror(task["task_id"], "unknown", exc.code)
        except OSError as exc:
            self.ledger.set_mirror(task["task_id"], "unknown", str(exc))
        return self._require_task(task["task_id"])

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

    def _execute_allowlisted(self, evidence, cwd: Path):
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
            code, text = self.command_runner(command, str(cwd))
            digest = uuid.uuid4().hex[:8]
            path = self.ledger.root / "artifacts" / f"review-{digest}.log"
            path.write_text(text, encoding="utf-8")
            copied["exit_code"] = code
            copied["path"] = str(path)
            copied.pop("execute", None)
            prepared.append(copied)
        return prepared

    def _verify_evidence(self, evidence, decision: str, attempt: dict, cwd: Path) -> list:
        checked = prepare_evidence(evidence, decision=decision)
        verified = []
        for item in checked:
            copied = dict(item)
            if item["kind"] != "note":
                if not item.get("path"):
                    raise ConductorError("evidence_invalid", "命令或文件证据必须引用实际日志/差异文件")
                path = Path(item["path"])
                if not path.is_absolute():
                    path = self.context.project_path / path
                path = path.resolve()
                roots = [self.context.project_path.resolve(), cwd.resolve()]
                if not any(path.is_relative_to(root) for root in roots) or not path.is_file() or not path.stat().st_size:
                    raise ConductorError("evidence_invalid", "证据文件不存在、为空或超出项目工作区")
                copied.update(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                              attempt_id=attempt["attempt_id"], cwd=str(cwd))
            verified.append(copied)
        return verified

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
        runtime = self._failure_runtime(attempt) if attempt and task["status"] == "failed" else json.loads((attempt or {}).get("runtime_json") or "{}")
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
            "infra_retry_count": task["infra_retry_count"],
            "infra_retry_limit": task["infra_retry_limit"],
            "blocked_reason": task["blocked_reason"],
            "requirement_ids": self.ledger.linked_requirements(task["task_id"]),
            "herdr_status": mirror.get("herdr_status"),
            "runtime": runtime,
            "attempt": public_attempt,
            "failure_assessment": self.ledger.latest_failure_assessment(attempt["attempt_id"]) if attempt else None,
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
        for change in self.ledger.dependency_changes():
            lines.append(f"- 依赖调整 `{change['change_id']}`，主控 `{change['brain_id']}`，任务 `{change['task_id']}`：{change['before']} -> {change['after']}；原因 {change['reason']}")
        lines.extend(["", "## 任务"])
        for task in self.ledger.list_tasks():
            lines.append(f"### {task['task_id']} · {task['status']}")
            lines.append("")
            lines.append(task["title"])
            lines.append("")
            lines.append(f"- 执行器: `{task['executor']}`")
            lines.append(f"- 验收者: `{task['reviewer']}`")
            lines.append(f"- 主控: `{task['owner_brain_id']}`")
            lines.append(f"- 基础设施重试: {task['infra_retry_count']}/{task['infra_retry_limit']}；质量整改: {task['rework_count']}/{task['rework_limit']}")
            for grant in self.ledger.retry_authorizations(task["task_id"]):
                lines.append(f"  - 用户追加 {grant['additional_attempts']} 次：{grant['user_reply']}")
            for grant in self.ledger.rework_authorizations(task["task_id"]):
                lines.append(f"  - 用户追加质量整改 {grant['additional_attempts']} 次：{grant['user_reply']}")
            for record in self.ledger.resume_records(task["task_id"]):
                lines.append(f"  - 取消恢复 `{record['resume_id']}`：{record['from_attempt_id']} -> {record['to_attempt_id']}，预算不变；原因 {record['reason']}；授权 {record['user_reply']}")
            for attempt in self.ledger.list_attempts(task["task_id"]):
                assessment = self.ledger.latest_failure_assessment(attempt["attempt_id"])
                if assessment:
                    lines.append(f"  - 失败重评估 `{assessment['assessment_id']}`：{assessment['original_failure_class']} -> {assessment['reassessed_failure_class']}，允许恢复={assessment['recovery_allowed']}；证据 {assessment['source_sha256']}；原因 {assessment['reason']}")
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
    registry = AdapterRegistry(backend, config, intercom=intercom, acp_runner=acp_runner, project=context.project_path)
    return Gateway(context, ledger, registry, config, command_runner=command_runner)
