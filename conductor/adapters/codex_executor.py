"""Codex CLI & Desktop mailbox executor adapter.

Enables Antigravity (or Cursor / other controllers) to dispatch tasks to Codex
via `codex exec` CLI or durable `.conductor/codex/` desktop mailbox, with explicit
model, provider, profile, and reasoning effort selection.
"""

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
from conductor.codex_models import discover_codex_models
from conductor.errors import ConductorError
from conductor.failures import classify_failure
from conductor.models import dumps

_SAFE_VALUE_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
_VALID_SANDBOXES = frozenset({"read-only", "workspace-write", "danger-full-access", ""})


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.new")
    temp.write_text(dumps(payload), encoding="utf-8")
    for attempt in range(5):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


class CodexExecutorAdapter:
    """Manage asynchronous `codex exec` CLI runs or durable desktop mailbox runs."""

    harness = "codex"

    def __init__(self, project: Path, config, *, runner=None):
        self.project = Path(project)
        self.config = config
        self.root = (
            Path(config.codex_exchange_dir)
            if getattr(config, "codex_exchange_dir", "")
            else self.project / ".conductor" / "codex"
        )
        self._runner = runner
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._threads: dict[str, threading.Thread] = {}

    def capabilities(self) -> dict:
        return {
            "supports_code": True,
            "supports_image_in": True,
            "supports_image_out": False,
            "supports_video_in": False,
            "supports_video_out": False,
            "supports_cancel": True,
            "supports_resume": False,
        }

    def _resolve_binary(self) -> str | None:
        configured = (getattr(self.config, "codex_cli_bin", "codex") or "codex").strip()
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
        if target in {"cli", "exec"}:
            return "cli"
        configured = getattr(self.config, "codex_exec_mode", "auto")
        if configured in {"cli", "mailbox"}:
            return configured
        if self._runner is not None or self._resolve_binary():
            return "cli"
        return "mailbox"

    def _parse_ref_options(self, ref: str) -> dict[str, str]:
        """Parse `codex:model=foo,provider=magpie,effort=high,profile=dev,sandbox=workspace-write`."""
        target = ref.split(":", 1)[1] if ":" in ref else ""
        if not target or target in {"default", "auto", "cli", "exec", "mailbox", "desktop"}:
            return {}
        if "=" not in target:
            return {}
        parsed: dict[str, str] = {}
        for part in target.split(","):
            part = part.strip()
            if not part or "=" not in part:
                raise ConductorError("invalid_args", f"无效的 Codex 执行器参数片段: {part}")
            key, value = part.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key not in {"model", "provider", "effort", "reasoning_effort", "profile", "sandbox", "mode"}:
                raise ConductorError("invalid_args", f"不支持的 Codex 执行器参数: {key}")
            if not value or not _SAFE_VALUE_RE.fullmatch(value):
                raise ConductorError("invalid_args", f"Codex 参数 {key} 包含非法字符")
            if key == "reasoning_effort":
                key = "effort"
            if key == "sandbox" and value not in _VALID_SANDBOXES:
                raise ConductorError("invalid_args", f"无效的 Codex sandbox 模式: {value}")
            parsed[key] = value
        return parsed

    def _resolve_route_options(self, ref: str, route: dict | None = None) -> dict[str, str]:
        opts = self._parse_ref_options(ref)
        route_dict = route if isinstance(route, dict) else {}
        model = (
            str(route_dict.get("model") or "").strip()
            or opts.get("model", "")
            or (getattr(self.config, "codex_default_model", "") or "").strip()
        )
        provider = (
            str(route_dict.get("provider") or "").strip()
            or opts.get("provider", "")
            or (getattr(self.config, "codex_default_provider", "") or "").strip()
        )
        effort = (
            str(route_dict.get("reasoning_effort") or route_dict.get("effort") or "").strip()
            or opts.get("effort", "")
            or (getattr(self.config, "codex_reasoning_effort", "") or "").strip()
        )
        profile = str(route_dict.get("profile") or "").strip() or opts.get("profile", "")
        sandbox = (
            str(route_dict.get("sandbox") or "").strip()
            or opts.get("sandbox", "")
            or (getattr(self.config, "codex_sandbox", "workspace-write") or "").strip()
        )
        mode = opts.get("mode") or self._resolve_mode(ref)
        return {
            "mode": mode,
            "model": model,
            "provider": provider,
            "reasoning_effort": effort,
            "profile": profile,
            "sandbox": sandbox,
        }

    def availability(self) -> dict:
        binary = self._resolve_binary()
        mailbox_online = self._mailbox_online()
        mode = getattr(self.config, "codex_exec_mode", "auto")
        available = (
            self._runner is not None
            or (mode in {"auto", "cli"} and bool(binary))
            or (mode in {"auto", "mailbox"} and mailbox_online)
        )
        reason = ""
        if not available:
            reason = f"未找到 Codex CLI ({getattr(self.config, 'codex_cli_bin', 'codex')})，且 Codex 桌面邮箱未收到在线心跳"
        return {
            "available": available,
            "verified": False,
            "mode": mode,
            "binary": binary or getattr(self.config, "codex_cli_bin", "codex"),
            "mailbox_dir": str(self.root),
            "mailbox_online": mailbox_online,
            "default_model": getattr(self.config, "codex_default_model", "") or "",
            "default_provider": getattr(self.config, "codex_default_provider", "") or "",
            "reasoning_effort": getattr(self.config, "codex_reasoning_effort", "") or "",
            "sandbox": getattr(self.config, "codex_sandbox", "workspace-write") or "",
            "capabilities": self.capabilities(),
            "reason": reason,
        }

    def list_models(
        self,
        *,
        codex_home: Path | str | None = None,
        include_hidden: bool = False,
        fetch_remote: bool = False,
        provider_filter: str = "",
    ) -> dict:
        return discover_codex_models(
            codex_home=codex_home,
            include_hidden=include_hidden,
            fetch_remote=fetch_remote,
            provider_filter=provider_filter,
            config=self.config,
        )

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
        resolved = self._resolve_route_options(ref, route)
        mode = resolved["mode"]
        if mode == "cli" and self._runner is None and not self._resolve_binary():
            raise ConductorError("executor_unavailable", f"未找到 Codex CLI ({getattr(self.config, 'codex_cli_bin', 'codex')})")
        self.root.mkdir(parents=True, exist_ok=True)
        handle_name = run_id or f"codex-{project_id[:8]}-{int(time.time())}"
        _atomic_write_json(
            self._state_path(handle_name),
            {
                "attempt_id": handle_name,
                "status": "prepared",
                "mode": mode,
                "model": resolved["model"],
                "provider": resolved["provider"],
                "reasoning_effort": resolved["reasoning_effort"],
                "profile": resolved["profile"],
                "sandbox": resolved["sandbox"],
                "cwd": cwd,
                "ref": ref,
                "updated_at": time.time(),
            },
        )
        return WorkerHandle(name=handle_name, kind=f"codex-{mode}", pane_id=resolved["model"], cwd=cwd, harness="codex")

    @staticmethod
    def _build_cli_command(binary: str, cwd: str, resolved: dict[str, str], extra_args: list[str]) -> list[str]:
        if os.name == "nt" and binary.lower().endswith(".ps1"):
            shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary]
        else:
            cmd = [binary]
        cmd.extend(["exec", "--skip-git-repo-check", "-C", cwd])
        if "--json" not in extra_args:
            cmd.append("--json")
        if resolved.get("model"):
            cmd.extend(["--model", resolved["model"]])
        if resolved.get("provider"):
            cmd.extend(["-c", f"model_provider={_toml_string(resolved['provider'])}"])
        if resolved.get("reasoning_effort"):
            cmd.extend(["-c", f"model_reasoning_effort={_toml_string(resolved['reasoning_effort'])}"])
        if resolved.get("profile"):
            cmd.extend(["--profile", resolved["profile"]])
        if resolved.get("sandbox"):
            cmd.extend(["--sandbox", resolved["sandbox"]])
        if extra_args:
            cmd.extend(extra_args)
        cmd.append("-")
        return cmd

    def dispatch_attempt(self, handle: WorkerHandle, prompt: str, route=None) -> str:
        state_path = self._state_path(handle.name)
        existing = self._read_state(handle.name)
        if existing.get("status") in {"working", "running", "completed"}:
            raise ConductorError("dispatch_unknown", f"该 Codex 尝试已存在，禁止重派: {handle.name}")

        mode = existing.get("mode") or ("mailbox" if handle.kind == "codex-mailbox" else "cli")
        route_dict = route if isinstance(route, dict) else {}
        model = (
            existing.get("model")
            or handle.pane_id
            or str(route_dict.get("model") or "").strip()
            or getattr(self.config, "codex_default_model", "")
        )
        provider = (
            existing.get("provider")
            or str(route_dict.get("provider") or "").strip()
            or getattr(self.config, "codex_default_provider", "")
        )
        effort = (
            existing.get("reasoning_effort")
            or str(route_dict.get("reasoning_effort") or "").strip()
            or getattr(self.config, "codex_reasoning_effort", "")
        )
        profile = existing.get("profile") or str(route_dict.get("profile") or "").strip()
        sandbox = (
            existing.get("sandbox")
            or str(route_dict.get("sandbox") or "").strip()
            or getattr(self.config, "codex_sandbox", "workspace-write")
        )
        resolved = {
            "mode": mode,
            "model": model,
            "provider": provider,
            "reasoning_effort": effort,
            "profile": profile,
            "sandbox": sandbox,
        }

        log_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = log_dir / "codex.stdout.log"
        stderr_path = log_dir / "codex.stderr.log"
        prompt_path = log_dir / "codex.prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")

        if mode == "mailbox":
            request = {
                "version": 1,
                "attempt_id": handle.name,
                "cwd": handle.cwd,
                "model": model,
                "provider": provider,
                "reasoning_effort": effort,
                "profile": profile,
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
                    "provider": provider,
                    "reasoning_effort": effort,
                    "profile": profile,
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
                    "mode": "cli",
                    "model": model,
                    "provider": provider,
                    "reasoning_effort": effort,
                    "profile": profile,
                    "sandbox": sandbox,
                    "cwd": handle.cwd,
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                    "updated_at": time.time(),
                },
            )

            def _run_injected():
                try:
                    result = self._runner(handle, prompt, resolved)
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
                        "mode": "cli",
                        "exit_code": code,
                        "model": model,
                        "provider": provider,
                        "reasoning_effort": effort,
                        "profile": profile,
                        "sandbox": sandbox,
                        "cwd": handle.cwd,
                        "stdout_path": str(stdout_path),
                        "stderr_path": str(stderr_path),
                        "drained": True,
                        "updated_at": time.time(),
                    }
                    if code != 0:
                        payload["error"] = (err or out or f"codex exec 退出码 {code}").strip()[:4000]
                        payload.update(classify_failure(payload["error"]))
                    _atomic_write_json(state_path, payload)
                except Exception as exc:
                    _atomic_write_json(
                        state_path,
                        {
                            "attempt_id": handle.name,
                            "status": "failed",
                            "mode": "cli",
                            "model": model,
                            "provider": provider,
                            "reasoning_effort": effort,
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
            raise ConductorError("executor_unavailable", f"未找到 Codex CLI ({getattr(self.config, 'codex_cli_bin', 'codex')})")

        cmd = self._build_cli_command(binary, handle.cwd, resolved, list(getattr(self.config, "codex_extra_args", []) or []))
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
            raise ConductorError("runtime_failed", f"启动 Codex CLI 失败: {exc}") from exc

        _atomic_write_json(
            state_path,
            {
                "attempt_id": handle.name,
                "status": "working",
                "mode": "cli",
                "pid": proc.pid,
                "model": model,
                "provider": provider,
                "reasoning_effort": effort,
                "profile": profile,
                "sandbox": sandbox,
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
                "mode": "cli",
                "pid": proc.pid,
                "exit_code": code,
                "model": model,
                "provider": provider,
                "reasoning_effort": effort,
                "profile": profile,
                "sandbox": sandbox,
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
                payload["error"] = (err_text or f"codex exec 退出码 {code}")[:4000]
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
                "claimed_by",
                "pid",
                "model",
                "provider",
                "reasoning_effort",
                "profile",
                "sandbox",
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
