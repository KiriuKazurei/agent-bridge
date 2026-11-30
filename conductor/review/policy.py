"""Reviewer separation and evidence rules. The executor cannot accept its own harness."""

from __future__ import annotations

from conductor.adapters.registry import ref_prefix
from conductor.errors import ConductorError
from conductor.models import evidence_is_verifiable, validate_evidence


def assert_reviewer_separated(executor_ref: str, reviewer_ref: str) -> None:
    if ref_prefix(executor_ref) == ref_prefix(reviewer_ref):
        raise ConductorError(
            "reviewer_not_independent",
            "验收 harness 必须和执行 harness 不同",
        )


def normalize_findings(findings) -> list:
    if findings is None:
        return []
    if not isinstance(findings, list):
        raise ConductorError("invalid_args", "findings 必须是数组")
    normalized = []
    for index, item in enumerate(findings):
        if not isinstance(item, dict):
            raise ConductorError("invalid_args", f"findings[{index}] 必须是对象")
        extra = set(item) - {"severity", "message"}
        if extra:
            raise ConductorError("unknown_field", f"findings[{index}] 含未知字段")
        message = item.get("message")
        if not isinstance(message, str) or not message.strip():
            raise ConductorError("invalid_args", f"findings[{index}].message 不能为空")
        severity = item.get("severity", "major")
        if severity not in {"minor", "major", "blocker"}:
            raise ConductorError("invalid_args", "severity 只能是 minor、major 或 blocker")
        normalized.append({"severity": severity, "message": message.strip()})
    return normalized


def prepare_evidence(evidence, *, decision: str) -> list:
    if evidence is None:
        evidence = []
    if decision == "reject" and evidence == []:
        return []
    checked = validate_evidence(evidence)
    if decision == "accept" and not evidence_is_verifiable(checked):
        raise ConductorError("evidence_required", "accept 至少需要一条可核验证据：exit_code 为 0 的命令、日志路径、diff 路径或产物路径")
    return checked


def build_review_brief(*, task: dict, attempt: dict, delivery: dict | None, criteria: list[str]) -> str:
    lines = [
        "# Conductor Review",
        "只读验收。不要修改文件，不要把任务标成 accepted。",
        f"task_id: {task['task_id']}",
        f"attempt_id: {attempt['attempt_id']}",
        f"executor: {attempt['executor_ref']}",
        f"task_type: {task.get('task_type', 'code')}",
        "",
        "## goal",
        task["description"],
        "",
        "## scope",
        task["scope"],
        "",
        "## acceptance_criteria",
    ]
    lines.extend(f"- {item}" for item in criteria)
    lines.extend(["", "## delivery", delivery["summary"] if delivery else "(无交付)"])
    if delivery:
        lines.append("files: " + ", ".join(delivery["files"]))
        lines.append("diff_stat: " + delivery["diff_stat"])
        artifacts = delivery.get("artifacts") or []
        if artifacts:
            lines.extend(["", "## artifacts"])
            for art in artifacts:
                meta = [art.get("kind", "file"), art.get("mime_type", ""), f"{art.get('size_bytes', 0)} bytes"]
                if art.get("width") and art.get("height"):
                    meta.append(f"{art['width']}x{art['height']}")
                if art.get("duration_seconds") is not None:
                    meta.append(f"{art['duration_seconds']}s")
                lines.append(f"- [{art.get('artifact_id')}] ({', '.join(m for m in meta if m)}) path={art.get('path')} sha256={art.get('sha256')}")
    lines.extend(
        [
            "",
            "请列出缺陷。若通过，给出可复核的命令、日志、diff 或 artifact 证据，由主控调用 conductor_review_submit。",
        ]
    )
    return "\n".join(lines)
