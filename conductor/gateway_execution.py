"""Task dispatch, execution synchronization, retry/resume, cancellation, and handoff."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from conductor.adapters.base import WorkerHandle, build_envelope, render_prompt
from conductor.adapters.registry import ref_prefix
from conductor.context import PARENT_HOSTS, brain_id_for
from conductor.errors import ConductorError
from conductor.failures import CLASSIFIER_REVISION, INFRA_FAILURES, MANUAL_RECOVERY_FAILURES, classify_failure
from conductor.media import validate_inputs, verify_delivery_artifacts
from conductor.models import check_id, dumps, validate_delivery
from conductor.review.policy import assert_reviewer_separated


class GatewayExecutionMixin:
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
            self.ledger.try_claim(
                task_id,
                token,
                single,
                self.config.max_active_workers,
                executor_ref=executor_ref,
                request_id=request_id,
                precondition=self._check_config_current,
            )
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
                raise ConductorError(
                    diagnostic["code"],
                    diagnostic["message"] + "；原始交付已保留：" + str(diagnostic.get("path")),
                )
            raise ConductorError("delivery_missing", "执行器还没有可解析的交付")
        attempt, delivery = found
        return {"task_id": task_id, "attempt_id": attempt["attempt_id"], "delivery": delivery}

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
        if (
            type(state.get("native_tool_calls")) is not int
            or state["native_tool_calls"] != 0
            or state.get("pending_approval_ids") != []
            or state.get("pending_approvals") != []
        ):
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
            import conductor.gateway as _gw

            assessment = {
                "original_failure_class": evidence["state"].get("failure_class", runtime.get("failure_class")),
                "reassessed_failure_class": classified["failure_class"],
                "classifier_revision": _gw.CLASSIFIER_REVISION,
                "source_sha256": evidence["source_sha256"],
                "state_path": evidence["state_path"],
                "configuration_revision": self.config.revision,
                "recovery_allowed": allowed,
                "reason": reason,
                "blocking_reasons": [] if allowed else ["failure_class_not_recoverable"],
            }
            return self.ledger.append_failure_assessment(task_id, expected_attempt_id, self.context.brain_id, assessment, check)

        return self.idempotency.run(
            "failure_reassess",
            request_id,
            {"task_id": task_id, "expected_attempt_id": expected_attempt_id, "reason": reason},
            effect,
        )

    def _validated_failure_assessment(self, attempt, runtime):
        assessment = self.ledger.latest_failure_assessment(attempt["attempt_id"])
        if not assessment or not assessment["recovery_allowed"]:
            raise ConductorError(
                "retry_reassessment_required",
                f"drained=true，但 failure_class={runtime.get('failure_class')} 不允许直接重试；先 conductor_failure_reassess，不追加预算",
            )
        import conductor.gateway as _gw

        evidence = self._native_failure_evidence(attempt, runtime)
        if (
            assessment["classifier_revision"] != _gw.CLASSIFIER_REVISION
            or assessment["source_sha256"] != evidence["source_sha256"]
            or assessment["configuration_revision"] != self.config.revision
            or classify_failure(evidence["error"])["failure_class"] not in MANUAL_RECOVERY_FAILURES
        ):
            raise ConductorError("retry_assessment_stale", "重评估绑定的证据、规则或执行配置已变化；须重新评估，不扣重试次数")
        return assessment

    def retry_authorize(self, request_id: str, task_id: str, additional_attempts: int, user_reply: str) -> dict:
        self._need_write()
        if (
            isinstance(additional_attempts, bool)
            or not isinstance(additional_attempts, int)
            or not 1 <= additional_attempts <= 10
            or not user_reply.strip()
            or len(user_reply) > 8192
        ):
            raise ConductorError("invalid_args", "追加 1-10 次基础设施重试必须记录本次用户明确授权原文")

        def effect():
            self._need_task_write(self._require_task(task_id))
            return self.ledger.authorize_retry(task_id, self.context.brain_id, additional_attempts, user_reply)

        return self.idempotency.run(
            "retry_authorize",
            request_id,
            {"task_id": task_id, "additional_attempts": additional_attempts, "user_reply": user_reply},
            effect,
        )

    def rework_authorize(self, request_id: str, task_id: str, additional_attempts: int, user_reply: str) -> dict:
        self._need_write()
        if (
            type(additional_attempts) is not int
            or not 1 <= additional_attempts <= 10
            or not isinstance(user_reply, str)
            or not user_reply.strip()
            or len(user_reply) > 8192
        ):
            raise ConductorError("invalid_args", "追加 1-10 次质量整改必须记录用户明确授权原文；不重置已有次数")

        def check():
            self._need_task_write(self._require_task(task_id))

        def effect():
            return self.ledger.authorize_rework(task_id, self.context.brain_id, additional_attempts, user_reply, check)

        return self.idempotency.run(
            "rework_authorize",
            request_id,
            {"task_id": task_id, "additional_attempts": additional_attempts, "user_reply": user_reply},
            effect,
        )

    def retry(self, request_id: str, task_id: str, expected_attempt_id: str) -> dict:
        self._need_write()

        def effect():
            self._check_config_current()
            task = self._sync(self._require_task(task_id))
            self._need_task_write(task)
            old = self.ledger.latest_attempt(task_id)
            if task["status"] == "cancelled":
                raise ConductorError(
                    "retry_state",
                    "任务已取消。cancelled 且原生已排空时用 conductor_resume；failed 且已排空才用 retry。取消不会被当成基础设施失败",
                )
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
                raise ConductorError(
                    "retry_failure_class",
                    f"drained=true，但 failure_class={runtime.get('failure_class')} 不允许基础设施重试；原始证据需人工诊断",
                )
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

    def resume(
        self,
        request_id: str,
        task_id: str,
        reason: str,
        user_reply: str,
        expected_attempt_id: str | None = None,
    ) -> dict:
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
            if task["executor"] == "dsh:desktop" and not (
                self.config.dsh_session_id and self.config.dsh_provider and self.config.dsh_model
            ):
                raise ConductorError("executor_unconfigured", "恢复前要先配置要冻结的 DSH 父会话、provider 和 model")
            record = {
                "brain_id": self.context.brain_id,
                "reason": reason.strip(),
                "user_reply": user_reply,
                "frozen_execution_options": self._current_execution_options(),
                "native_tool_calls": None if evidence is None else evidence["state"].get("native_tool_calls"),
                "source_sha256": None if evidence is None else evidence.get("source_sha256"),
                "budget": "none",
            }
            return self.ledger.enqueue_resume(
                task_id,
                expected_attempt_id,
                request_id,
                record,
                precondition=lambda: self._need_task_write(self._require_task(task_id)),
            )

        return self.idempotency.run(
            "resume",
            request_id,
            {"task_id": task_id, "expected_attempt_id": expected_attempt_id, "reason": reason, "user_reply": user_reply},
            effect,
        )

    def _current_execution_options(self) -> dict:
        return {
            "provider": self.config.dsh_provider,
            "model": self.config.dsh_model,
            "parent_session_id": self.config.dsh_session_id,
            "reasoning_effort": self.config.dsh_reasoning_effort,
            "config_revision": self.config.revision,
        }

    def _assert_session_bridge(self):
        marker = self.ledger.root / "session-bridge.json"
        if not marker.exists():
            return
        binding = json.loads(marker.read_text(encoding="utf-8"))
        if (
            self.context.host != "codex"
            or self.context.session_id != binding.get("codex_session_id")
            or self.config.dsh_session_id != binding.get("native_session_id")
        ):
            raise ConductorError("session_bridge_mismatch", "当前主控不是桌面所选 Codex 会话，或 DSH 路由已变化；请重新选择会话桥接")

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
        if (
            attempt["status"] == "cancelled"
            and runtime.get("cancelled_before_dispatch")
            and runtime.get("dispatch_state") == "not_delivered"
            and not runtime.get("agent_name")
        ):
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
                raise ConductorError(
                    "resume_state",
                    f"原生状态是 {state.get('status')}，不是 cancelled。failed/drained 使用 retry，不能把取消和失败混用",
                )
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
            approvals = [
                a
                for a in self.approvals.list(parent_brain_id=self.context.brain_id)
                if a["task_id"] in task_ids and a["status"] == "pending"
            ]
            if settled or approvals or time.monotonic() >= deadline:
                return {
                    "tasks": tasks,
                    "timed_out": not settled and not approvals,
                    "resubmit": False,
                    "attention_required": bool(approvals),
                    "approvals": approvals,
                }
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))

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

    def _check_executor_capabilities(self, task: dict, executor_ref: str) -> None:
        caps = self.registry.capabilities_for(executor_ref)
        task_type = task.get("task_type") or "code"
        inputs = task.get("inputs") or []
        media_spec = task.get("media_spec") or {}
        if any(item.get("kind") == "image" for item in inputs) and not caps.get("supports_image_in"):
            raise ConductorError("executor_capability_mismatch", f"执行器 {executor_ref} 不支持图片输入")
        if any(item.get("kind") == "video" for item in inputs) and not caps.get("supports_video_in"):
            raise ConductorError("executor_capability_mismatch", f"执行器 {executor_ref} 不支持视频输入")
        output_kinds = media_spec.get("output_kinds") or []
        if ("image" in output_kinds or (task_type == "media" and not output_kinds)) and not caps.get("supports_image_out"):
            raise ConductorError("executor_capability_mismatch", f"执行器 {executor_ref} 不支持图片产物输出")
        if "video" in output_kinds and not caps.get("supports_video_out"):
            raise ConductorError("executor_capability_mismatch", f"执行器 {executor_ref} 不支持视频产物输出")

    def _send(self, task: dict, executor_ref: str, token: str, request_id: str) -> dict:
        attempt = self.ledger.latest_attempt(task["task_id"])
        attempt_id = attempt["attempt_id"]
        existing = json.loads(attempt.get("runtime_json") or "{}")
        runtime = {"dispatch_state": "prepared", "dispatch_source": {
            "host": self.context.host,
            "session_id": self.context.session_id,
            "brain_id": self.context.brain_id,
            "task_id": task["task_id"],
        }, "requested_executor": task["executor"]}
        frozen = existing.get("frozen_execution_options") if isinstance(existing.get("frozen_execution_options"), dict) else None
        if frozen:
            runtime["frozen_execution_options"] = frozen
            runtime["resumed_from"] = existing.get("resumed_from")
        sending = False
        try:
            task_type = task.get("task_type") or "code"
            self._check_executor_capabilities(task, executor_ref)
            deps = []
            for edge in self.ledger.list_edges():
                if edge["to_task"] == task["task_id"] and edge["edge_type"] == "blocks":
                    upstream = self.ledger.latest_attempt(edge["from_task"])
                    deps.append(json.loads(upstream.get("runtime_json") or "{}"))
            previous = None
            if attempt["seq"] > 1:
                rows = self.ledger.list_attempts(task["task_id"])
                previous = json.loads(rows[-2].get("runtime_json") or "{}")
            if task_type == "media":
                runtime.update({"cwd": str(self.context.project_path), "workspace_mode": "media_shared"})
            else:
                runtime.update(
                    self.workspaces.prepare(
                        attempt_id,
                        deps,
                        previous,
                        native_windows_acl=executor_ref == "dsh:desktop",
                    )
                )
            directory = Path(runtime["cwd"]) / ".conductor" / "artifacts" / attempt_id
            directory.mkdir(parents=True, exist_ok=True)
            media_dir = directory / "media"
            if task_type in {"media", "hybrid"} or task.get("media_spec"):
                media_dir.mkdir(parents=True, exist_ok=True)
                runtime["media_output_dir"] = str(media_dir)
            validated_inputs = (
                validate_inputs(
                    task.get("inputs") or [],
                    [self.context.project_path, Path(runtime["cwd"])],
                    max_image_bytes=self.config.media_max_image_bytes,
                    max_video_bytes=self.config.media_max_video_bytes,
                )
                if task.get("inputs")
                else []
            )
            from importlib.resources import files

            (directory / "delivery.schema.json").write_text(
                files("conductor").joinpath("schemas/delivery.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (directory / "delivery-context.json").write_text(
                dumps({"task_id": task["task_id"], "attempt_id": attempt_id}),
                encoding="utf-8",
            )
            validator = directory / "validate-delivery.ps1"
            validator.write_text(
                files("conductor").joinpath("validation/validate-delivery.ps1").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            runtime["delivery_path"] = str(directory / "delivery.json")
            envelope = build_envelope(
                task_id=task["task_id"],
                attempt_id=attempt_id,
                requirement_ids=self.ledger.linked_requirements(task["task_id"]),
                goal=task["description"] or task["title"],
                scope=task["scope"],
                out_of_scope=task["out_of_scope"],
                acceptance_criteria=task["acceptance_criteria"],
                executor=executor_ref,
                delivery_path=runtime["delivery_path"],
                task_type=task_type if task_type != "code" else None,
                inputs=validated_inputs or None,
                media_spec=task.get("media_spec") or None,
                media_output_dir=runtime.get("media_output_dir"),
            )
            prompt = render_prompt(envelope)
            quote = lambda value: "'" + str(value).replace("'", "''") + "'"
            prompt += (
                "\n## delivery_preflight\n先写 delivery.draft.json，完成全部操作后用当前权威 schema 做只读预检：\n"
                "& 'C:\\Program Files\\PowerShell\\7\\pwsh.exe' -File "
                + quote(validator)
                + " -Path "
                + quote(directory / "delivery.draft.json")
                + "\n只在预检退出0后，将本次 draft 原子替换到上述 delivery_path；检查失败先修正格式。"
                "预检通过不代表验收通过。未完成的检查标记false，未知退出码省略，不能填null或添加note字段。\n"
            )
            if executor_ref == "dsh:desktop":
                runtime["execution_options"] = frozen or self._current_execution_options()
                prompt += (
                    "\n## 本次生效执行选项\n"
                    + dumps(runtime["execution_options"])
                    + "\n以上是本次执行路由；reasoning_effort=null 表示不声明。任务历史文字中的旧执行选项已被本次配置替代，业务范围与验收标准仍须遵守。\n"
                )
            review = self.ledger.latest_review(task["task_id"])
            if review and review["status"] == "failed":
                prompt += "\n## rework_findings\n" + dumps(review["findings"]) + "\n针对上述发现整改，逐条报告复验结果。\n"
            elif previous and previous.get("failure_reason"):
                prompt += (
                    "\n## rework_findings\n上次原生执行已结束，但交付无效："
                    + previous["failure_reason"]
                    + "。修正本次交付，使用新的 task/attempt 标识和 delivery_path。\n"
                )
            adapter = self.registry.executor_for(executor_ref)
            if ref_prefix(executor_ref) == "intercom":
                raise ConductorError("executor_unavailable", "Intercom 尚未提供可恢复的运行与取消契约")
            route = None
            if executor_ref == "dsh:desktop":
                route = {**runtime["execution_options"], "dispatch_source": runtime["dispatch_source"]}
            elif ref_prefix(executor_ref) == "codex" and hasattr(adapter, "_resolve_route_options"):
                route = adapter._resolve_route_options(executor_ref)
                runtime["execution_options"] = route
            open_kwargs = {
                "project_id": self.context.project_id,
                "cwd": runtime["cwd"],
                "ref": executor_ref,
                "role": "exec",
                "run_id": attempt_id,
            }
            if route:
                open_kwargs["route"] = route
            handle = adapter.open_for(**open_kwargs)
            runtime.update(agent_name=handle.name, pane_id=handle.pane_id, dispatch_state="sending")
            self.ledger.update_attempt(
                attempt_id,
                runtime_json=dumps(runtime),
                prompt_snapshot=prompt,
                agent_name=handle.name,
                pane_id=handle.pane_id,
                executor_ref=executor_ref,
            )
            sending = True
            dispatch_ref = (
                adapter.dispatch_attempt(handle, prompt, route=route)
                if route
                else adapter.dispatch_attempt(handle, prompt)
            )
            runtime["dispatch_state"] = "delivered"
            self.ledger.update_attempt(attempt_id, runtime_json=dumps(runtime))
            if self._require_task(task["task_id"])["status"] == "cancelling":
                self._sync(self._require_task(task["task_id"]))
                return {
                    "task_id": task["task_id"],
                    "attempt_id": attempt_id,
                    "status": self._require_task(task["task_id"])["status"],
                }
            self.ledger.commit_running(
                task["task_id"],
                token,
                {
                    **attempt,
                    "executor_ref": executor_ref,
                    "prompt_snapshot": prompt,
                    "agent_name": handle.name,
                    "pane_id": handle.pane_id,
                    "dispatch_ref": dispatch_ref,
                    "request_id": request_id,
                },
            )
            return {
                "task_id": task["task_id"],
                "attempt_id": attempt_id,
                "status": "running",
                "executor": executor_ref,
                "dispatch_ref": dispatch_ref,
                "workspace": runtime["cwd"],
            }
        except Exception as exc:
            runtime["dispatch_state"] = "unknown" if sending else "not_delivered"
            if not sending:
                runtime.update(drained=True, failure_class="configuration", error=str(exc), failure_reason=str(exc))
            self.ledger.update_attempt(attempt_id, runtime_json=dumps(runtime), status="unknown" if sending else "failed")
            self.ledger.set_task_status(
                task["task_id"],
                "blocked" if sending else "failed",
                blocked_reason="dispatch_unknown" if sending else str(exc),
                **({"dispatch_claim": None} if not sending else {}),
            )
            if sending:
                raise ConductorError("dispatch_unknown", f"派发结果未知，保留原 attempt，禁止重复提交: {attempt_id}") from exc
            raise

    @staticmethod
    def _handle(attempt: dict, runtime: dict) -> WorkerHandle:
        return WorkerHandle(
            name=runtime.get("agent_name", attempt.get("agent_name") or ""),
            kind="",
            pane_id=runtime.get("pane_id", ""),
            cwd=runtime.get("cwd", ""),
            harness=ref_prefix(attempt["executor_ref"]),
        )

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
        state = "unknown"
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
                self.ledger.set_task_status(
                    task["task_id"],
                    "failed",
                    blocked_reason=runtime.get("failure_class") or "executor_" + state,
                    dispatch_claim=None,
                )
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
                    if delivery.get("artifacts"):
                        delivery["artifacts"] = verify_delivery_artifacts(
                            delivery["artifacts"],
                            [self.context.project_path, Path(runtime.get("cwd", str(self.context.project_path)))],
                            max_image_bytes=self.config.media_max_image_bytes,
                            max_video_bytes=self.config.media_max_video_bytes,
                        )
                    self.ledger.save_delivery(attempt["attempt_id"], delivery)
                    if runtime.pop("delivery_error", None) is not None:
                        self.ledger.update_attempt(attempt["attempt_id"], runtime_json=dumps(runtime))
            elif state in {"working", "running"} and task["status"] == "blocked" and task["blocked_reason"] != "dispatch_unknown":
                self.ledger.set_task_status(task["task_id"], "running", blocked_reason=None)
        except ConductorError as exc:
            if exc.code in {"delivery_unparseable", "stale_delivery", "artifact_invalid"}:
                runtime["delivery_error"] = {
                    "code": exc.code,
                    "message": exc.message,
                    "path": runtime.get("delivery_path"),
                    "raw_preserved": True,
                }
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
