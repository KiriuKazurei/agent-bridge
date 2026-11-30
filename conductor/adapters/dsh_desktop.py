"""Durable same-user mailbox to the optional DSH Desktop Cordis plugin."""
from __future__ import annotations

import json
import time
import hashlib
from pathlib import Path

from conductor.adapters.base import WorkerHandle
from conductor.errors import ConductorError
from conductor.models import dumps
from conductor.failures import classify_failure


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
            cooldown = next((item for item in presence.get("cooldowns", [])
                if item.get("provider") == self.config.dsh_provider and item.get("model") == self.config.dsh_model
                and item.get("retry_at", 0) > time.time()), None)
            configured = bool(self.config.dsh_session_id and self.config.dsh_provider and self.config.dsh_model)
            return {"available": available, "sessions": presence.get("sessions", []), "verified": False,
                    "plugin_revision": presence.get("plugin_revision"), "last_heartbeat": presence.get("updated_at"),
                    "route_configured": configured, "route_ready": available and configured and cooldown is None,
                    "route_cooldown": cooldown, "projects": presence.get("projects", [])}
        except (OSError, ValueError, KeyError):
            return {"available": False, "reason": "DSH Desktop 插件未连接", "verified": False}

    def _route(self, route: dict | None) -> dict:
        if not route:
            return {"parent_session_id": self.config.dsh_session_id, "provider": self.config.dsh_provider,
                    "model": self.config.dsh_model, "reasoning_effort": self.config.dsh_reasoning_effort}
        if not route.get("parent_session_id") or not route.get("provider") or not route.get("model"):
            raise ConductorError("executor_unconfigured", "恢复尝试缺少冻结的 DSH 父会话、provider 或 model")
        return {"parent_session_id": route["parent_session_id"], "provider": route["provider"],
                "model": route["model"], "reasoning_effort": route.get("reasoning_effort")}

    def _route_online(self, selected: dict) -> bool:
        try:
            presence = json.loads((self.root / "presence.json").read_text(encoding="utf-8"))
            return (time.time() - presence["updated_at"] < 10 and any(
                item.get("session_id") == selected["parent_session_id"] for item in presence.get("sessions", [])))
        except (OSError, ValueError, KeyError):
            return False

    def open_for(self, *, project_id, cwd, ref, role="exec", run_id="", route=None):
        selected = self._route(route)
        if route is None:
            if not self.availability()["available"]:
                raise ConductorError("executor_unavailable", "DSH Desktop 插件未连接；不会改用 CLI")
            if not self.config.dsh_session_id or not self.config.dsh_provider or not self.config.dsh_model:
                raise ConductorError("executor_unconfigured", "显式配置 DSH 原生父会话、provider 和 model")
        elif not self._route_online(selected):
            raise ConductorError("executor_unavailable", "冻结的 DSH 父会话不在线；不会改用其他会话或 CLI")
        return WorkerHandle(run_id, "dsh-desktop", "", cwd, "dsh")

    def preflight(self, route=None):
        self.open_for(project_id="", cwd="", ref="dsh:desktop", route=route)
        selected = self._route(route)
        try:
            presence = json.loads((self.root / "presence.json").read_text(encoding="utf-8"))
            for cooldown in presence.get("cooldowns", []):
                if (cooldown.get("provider") == selected["provider"] and cooldown.get("model") == selected["model"]
                        and cooldown.get("retry_at", 0) > time.time()):
                    raise ConductorError("model_cooling_down", f"当前 provider/model 正在退避，最早重试时间 {cooldown['retry_at']}")
        except (OSError, ValueError):
            pass

    def dispatch_attempt(self, handle, prompt, route=None):
        selected = self._route(route)
        request = {"version": 1, "attempt_id": handle.name, "cwd": handle.cwd, "prompt": prompt,
                   "parent_session_id": selected["parent_session_id"], "provider": selected["provider"],
                   "model": selected["model"]}
        request["execution_options"] = {"reasoning_effort": selected["reasoning_effort"]}
        request['dispatch_source'] = (route or {}).get('dispatch_source')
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
                if state.get("drained") is False:
                    return "unknown"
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
            terminal = state.get("status") in {"completed", "failed", "cancelled"}
            metadata = classify_failure(state["error"]) if state.get("error") else {}
            recomputed = metadata.copy()
            metadata.update({key: state[key] for key in ("failure_class", "classifier_revision", "retry_after", "retry_at", "native_tool_calls", "native_tool_results", "native_progress", "native_retries", "error_path", "plugin_revision", "effective_options", "available_models", "model_catalog_error") if key in state})
            if recomputed.get("retry_at", 0) > metadata.get("retry_at", 0):
                metadata.update(retry_at=recomputed["retry_at"], retry_after=recomputed["retry_after"])
            if "failure_class" in state:
                metadata.update(stored_failure_class=state["failure_class"],
                    recomputed_failure_class=recomputed.get("failure_class"), recomputed_classifier_revision=recomputed.get("classifier_revision"),
                    classifier_revision=state.get("classifier_revision", "legacy"))
            if terminal:
                metadata["drained"] = state.get("drained", True)  # v0.2 terminal states followed native dispose.
            metadata["last_heartbeat"] = state.get("updated_at")
            if metadata.get("retry_after") and not metadata.get("retry_at"):
                metadata["retry_at"] = state.get("updated_at", time.time()) + metadata["retry_after"]
            return {**metadata, "pending_approval_ids": state.get("pending_approval_ids", []),
                    "pending_approvals": state.get("pending_approvals", []),
                    **{key: state[key] for key in ("native_session_id", "provider", "model", "error") if key in state}}
        except (OSError, ValueError):
            return {}

    def failure_evidence(self, handle):
        """Read immutable native evidence; do not follow a state-supplied log path."""
        if (self.root / (handle.name + ".request.json")).exists():
            raise ConductorError("retry_not_drained", "原尝试仍有待消费请求，不能重评估为可恢复")
        path = self.root / (handle.name + ".state.json")
        if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
            raise ConductorError("failure_evidence_invalid", "原生状态超过大小限制")
        raw = path.read_bytes()
        state = json.loads(raw.decode("utf-8"))
        if state.get("attempt_id") != handle.name:
            raise ConductorError("failure_evidence_invalid", "原生状态不属于当前尝试")
        error_path = self.root / (handle.name + ".error.log")
        error_bytes = b""
        if error_path.exists():
            if error_path.is_symlink() or error_path.stat().st_size > 2 * 1024 * 1024:
                raise ConductorError("failure_evidence_invalid", "原始错误日志路径或大小无效")
            error_bytes = error_path.read_bytes()
        return {"state": state, "error": error_bytes.decode("utf-8") if error_bytes else state.get("error", ""),
                "source_sha256": hashlib.sha256(raw + b"\0" + error_bytes).hexdigest(), "state_path": str(path)}
