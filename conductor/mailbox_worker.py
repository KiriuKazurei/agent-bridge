"""Desktop mailbox worker protocol for Cursor, Antigravity, and Codex Desktop sessions."""
from __future__ import annotations

import json
from pathlib import Path
import time

from conductor.errors import ConductorError
from conductor.failures import classify_failure
from conductor.models import check_id, dumps

MAILBOX_HARNESSES = ("cursor", "antigravity", "codex")


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".new")
    temp.write_text(dumps(payload), encoding="utf-8")
    temp.replace(path)


def _mailbox_root(gateway, harness: str) -> Path:
    if harness not in MAILBOX_HARNESSES:
        raise ConductorError("invalid_args", f"mailbox 仅支持 {', '.join(MAILBOX_HARNESSES)}")
    adapter = gateway.registry.executors.get(harness)
    if adapter is None or not hasattr(adapter, "root"):
        raise ConductorError("unknown_executor", f"未找到 {harness} 邮箱目录")
    return Path(adapter.root)


def _touch_presence(root: Path, harness: str, context) -> None:
    _atomic_write_json(
        root / "presence.json",
        {
            "harness": harness,
            "updated_at": time.time(),
            "session_id": context.session_id,
            "brain_id": context.brain_id,
            "host": context.host,
            "owner": context.owner,
        },
    )


def _read_json(path: Path) -> dict:
    try:
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def worker_inbox(gateway, harness: str, *, include_claimed: bool = False) -> dict:
    """List pending desktop mailbox tasks for Cursor/Antigravity and refresh online presence."""
    root = _mailbox_root(gateway, harness)
    root.mkdir(parents=True, exist_ok=True)
    _touch_presence(root, harness, gateway.context)
    items = []
    cancellations = []
    for req_path in sorted(root.glob("*.request.json")):
        req = _read_json(req_path)
        attempt_id = req.get("attempt_id")
        if not isinstance(attempt_id, str) or not attempt_id:
            continue
        state = _read_json(root / f"{attempt_id}.state.json")
        if (root / f"{attempt_id}.cancel").exists():
            if state.get("claimed_by") == f"{gateway.context.host}:{gateway.context.session_id or gateway.context.owner}":
                cancellations.append(attempt_id)
            continue
        if state.get("status") in {"completed", "failed", "cancelled"}:
            continue
        claimed = bool(state.get("claimed_by"))
        if claimed and not include_claimed:
            continue
        prompt = req.get("prompt", "")
        items.append(
            {
                "attempt_id": attempt_id,
                "cwd": req.get("cwd", ""),
                "model": req.get("model", ""),
                "status": state.get("status", "working"),
                "claimed_by": state.get("claimed_by"),
                "created_at": req.get("created_at"),
                "prompt_preview": prompt[:300] if isinstance(prompt, str) else "",
            }
        )
    return {
        "harness": harness,
        "mailbox_dir": str(root),
        "presence_updated": True,
        "items": items,
        "cancel_requested": cancellations,
    }


def worker_claim(gateway, harness: str, attempt_id: str) -> dict:
    """Claim a pending mailbox task and return the full prompt, cwd, and model for execution."""
    check_id(attempt_id, "attempt_id")
    root = _mailbox_root(gateway, harness)
    root.mkdir(parents=True, exist_ok=True)
    _touch_presence(root, harness, gateway.context)
    req_path = root / f"{attempt_id}.request.json"
    if not req_path.is_file():
        raise ConductorError("not_found", f"邮箱中不存在待执行尝试: {attempt_id}")
    if (root / f"{attempt_id}.cancel").exists():
        raise ConductorError("cancelled", f"该尝试已被取消: {attempt_id}")
    req = _read_json(req_path)
    state_path = root / f"{attempt_id}.state.json"
    state = _read_json(state_path)
    if state.get("status") in {"completed", "failed", "cancelled"}:
        raise ConductorError("invalid_state", f"该尝试已处于终态: {state.get('status')}")
    claimer = f"{gateway.context.host}:{gateway.context.session_id or gateway.context.owner}"
    if state.get("claimed_by") and state["claimed_by"] != claimer:
        raise ConductorError("already_claimed", f"该尝试已被其他会话认领: {state['claimed_by']}")
    state.update(
        attempt_id=attempt_id,
        status="running",
        mode="mailbox",
        model=req.get("model", state.get("model", "")),
        cwd=req.get("cwd", state.get("cwd", "")),
        claimed_by=claimer,
        claimed_at=time.time(),
        updated_at=time.time(),
    )
    _atomic_write_json(state_path, state)
    return {
        "harness": harness,
        "attempt_id": attempt_id,
        "cwd": req.get("cwd", ""),
        "model": req.get("model", ""),
        "route": req.get("route", {}),
        "prompt": req.get("prompt", ""),
        "claimed_by": claimer,
    }


def worker_complete(gateway, harness: str, attempt_id: str, status: str, *, error: str = "") -> dict:
    """Report completion or failure after writing delivery.json (and any media artifacts)."""
    check_id(attempt_id, "attempt_id")
    if status not in {"completed", "failed", "cancelled"}:
        raise ConductorError("invalid_args", "status 只能是 completed、failed 或 cancelled")
    root = _mailbox_root(gateway, harness)
    root.mkdir(parents=True, exist_ok=True)
    _touch_presence(root, harness, gateway.context)
    state_path = root / f"{attempt_id}.state.json"
    state = _read_json(state_path)
    if not state and not (root / f"{attempt_id}.request.json").is_file():
        raise ConductorError("not_found", f"未找到尝试状态: {attempt_id}")
    if (root / f"{attempt_id}.cancel").exists():
        if state.get("claimed_by") and state["claimed_by"] != f"{gateway.context.host}:{gateway.context.session_id or gateway.context.owner}":
            raise ConductorError("not_owner", "取消请求需要由认领此尝试的会话确认")
        status = "cancelled"
    state.update(
        attempt_id=attempt_id,
        status=status,
        mode="mailbox",
        drained=True,
        completed_by=f"{gateway.context.host}:{gateway.context.session_id or gateway.context.owner}",
        updated_at=time.time(),
    )
    if status == "failed":
        msg = (error or "桌面端执行器报告失败").strip()[:4000]
        state["error"] = msg
        state.update(classify_failure(msg))
    _atomic_write_json(state_path, state)
    req_path = root / f"{attempt_id}.request.json"
    req_path.unlink(missing_ok=True)
    return {
        "harness": harness,
        "attempt_id": attempt_id,
        "status": status,
        "drained": True,
    }
