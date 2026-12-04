"""Task lifecycle helpers and idempotent exit-record reconciliation."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from conductor.errors import BridgeError
from conductor.store import BridgeStore, TERMINAL_TASK_STATUSES

VALID_LIFECYCLES = frozenset({"attached", "detached"})


def normalize_lifecycle(value: str | None, *, default: str = "detached") -> str:
    raw = (value or "").strip().lower()
    if not raw:
        raw = (default or "detached").strip().lower()
    if raw not in VALID_LIFECYCLES:
        raise BridgeError("invalid_args", f"不支持的 lifecycle 策略: {value}（可选: attached / detached）")
    return raw


def exit_record_path(task: dict[str, Any]) -> Path | None:
    marker = task.get("cancel_marker")
    if marker:
        return Path(marker).with_suffix(".exit.json")
    stdout_path = task.get("stdout_path")
    task_id = task.get("task_id")
    if stdout_path and task_id:
        return Path(stdout_path).parent / f"{task_id}.exit.json"
    return None


def read_exit_record(task: dict[str, Any]) -> dict[str, Any] | None:
    path = exit_record_path(task)
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_text_safe(path_str: str) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_file():
        return ""
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def reconcile_task(
    store: BridgeStore,
    task: dict[str, Any],
    *,
    result_extractor: Callable[[str, str], str] | None = None,
) -> dict[str, Any]:
    """Reconcile an active CLI task against its supervisor `.exit.json` record (idempotent)."""
    if not task or task.get("status") in TERMINAL_TASK_STATUSES:
        return task

    record = read_exit_record(task)
    if record is None:
        return task

    task_id = task["task_id"]
    current = store.get_task(task_id)
    if not current or current.get("status") in TERMINAL_TASK_STATUSES:
        return current or task

    reason = str(record.get("reason") or "exited").strip().lower()
    raw_code = record.get("exit_code")
    exit_code = int(raw_code) if raw_code is not None else 0
    finished_at = float(record.get("finished_at") or time.time())

    if reason == "owner_exited":
        return (
            store.update_task(
                task_id,
                status="cancelled",
                exit_code=exit_code,
                progress_text="所属调用方已退出，任务随之终止",
                finished_at=finished_at,
            )
            or current
        )

    if reason == "cancelled":
        return (
            store.update_task(
                task_id,
                status="cancelled",
                exit_code=exit_code,
                progress_text="已中止",
                finished_at=finished_at,
            )
            or current
        )

    out_text = _read_text_safe(current.get("stdout_path", ""))
    err_text = _read_text_safe(current.get("stderr_path", ""))
    if result_extractor is None:
        from conductor.executors import extract_result_text

        result_extractor = extract_result_text

    status = "completed" if exit_code == 0 else "failed"
    return (
        store.update_task(
            task_id,
            status=status,
            exit_code=exit_code,
            result_text=result_extractor(out_text, err_text),
            error_text="" if exit_code == 0 else (err_text or out_text or f"CLI 退出码 {exit_code}").strip()[-4000:],
            progress_text="执行完成" if exit_code == 0 else f"执行失败 (exit={exit_code})",
            finished_at=finished_at,
        )
        or current
    )


def reconcile_active(store: BridgeStore) -> list[dict[str, Any]]:
    """Reconcile all active CLI tasks in the store."""
    results: list[dict[str, Any]] = []
    for task in store.active_tasks():
        if task.get("executor_mode") == "cli":
            results.append(reconcile_task(store, task))
    return results
