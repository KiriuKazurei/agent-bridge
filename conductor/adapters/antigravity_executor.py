"""Antigravity (Agy) executor adapter supporting both CLI (`agy`) and durable file mailbox."""
from __future__ import annotations

import json
import os
from pathlib import Path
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


class AntigravityExecutorAdapter:
    """Execute tasks on Antigravity via `agy` CLI or durable `.conductor/antigravity/` mailbox."""

    harness = "antigravity"

    def __init__(self, project: Path, config, *, runner=None):
        self.project = Path(project)
        self.config = config
        self.root = (
            Path(config.antigravity_exchange_dir)
            if config.antigravity_exchange_dir
            else self.project / ".conductor" / "antigravity"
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

    def _resolve_cli(self) -> str | None:
        configured = (self.config.antigravity_cli_bin or "agy").strip()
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
        if target in {"cli", "sdk"}:
            return "cli"
        if target in {"mailbox", "desktop"}:
            return "mailbox"
        configured = self.config.antigravity_exec_mode
        if configured in {"cli", "mailbox"}:
            return configured
        if self._runner is not None or self._resolve_cli():
            return "cli"
        return "mailbox"

    def availability(self) -> dict:
        cli_bin = self._resolve_cli()
        mailbox_online = self._mailbox_online()
        mode = self.config.antigravity_exec_mode
        available = (
            self._runner is not None
            or (mode in {"auto", "cli"} and bool(cli_bin))
            or (mode in {"auto", "mailbox"} and mailbox_online)
        )
        reason = ""
        if not available:
            reason = "未检测到本地 agy CLI，且 Antigravity 邮箱未收到在线心跳"
        return {
            "available": available,
            "verified": False,
            "mode": mode,
            "cli_binary": cli_bin or self.config.antigravity_cli_bin,
            "mailbox_dir": str(self.root),
            "mailbox_online": mailbox_online,
            "capabilities": self.capabilities(),
            "reason": reason,
        }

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
        if mode == "cli" and self._runner is None and not self._resolve_cli():
            raise ConductorError("executor_unavailable", f"未找到 Antigravity CLI ({self.config.antigravity_cli_bin})")
        self.root.mkdir(parents=True, exist_ok=True)
        handle_name = run_id or f"agy-{project_id[:8]}-{int(time.time())}"
        _atomic_write_json(
            self._state_path(handle_name),
            {
                "attempt_id": handle_name,
                "status": "prepared",
                "mode": mode,
                "cwd": cwd,
                "ref": ref,
                "updated_at": time.time(),
            },
        )
        return WorkerHandle(name=handle_name, kind=f"antigravity-{mode}", pane_id=mode, cwd=cwd, harness="antigravity")

    def dispatch_attempt(self, handle: WorkerHandle, prompt: str, route=None) -> str:
        mode = handle.pane_id or "mailbox"
        state_path = self._state_path(handle.name)
        existing = self._read_state(handle.name)
        if existing.get("status") in {"working", "running", "completed"}:
            raise ConductorError("dispatch_unknown", f"该 Antigravity 尝试已存在，禁止重派: {handle.name}")

        if mode == "mailbox":
            request = {
                "version": 1,
                "attempt_id": handle.name,
                "cwd": handle.cwd,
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
                    "cwd": handle.cwd,
                    "updated_at": time.time(),
                },
            )
            return handle.name

        log_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = log_dir / "antigravity.stdout.log"
        stderr_path = log_dir / "antigravity.stderr.log"

        if self._runner is not None:
            _atomic_write_json(
                state_path,
                {
                    "attempt_id": handle.name,
                    "status": "working",
                    "mode": "cli",
                    "cwd": handle.cwd,
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                    "updated_at": time.time(),
                },
            )

            def _run_injected():
                try:
                    result = self._runner(handle, prompt)
                    code = int(result.get("exit_code", 0)) if isinstance(result, dict) else 0
                    out = result.get("stdout", "") if isinstance(result, dict) else str(result or "")
                    err = result.get("stderr", "") if isinstance(result, dict) else ""
                    stdout_path.write_text(out, encoding="utf-8")
                    stderr_path.write_text(err, encoding="utf-8")
                    if self._read_state(handle.name).get("status") == "cancelled":
                        return
                    payload = {
                        "attempt_id": handle.name,
                        "status": "completed" if code == 0 else "failed",
                        "mode": "cli",
                        "exit_code": code,
                        "cwd": handle.cwd,
                        "stdout_path": str(stdout_path),
                        "stderr_path": str(stderr_path),
                        "drained": True,
                        "updated_at": time.time(),
                    }
                    if code != 0:
                        payload["error"] = (err or out or f"agy 退出码 {code}").strip()[:4000]
                        payload.update(classify_failure(payload["error"]))
                    _atomic_write_json(state_path, payload)
                except Exception as exc:
                    _atomic_write_json(
                        state_path,
                        {
                            "attempt_id": handle.name,
                            "status": "failed",
                            "mode": "cli",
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

        binary = self._resolve_cli()
        if not binary:
            raise ConductorError("executor_unavailable", f"未找到 Antigravity CLI ({self.config.antigravity_cli_bin})")

        stdout_file = stdout_path.open("wb")
        stderr_file = stderr_path.open("wb")
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                [binary, "-p"],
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
            raise ConductorError("runtime_failed", f"启动 Antigravity CLI 失败: {exc}") from exc

        _atomic_write_json(
            state_path,
            {
                "attempt_id": handle.name,
                "status": "working",
                "mode": "cli",
                "pid": proc.pid,
                "cwd": handle.cwd,
                "stdout_path": str(stdout_path),
                "stderr_path": str(stderr_path),
                "updated_at": time.time(),
            },
        )

        def _watch():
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
            payload = {
                "attempt_id": handle.name,
                "status": "completed" if code == 0 else "failed",
                "mode": "cli",
                "pid": proc.pid,
                "exit_code": code,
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
                payload["error"] = (err_text or f"agy 退出码 {code}")[:4000]
                payload.update(classify_failure(payload["error"]))
            _atomic_write_json(state_path, payload)

        with self._lock:
            self._procs[handle.name] = proc
        watcher = threading.Thread(target=_watch, daemon=True)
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
        mode = handle.pane_id or self._read_state(handle.name).get("mode", "mailbox")
        if mode == "mailbox":
            (self.root / f"{handle.name}.cancel").touch(exist_ok=True)
        with self._lock:
            proc = self._procs.get(handle.name)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        state = self._read_state(handle.name)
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
