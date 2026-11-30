"""Cursor Agent CLI executor adapter (supports code and multimodal tasks such as Grok image gen)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

from conductor.adapters.base import WorkerHandle
from conductor.errors import ConductorError
from conductor.failures import classify_failure
from conductor.models import dumps


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".new")
    temp.write_text(dumps(payload), encoding="utf-8")
    temp.replace(path)


class CursorExecutorAdapter:
    """Manage asynchronous `cursor-agent` CLI runs or durable desktop mailbox runs."""

    harness = "cursor"

    def __init__(self, project: Path, config, *, runner=None):
        self.project = Path(project)
        self.config = config
        self.root = (
            Path(config.cursor_exchange_dir)
            if getattr(config, "cursor_exchange_dir", "")
            else self.project / ".conductor" / "cursor"
        )
        self._runner = runner
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._threads: dict[str, threading.Thread] = {}

    def capabilities(self) -> dict:
        return {
            "supports_code": True,
            "supports_image_in": True,
            "supports_image_out": True,
            "supports_video_in": True,
            "supports_video_out": True,
            "supports_cancel": True,
            "supports_resume": False,
        }

    def _resolve_binary(self) -> str | None:
        configured = (self.config.cursor_agent_bin or "cursor-agent").strip()
        if not configured:
            return None
        candidate = Path(configured)
        if candidate.is_file():
            return str(candidate)
        return shutil.which(configured)

    def _mailbox_online(self) -> bool:
        try:
            presence = json.loads((self.root / "presence.json").read_text(encoding="utf-8"))
            return time.time() - float(presence.get("updated_at", 0)) < 30
        except (OSError, ValueError, TypeError):
            return False

    def _resolve_mode(self, ref: str) -> str:
        target = ref.split(":", 1)[1] if ":" in ref else ""
        if target in {"mailbox", "desktop"}:
            return "mailbox"
        if target in {"cli", "agent"}:
            return "cli"
        configured = getattr(self.config, "cursor_exec_mode", "auto")
        if configured in {"cli", "mailbox"}:
            return configured
        if self._runner is not None or self._resolve_binary():
            return "cli"
        return "mailbox"

    def availability(self) -> dict:
        binary = self._resolve_binary()
        mailbox_online = self._mailbox_online()
        mode = getattr(self.config, "cursor_exec_mode", "auto")
        available = (
            self._runner is not None
            or (mode in {"auto", "cli"} and bool(binary))
            or (mode in {"auto", "mailbox"} and mailbox_online)
        )
        reason = ""
        if not available:
            reason = f"未找到 Cursor Agent CLI ({self.config.cursor_agent_bin})，且 Cursor 桌面邮箱未收到在线心跳"
        return {
            "available": available,
            "verified": False,
            "mode": mode,
            "binary": binary or self.config.cursor_agent_bin,
            "mailbox_dir": str(self.root),
            "mailbox_online": mailbox_online,
            "default_model": self.config.cursor_default_model or "",
            "capabilities": self.capabilities(),
            "reason": reason,
        }

    def _resolve_model(self, ref: str, route: dict | None = None) -> str:
        if isinstance(route, dict) and route.get("model"):
            return str(route["model"]).strip()
        target = ref.split(":", 1)[1] if ":" in ref else ""
        if target.startswith("model="):
            model = target.split("=", 1)[1].strip()
            if not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
                raise ConductorError("invalid_args", "Cursor model 名称包含非法字符")
            return model
        return (self.config.cursor_default_model or "").strip()

    def _state_path(self, attempt_id: str) -> Path:
        return self.root / f"{attempt_id}.state.json"

    def _read_state(self, attempt_id: str) -> dict:
        path = self._state_path(attempt_id)
        try:
            if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def open_for(self, *, project_id: str, cwd: str, ref: str, role: str = "exec", run_id: str = "", route=None) -> WorkerHandle:
        mode = self._resolve_mode(ref)
        if mode == "cli" and self._runner is None and not self._resolve_binary():
            raise ConductorError("executor_unavailable", f"未找到 Cursor Agent CLI ({self.config.cursor_agent_bin})")
        model = self._resolve_model(ref, route)
        self.root.mkdir(parents=True, exist_ok=True)
        handle_name = run_id or f"cursor-{project_id[:8]}-{int(time.time())}"
        _atomic_write_json(
            self._state_path(handle_name),
            {
                "attempt_id": handle_name,
                "status": "prepared",
                "mode": mode,
                "model": model,
                "cwd": cwd,
                "ref": ref,
                "updated_at": time.time(),
            },
        )
        return WorkerHandle(name=handle_name, kind=f"cursor-{mode}", pane_id=model, cwd=cwd, harness="cursor")

    def dispatch_attempt(self, handle: WorkerHandle, prompt: str, route=None) -> str:
        state_path = self._state_path(handle.name)
        existing = self._read_state(handle.name)
        if existing.get("status") in {"working", "running", "completed"}:
            raise ConductorError("dispatch_unknown", f"该 Cursor 尝试已存在，禁止重派: {handle.name}")

        mode = existing.get("mode") or ("mailbox" if handle.kind == "cursor-mailbox" else "cli")
        model = handle.pane_id or (route.get("model") if isinstance(route, dict) else "") or self.config.cursor_default_model
        log_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = log_dir / "cursor.stdout.log"
        stderr_path = log_dir / "cursor.stderr.log"
        prompt_path = log_dir / "cursor.prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")

        if mode == "mailbox":
            request = {
                "version": 1,
                "attempt_id": handle.name,
                "cwd": handle.cwd,
                "model": model,
                "prompt": prompt,
                "route": route or {},
                "created_at": time.time(),
            }
            target = self.root / f"{handle.name}.request.json"
            temp = target.with_suffix(".new")
            with temp.open("x", encoding="utf-8") as stream:
                stream.write(dumps(request))
            if target.exists():
                raise ConductorError("dispatch_unknown", f"该尝试请求已存在，禁止重派: {handle.name}")
            temp.replace(target)
            _atomic_write_json(
                state_path,
                {
                    "attempt_id": handle.name,
                    "status": "working",
                    "mode": "mailbox",
                    "model": model,
                    "cwd": handle.cwd,
                    "updated_at": time.time(),
                },
            )
            return handle.name

        if self._runner is not None:
            _atomic_write_json(
                state_path,
                {
                    "attempt_id": handle.name,
                    "status": "working",
                    "model": model,
                    "cwd": handle.cwd,
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                    "updated_at": time.time(),
                },
            )

            def _run_injected():
                try:
                    result = self._runner(handle, prompt, model)
                    code = int(result.get("exit_code", 0)) if isinstance(result, dict) else 0
                    out = result.get("stdout", "") if isinstance(result, dict) else str(result or "")
                    err = result.get("stderr", "") if isinstance(result, dict) else ""
                    stdout_path.write_text(out, encoding="utf-8")
                    stderr_path.write_text(err, encoding="utf-8")
                    current = self._read_state(handle.name)
                    if current.get("status") == "cancelled":
                        return
                    status = "completed" if code == 0 else "failed"
                    payload = {
                        "attempt_id": handle.name,
                        "status": status,
                        "exit_code": code,
                        "model": model,
                        "cwd": handle.cwd,
                        "stdout_path": str(stdout_path),
                        "stderr_path": str(stderr_path),
                        "drained": True,
                        "updated_at": time.time(),
                    }
                    if code != 0:
                        payload["error"] = (err or out or f"cursor-agent 退出码 {code}").strip()[:4000]
                        payload.update(classify_failure(payload["error"]))
                    _atomic_write_json(state_path, payload)
                except Exception as exc:
                    _atomic_write_json(
                        state_path,
                        {
                            "attempt_id": handle.name,
                            "status": "failed",
                            "model": model,
                            "cwd": handle.cwd,
                            "error": str(exc),
                            "drained": True,
                            "updated_at": time.time(),
                            **classify_failure(str(exc)),
                        },
                    )

            thread = threading.Thread(target=_run_injected, daemon=True)
            with self._lock:
                self._threads[handle.name] = thread
            thread.start()
            return handle.name

        binary = self._resolve_binary()
        if not binary:
            raise ConductorError("executor_unavailable", f"未找到 Cursor Agent CLI ({self.config.cursor_agent_bin})")

        cmd = [binary, "-p"]
        if not any(arg == "--output-format" or arg.startswith("--output-format=") for arg in self.config.cursor_extra_args):
            cmd.extend(["--output-format", "stream-json"])
        if model:
            cmd.extend(["--model", model])
        cmd.extend(self.config.cursor_extra_args)

        stdout_file = stdout_path.open("wb")
        stderr_file = stderr_path.open("wb")
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=handle.cwd,
                stdin=subprocess.PIPE,
                stdout=stdout_file,
                stderr=stderr_file,
                creationflags=creationflags,
            )
            if proc.stdin is not None:
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
        except OSError as exc:
            stdout_file.close()
            stderr_file.close()
            raise ConductorError("runtime_failed", f"启动 Cursor Agent 失败: {exc}") from exc

        _atomic_write_json(
            state_path,
            {
                "attempt_id": handle.name,
                "status": "working",
                "pid": proc.pid,
                "mode": "cli",
                "model": model,
                "cwd": handle.cwd,
                "stdout_path": str(stdout_path),
                "stderr_path": str(stderr_path),
                "updated_at": time.time(),
            },
        )

        def _watch_proc():
            try:
                code = proc.wait()
            finally:
                stdout_file.close()
                stderr_file.close()
                with self._lock:
                    self._procs.pop(handle.name, None)
            current = self._read_state(handle.name)
            if current.get("status") == "cancelled":
                current.update(drained=True, exit_code=code, updated_at=time.time())
                _atomic_write_json(state_path, current)
                return
            status = "completed" if code == 0 else "failed"
            payload = {
                "attempt_id": handle.name,
                "status": status,
                "pid": proc.pid,
                "mode": "cli",
                "exit_code": code,
                "model": model,
                "cwd": handle.cwd,
                "stdout_path": str(stdout_path),
                "stderr_path": str(stderr_path),
                "drained": True,
                "updated_at": time.time(),
            }
            if code != 0:
                err_text = ""
                try:
                    err_text = stderr_path.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    pass
                payload["error"] = (err_text or f"cursor-agent 退出码 {code}")[:4000]
                payload.update(classify_failure(payload["error"]))
            _atomic_write_json(state_path, payload)

        with self._lock:
            self._procs[handle.name] = proc
        watcher = threading.Thread(target=_watch_proc, daemon=True)
        with self._lock:
            self._threads[handle.name] = watcher
        watcher.start()
        return handle.name

    def poll(self, handle: WorkerHandle) -> str:
        state = self._read_state(handle.name)
        if state.get("attempt_id") != handle.name:
            return "unknown"
        value = state.get("status", "unknown")
        if value == "completed":
            return "idle" if state.get("drained", True) else "working"
        if value in {"failed", "cancelled"}:
            return value if state.get("drained", True) else "working"
        if value in {"working", "running", "prepared"}:
            return "working"
        return "unknown"

    def cancel(self, handle: WorkerHandle) -> None:
        state = self._read_state(handle.name)
        if state.get("mode") == "mailbox":
            (self.root / f"{handle.name}.cancel").touch(exist_ok=True)
        with self._lock:
            proc = self._procs.get(handle.name)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        state.update(
            attempt_id=handle.name,
            status="cancelled",
            drained=proc is None or proc.poll() is not None,
            updated_at=time.time(),
        )
        _atomic_write_json(self._state_path(handle.name), state)

    def details(self, handle: WorkerHandle) -> dict:
        state = self._read_state(handle.name)
        if state.get("attempt_id") != handle.name:
            return {}
        return {
            key: state[key]
            for key in (
                "mode",
                "pid",
                "model",
                "exit_code",
                "error",
                "failure_class",
                "classifier_revision",
                "drained",
                "stdout_path",
                "stderr_path",
                "updated_at",
            )
            if key in state
        }
