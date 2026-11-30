"""Independent review, evidence verification, rework, and audit export."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from conductor.adapters.registry import ref_prefix, ref_target
from conductor.errors import ConductorError
from conductor.failures import INFRA_FAILURES, MANUAL_RECOVERY_FAILURES, classify_failure
from conductor.media import artifacts_snapshot, sha256_file
from conductor.models import check_id, dumps
from conductor.review.policy import (
    assert_reviewer_separated,
    build_review_brief,
    normalize_findings,
    prepare_evidence,
)
from conductor.workspaces import snapshot


class GatewayReviewMixin:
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
            source_fp = (
                artifacts_snapshot(delivery.get("artifacts") or [])
                if task.get("task_type") == "media"
                else snapshot(cwd)
            )
            self.ledger.insert_review(
                {
                    "review_id": review_id,
                    "task_id": task_id,
                    "attempt_id": attempt["attempt_id"],
                    "reviewer_ref": reviewer,
                    "status": "pending",
                    "draft_text": draft,
                    "source_snapshot": source_fp,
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
            if decision == "accept":
                if task.get("task_type") == "media":
                    found_delivery = self.ledger.latest_delivery(task_id)
                    current_fp = artifacts_snapshot((found_delivery[1].get("artifacts") or []) if found_delivery else [])
                else:
                    current_fp = snapshot(cwd)
                if review.get("source_snapshot") != current_fp:
                    self.ledger.finish_review(review["review_id"], "stale", [], [])
                    raise ConductorError("source_changed", "审查后源码或产物发生变化，请重新审查")
            normalized_evidence = self._verify_evidence(self._execute_allowlisted(evidence, cwd), decision, attempt, cwd)
            if decision == "accept":
                if task.get("task_type") == "media":
                    found_delivery = self.ledger.latest_delivery(task_id)
                    after_fp = artifacts_snapshot((found_delivery[1].get("artifacts") or []) if found_delivery else [])
                else:
                    after_fp = snapshot(cwd)
                if review.get("source_snapshot") != after_fp:
                    self.ledger.finish_review(review["review_id"], "stale", [], [])
                    raise ConductorError("source_changed", "验证命令改变了源码或产物，请重新审查")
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
                if (
                    runtime.get("failure_class") in INFRA_FAILURES
                    or current_class in INFRA_FAILURES | MANUAL_RECOVERY_FAILURES | {"upstream_denied"}
                ):
                    raise ConductorError(
                        "infra_retry_required",
                        "这是基础设施/上游请求失败，不消耗质量整改额度；按失败类别重评估后使用 conductor_retry",
                    )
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

    def audit_export(self) -> dict:
        self._need_connect()
        self._sync_all()
        return {"markdown": self._render_audit()}

    def _spawn_reviewer(self, reviewer_ref: str, brief: str) -> str:
        prefix = ref_prefix(reviewer_ref)
        target = ref_target(reviewer_ref)
        if prefix == "acp":
            return self.registry.acp.run(brief)["draft"]
        if prefix in {"codex", "cursor", "antigravity"} and target != "pane":
            return brief
        if prefix in {"cursor", "antigravity"}:
            raise ConductorError("invalid_args", f"{prefix} 验收在当前主控聊天完成，不启动 pane")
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
                actual_sha = sha256_file(path)
                if item["kind"] == "artifact" and item.get("sha256") and item["sha256"].lower() != actual_sha.lower():
                    raise ConductorError("evidence_invalid", "产物证据 sha256 与磁盘文件不一致")
                copied.update(
                    path=str(path),
                    sha256=actual_sha,
                    attempt_id=attempt["attempt_id"],
                    cwd=str(cwd),
                )
            verified.append(copied)
        return verified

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
            lines.append(
                f"- 依赖调整 `{change['change_id']}`，主控 `{change['brain_id']}`，任务 `{change['task_id']}`：{change['before']} -> {change['after']}；原因 {change['reason']}"
            )
        lines.extend(["", "## 任务"])
        for task in self.ledger.list_tasks():
            lines.append(f"### {task['task_id']} · {task['status']}")
            lines.append("")
            lines.append(task["title"])
            lines.append("")
            lines.append(f"- 执行器: `{task['executor']}`")
            lines.append(f"- 验收者: `{task['reviewer']}`")
            lines.append(f"- 主控: `{task['owner_brain_id']}`")
            lines.append(
                f"- 基础设施重试: {task['infra_retry_count']}/{task['infra_retry_limit']}；质量整改: {task['rework_count']}/{task['rework_limit']}"
            )
            for grant in self.ledger.retry_authorizations(task["task_id"]):
                lines.append(f"  - 用户追加 {grant['additional_attempts']} 次：{grant['user_reply']}")
            for grant in self.ledger.rework_authorizations(task["task_id"]):
                lines.append(f"  - 用户追加质量整改 {grant['additional_attempts']} 次：{grant['user_reply']}")
            for record in self.ledger.resume_records(task["task_id"]):
                lines.append(
                    f"  - 取消恢复 `{record['resume_id']}`：{record['from_attempt_id']} -> {record['to_attempt_id']}，预算不变；原因 {record['reason']}；授权 {record['user_reply']}"
                )
            for attempt in self.ledger.list_attempts(task["task_id"]):
                assessment = self.ledger.latest_failure_assessment(attempt["attempt_id"])
                if assessment:
                    lines.append(
                        f"  - 失败重评估 `{assessment['assessment_id']}`：{assessment['original_failure_class']} -> {assessment['reassessed_failure_class']}，允许恢复={assessment['recovery_allowed']}；证据 {assessment['source_sha256']}；原因 {assessment['reason']}"
                    )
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
