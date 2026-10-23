"""Durable same-user mailbox to the optional DSH Desktop Cordis plugin."""
from __future__ import annotations

import json
import time
from pathlib import Path

from conductor.adapters.base import WorkerHandle
from conductor.errors import ConductorError
from conductor.models import dumps


class DshDesktopAdapter:
    harness = "dsh"

    def __init__(self, project: Path, config):
        self.config = config
        self.root = Path(config.dsh_exchange_dir) if config.dsh_exchange_dir else project / ".conductor" / "dsh"

    def availability(self) -> dict:
        try:
            presence = json.loads((self.root / "presence.json").read_text(encoding="utf-8"))
            available = time.time() - presence["updated_at"] < 10
            if available and self.config.dsh_session_id:
                available = any(s["session_id"] == self.config.dsh_session_id for s in presence.get("sessions", []))
            return {"available": available, "sessions": presence.get("sessions", []), "verified": False}
        except (OSError, ValueError, KeyError):
            return {"available": False, "reason": "DSH Desktop 插件未连接", "verified": False}

    def open_for(self, *, project_id, cwd, ref, role="exec", run_id=""):
        if not self.availability()["available"]:
            raise ConductorError("executor_unavailable", "DSH Desktop 插件未连接；不会改用 CLI")
        if not self.config.dsh_session_id or not self.config.dsh_provider or not self.config.dsh_model:
            raise ConductorError("executor_unconfigured", "显式配置 DSH 原生父会话、provider 和 model")
        return WorkerHandle(run_id, "dsh-desktop", "", cwd, "dsh")

    def dispatch_attempt(self, handle, prompt):
        request = {"version": 1, "attempt_id": handle.name, "cwd": handle.cwd, "prompt": prompt,
                   "parent_session_id": self.config.dsh_session_id, "provider": self.config.dsh_provider,
                   "model": self.config.dsh_model}
        target = self.root / (handle.name + ".request.json")
        # Exclusive creation and atomic publication: a crash can never create a second request.
        temp = target.with_suffix(".new")
        with temp.open("x", encoding="utf-8") as stream:
            stream.write(dumps(request))
        if target.exists() or target.with_name(handle.name + ".running.json").exists():
            raise ConductorError("dispatch_unknown", "该尝试已存在，禁止重派")
        temp.replace(target)
        return handle.name

    def poll(self, handle):
        try:
            state = json.loads((self.root / (handle.name + ".state.json")).read_text(encoding="utf-8"))
            if state.get("attempt_id") != handle.name:
                return "unknown"
            value = state.get("status", "unknown")
            if value in {"completed", "failed", "cancelled"}:
                return "idle" if value == "completed" else value
            if not self.availability()["available"]:
                return "unknown"
            return value
        except (OSError, ValueError):
            return "working" if self.availability()["available"] else "unknown"

    def cancel(self, handle):
        path = self.root / (handle.name + ".cancel")
        path.touch(exist_ok=True)

    def details(self, handle):
        try:
            path = self.root / (handle.name + ".state.json")
            if path.stat().st_size > 2 * 1024 * 1024:
                return {}
            state = json.loads(path.read_text(encoding="utf-8"))
            if state.get("attempt_id") != handle.name:
                return {}
            return {"pending_approval_ids": state.get("pending_approval_ids", []),
                    "pending_approvals": state.get("pending_approvals", []),
                    **{key: state[key] for key in ("native_session_id", "provider", "model", "error") if key in state}}
        except (OSError, ValueError):
            return {}
