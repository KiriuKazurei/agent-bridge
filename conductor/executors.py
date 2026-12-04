"""Unified dual-mode (CLI + MCP) executor manager for Codex, Cursor, Claude Code, and Antigravity."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from conductor.cli_supervisor import supervised_command
from conductor.codex_models import discover_codex_models
from conductor.errors import BridgeError
from conductor.lifecycle import exit_record_path, normalize_lifecycle, read_exit_record, reconcile_task
from conductor.store import ACTIVE_TASK_STATUSES, BridgeStore

SUPPORTED_HOSTS = ("antigravity", "cursor", "codex", "claude")

DEFAULT_CLI_BINS = {
    "codex": ("BRIDGE_CODEX_BIN", "codex"),
    "cursor": ("BRIDGE_CURSOR_BIN", "cursor-agent"),
    "claude": ("BRIDGE_CLAUDE_BIN", "claude"),
    "antigravity": ("BRIDGE_AGY_BIN", "agy"),
}


def _merged_search_dirs() -> list[str]:
    """Return deduplicated PATH directories, merging live Windows registry User/Machine PATH."""
    raw_entries: list[str] = []
    env_path = os.environ.get("PATH", "")
    if env_path:
        raw_entries.extend(env_path.split(os.pathsep))

    if os.name == "nt":
        try:
            import winreg  # type: ignore

            for root, subkey in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(root, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, "Path")
                        if isinstance(val, str) and val.strip():
                            expanded = os.path.expandvars(val)
                            raw_entries.extend(expanded.split(os.pathsep))
                except OSError:
                    continue
        except ImportError:
            pass

        home = Path.home()
        local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        roaming_app = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        for extra in (
            roaming_app / "npm",
            home / ".local" / "bin",
            local_app / "cursor-agent",
            local_app / "Programs" / "Antigravity" / "bin",
            local_app / "Programs" / "cursor" / "resources" / "app" / "bin",
        ):
            raw_entries.append(str(extra))

    seen: set[str] = set()
    dirs: list[str] = []
    for entry in raw_entries:
        cleaned = entry.strip().strip('"')
        if not cleaned:
            continue
        norm = os.path.normcase(os.path.normpath(cleaned))
        if norm in seen:
            continue
        seen.add(norm)
        dirs.append(cleaned)
    return dirs


def merged_path_env() -> str:
    return os.pathsep.join(_merged_search_dirs())


def resolve_cli_binary(host: str) -> str | None:
    host = host.strip().lower()
    if host not in DEFAULT_CLI_BINS:
        return None
    env_var, default_name = DEFAULT_CLI_BINS[host]
    configured = (os.environ.get(env_var) or default_name).strip()
    if not configured:
        return None
    candidate = Path(configured)
    if candidate.is_file():
        return str(candidate.resolve())

    search_dirs = _merged_search_dirs()
    search_path = os.pathsep.join(search_dirs)
    found = shutil.which(configured, path=search_path)
    if found:
        return found
    if os.name == "nt" and not Path(configured).suffix:
        for directory in search_dirs:
            for ext in (".exe", ".cmd", ".bat", ".ps1"):
                probe = Path(directory) / f"{configured}{ext}"
                if probe.is_file():
                    return str(probe)
    return None


def _wrap_command(binary: str, args: list[str]) -> list[str]:
    if os.name == "nt":
        lower = binary.lower()
        if lower.endswith(".ps1"):
            shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            return [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary, *args]
        if lower.endswith((".cmd", ".bat")):
            return ["cmd.exe", "/c", binary, *args]
    return [binary, *args]


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def build_cli_command(
    host: str,
    binary: str,
    cwd: str,
    *,
    model: str = "",
    provider: str = "",
    reasoning_effort: str = "",
    sandbox: str = "",
) -> list[str]:
    host = host.strip().lower()
    if host == "codex":
        args = ["exec", "--skip-git-repo-check", "-C", cwd, "--json"]
        if model:
            args.extend(["--model", model])
        if provider:
            args.extend(["-c", f"model_provider={_toml_string(provider)}"])
        if reasoning_effort:
            args.extend(["-c", f"model_reasoning_effort={_toml_string(reasoning_effort)}"])
        if sandbox:
            args.extend(["--sandbox", sandbox])
        args.append("-")
        return _wrap_command(binary, args)

    if host == "cursor":
        args = ["-p", "--output-format", "stream-json"]
        if model:
            args.extend(["--model", model])
        return _wrap_command(binary, args)

    if host == "claude":
        args = ["-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"]
        if model:
            args.extend(["--model", model])
        return _wrap_command(binary, args)

    if host == "antigravity":
        args = ["run", "--cwd", cwd]
        if model:
            args.extend(["--model", model])
        return _wrap_command(binary, args)

    raise BridgeError("unsupported_executor", f"不支持的执行端: {host}")


def extract_result_text(stdout_text: str, stderr_text: str = "") -> str:
    """Best-effort extraction of human-readable final text from JSONL or plain CLI output."""
    if not stdout_text.strip():
        return stderr_text.strip()[-4000:]

    extracted: list[str] = []
    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue

        # Claude / Cursor stream-json final result
        if event.get("type") == "result" and isinstance(event.get("result"), str):
            text = event["result"].strip()
            if text:
                extracted.append(text)
            continue

        # Codex --json item.completed -> agent_message
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") in {"agent_message", "message"}:
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                extracted.append(text.strip())
                continue
            content = item.get("content")
            if isinstance(content, list):
                parts = [
                    str(part.get("text", "")).strip()
                    for part in content
                    if isinstance(part, dict) and part.get("text")
                ]
                if parts:
                    extracted.append("\n".join(parts))
                continue

        # Claude / Cursor assistant message blocks
        message = event.get("message")
        if event.get("type") == "assistant" and isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, list):
                parts = [
                    str(part.get("text", "")).strip()
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text" and part.get("text")
                ]
                if parts:
                    extracted.append("\n".join(parts))

    if extracted:
        return extracted[-1][-8000:]
    return stdout_text.strip()[-8000:]


def extract_latest_progress(stdout_path: str | Path, stderr_path: str | Path = "") -> str:
    """Return a concise single-line preview of the latest CLI output."""
    for candidate in (stdout_path, stderr_path):
        if not candidate:
            continue
        path = Path(candidate)
        try:
            if not path.is_file() or path.stat().st_size == 0:
                continue
            size = path.stat().st_size
            with path.open("rb") as stream:
                stream.seek(max(0, size - 8192))
                raw = stream.read(8192).decode("utf-8", errors="replace")
            for line in reversed(raw.splitlines()):
                line = line.strip()
                if not line:
                    continue
                if line.startswith("{"):
                    try:
                        event = json.loads(line)
                        if isinstance(event, dict):
                            if isinstance(event.get("result"), str) and event["result"].strip():
                                return event["result"].strip().splitlines()[-1][:200]
                            item = event.get("item")
                            if isinstance(item, dict):
                                text = item.get("text") or item.get("command") or item.get("type") or ""
                                if isinstance(text, str) and text.strip():
                                    return text.strip().splitlines()[-1][:200]
                            etype = event.get("type") or event.get("subtype") or ""
                            if isinstance(etype, str) and etype:
                                return f"[{etype}]"
                    except ValueError:
                        pass
                return line[:200]
        except OSError:
            continue
    return ""


def _read_tail(path: Path, max_lines: int = 300, max_bytes: int = 256 * 1024) -> tuple[str, int, float]:
    try:
        stat = path.stat()
    except OSError:
        return "", 0, 0.0
    size = stat.st_size
    if size == 0:
        return "", 0, stat.st_mtime
    try:
        with path.open("rb") as stream:
            start = max(0, size - max_bytes)
            stream.seek(start)
            raw = stream.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        if start > 0 and len(lines) > 1:
            lines = lines[1:]
        if max_lines > 0 and len(lines) > max_lines:
            lines = lines[-max_lines:]
        return "\n".join(lines), size, stat.st_mtime
    except OSError:
        return "", size, stat.st_mtime


def _terminate_pid_win32(pid: int) -> None:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, wintypes.UINT]
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = wintypes.BOOL

    handle = kernel.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not handle:
        return
    try:
        kernel.TerminateProcess(ctypes.c_void_p(handle), 1)
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def _force_kill_pid(pid: int | None) -> None:
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        killed = False
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            killed = res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            killed = False
        if not killed:
            try:
                _terminate_pid_win32(int(pid))
            except OSError:
                pass
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


class ExecutorManager:
    """Launches, tracks, cancels, and reruns tasks across CLI and MCP workers."""

    def __init__(
        self,
        store: BridgeStore,
        *,
        cli_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        owner_instance: str = "",
        default_lifecycle: str = "detached",
        owner_pid: int | None = None,
        start_watcher: bool = True,
    ):
        self.store = store
        self._cli_runner = cli_runner
        self.owner_instance = (owner_instance or "").strip()
        self.default_lifecycle = normalize_lifecycle(default_lifecycle, default="detached")
        self.owner_pid = int(owner_pid) if owner_pid is not None else os.getpid()
        self._start_watcher = bool(start_watcher)
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}

    def availability(self) -> dict[str, Any]:
        workers = self.store.list_agents(role="worker", max_age=45.0)
        result: dict[str, Any] = {}
        for host in SUPPORTED_HOSTS:
            binary = resolve_cli_binary(host)
            host_workers = [w for w in workers if w["host"] == host]
            cli_ok = bool(binary) or self._cli_runner is not None
            mcp_ok = len(host_workers) > 0
            result[host] = {
                "host": host,
                "cli_available": cli_ok,
                "cli_binary": binary or DEFAULT_CLI_BINS[host][1],
                "mcp_online": mcp_ok,
                "mcp_workers": len(host_workers),
                "recommended_mode": "cli" if cli_ok else "mcp",
                "available": cli_ok or mcp_ok,
            }
        return result

    def list_models(
        self,
        *,
        host: str = "",
        provider: str = "",
        include_hidden: bool = False,
        fetch_remote: bool = False,
    ) -> dict[str, Any]:
        codex_catalog = discover_codex_models(
            include_hidden=include_hidden,
            fetch_remote=fetch_remote,
            provider_filter=provider,
        )
        defaults = self.store.get_executor_defaults()
        recent_tasks = self.store.list_tasks(limit=100)

        def _recent_models(target_host: str) -> list[str]:
            seen: list[str] = []
            for t in recent_tasks:
                if t["executor_host"] == target_host and t["executor_model"] and t["executor_model"] not in seen:
                    seen.append(t["executor_model"])
            return seen

        by_host: dict[str, dict[str, Any]] = {
            "codex": {
                "models": codex_catalog.get("models", []),
                "providers": codex_catalog.get("providers", []),
                "active_model": codex_catalog.get("active_model", ""),
                "active_provider": codex_catalog.get("active_provider", ""),
                "active_reasoning_effort": codex_catalog.get("active_reasoning_effort", ""),
                "default": defaults["codex"],
            },
            "claude": {
                "models": [
                    {"slug": m, "display_name": m, "supported_reasoning_levels": []}
                    for m in dict.fromkeys([
                        "claude-opus-4-1",
                        "claude-sonnet-4-5",
                        "claude-haiku-4-5",
                        "opus",
                        "sonnet",
                        "haiku",
                        *_recent_models("claude"),
                    ])
                ],
                "providers": [],
                "active_model": defaults["claude"]["model"],
                "default": defaults["claude"],
            },
            "cursor": {
                "models": [
                    {"slug": m, "display_name": m, "supported_reasoning_levels": []}
                    for m in dict.fromkeys([
                        *_recent_models("cursor"),
                        "auto",
                        "grok-4",
                        "claude-4-sonnet",
                        "gpt-5",
                    ])
                ],
                "providers": [],
                "active_model": defaults["cursor"]["model"],
                "default": defaults["cursor"],
            },
            "antigravity": {
                "models": [
                    {"slug": m, "display_name": m, "supported_reasoning_levels": []}
                    for m in dict.fromkeys([
                        *_recent_models("antigravity"),
                        "Gemini 3.1 Pro",
                        "Gemini 3 Flash",
                    ])
                ],
                "providers": [],
                "active_model": defaults["antigravity"]["model"],
                "default": defaults["antigravity"],
            },
        }
        payload: dict[str, Any] = {
            "executors": self.availability(),
            "defaults": defaults,
            "codex": codex_catalog,
            "by_host": by_host,
        }
        if host and host.strip().lower() in by_host:
            payload["selected_host"] = host.strip().lower()
            payload["selected"] = by_host[host.strip().lower()]
        return payload

    def dispatch(
        self,
        *,
        prompt: str,
        executor_host: str,
        title: str = "",
        mode: str = "auto",
        model: str = "",
        provider: str = "",
        reasoning_effort: str = "",
        sandbox: str = "",
        cwd: str = "",
        caller_host: str = "unknown",
        caller_model: str = "",
        caller_session_id: str = "",
        lifecycle: str = "",
    ) -> dict[str, Any]:
        clean_prompt = (prompt or "").strip()
        if not clean_prompt:
            raise BridgeError("invalid_args", "任务 prompt 不能为空")

        effective_lifecycle = normalize_lifecycle(lifecycle, default=self.default_lifecycle)

        host = (executor_host or "").strip().lower()
        if host not in SUPPORTED_HOSTS:
            raise BridgeError(
                "unsupported_executor",
                f"不支持的执行端 '{executor_host}'，可选: {', '.join(SUPPORTED_HOSTS)}",
            )

        # Inherit user-pinned default routing settings when caller omits them
        saved_default = self.store.get_executor_default(host)
        effective_model = (model or "").strip() or saved_default.get("model", "")
        effective_provider = (provider or "").strip() or saved_default.get("provider", "")
        effective_effort = (reasoning_effort or "").strip() or saved_default.get("reasoning_effort", "")
        if host == "codex" and not effective_model:
            try:
                discovered = discover_codex_models()
                effective_model = discovered.get("active_model", "")
                if not effective_effort:
                    effective_effort = discovered.get("active_reasoning_effort", "")
            except Exception:
                pass

        requested_mode = (mode or "auto").strip().lower()
        if requested_mode == "auto" and saved_default.get("mode") in {"cli", "mcp"}:
            requested_mode = saved_default["mode"]
        if requested_mode not in {"auto", "cli", "mcp"}:
            raise BridgeError("invalid_args", f"mode 必须是 auto / cli / mcp，收到: {mode}")

        binary = resolve_cli_binary(host)
        if requested_mode == "auto":
            resolved_mode = "cli" if (binary or self._cli_runner is not None) else "mcp"
        else:
            resolved_mode = requested_mode

        if resolved_mode == "cli" and not binary and self._cli_runner is None:
            raise BridgeError(
                "cli_not_found",
                f"未找到 {host} 的 CLI 可执行文件 ({DEFAULT_CLI_BINS[host][1]})；可改用 mode='mcp' 由 MCP 执行端接单",
            )

        # Record controller presence if caller_host is known
        if caller_host and caller_host.strip().lower() in SUPPORTED_HOSTS:
            c_host = caller_host.strip().lower()
            c_sid = caller_session_id.strip() or "default"
            self.store.upsert_agent(
                f"controller:{c_host}:{c_sid}",
                role="controller",
                host=c_host,
                model=caller_model.strip(),
                session_id=c_sid,
                status="active",
            )

        task = self.store.create_task(
            prompt=clean_prompt,
            title=title,
            cwd=cwd or str(self.store.project_path),
            caller_host=caller_host,
            caller_model=caller_model,
            caller_session_id=caller_session_id,
            executor_host=host,
            executor_mode=resolved_mode,
            executor_model=effective_model,
            executor_provider=effective_provider,
            reasoning_effort=effective_effort,
            lifecycle=effective_lifecycle,
            owner_pid=self.owner_pid,
            owner_instance=self.owner_instance,
        )

        # Save prompt artifact for inspection in GUI
        prompt_file = self.store.logs_dir / f"{task['task_id']}.prompt.md"
        try:
            prompt_file.write_text(clean_prompt, encoding="utf-8")
        except OSError:
            pass

        if resolved_mode == "mcp":
            return self.store.update_task(
                task["task_id"],
                status="queued",
                progress_text=f"已入队，等待 {host} MCP 执行端拉取",
            ) or task

        return self._launch_cli(task, binary=binary or "", sandbox=sandbox)

    def _launch_cli(self, task: dict[str, Any], *, binary: str, sandbox: str = "") -> dict[str, Any]:
        task_id = task["task_id"]
        stdout_path = Path(task["stdout_path"])
        stderr_path = Path(task["stderr_path"])
        cancel_marker = Path(task["cancel_marker"])
        cancel_marker.unlink(missing_ok=True)
        exit_path = exit_record_path(task)
        if exit_path is not None:
            exit_path.unlink(missing_ok=True)
        now = time.time()

        if self._cli_runner is not None:
            updated = self.store.update_task(
                task_id,
                status="running",
                started_at=now,
                progress_text=f"正在运行 {task['executor_host']} CLI...",
            ) or task

            def _run_mock():
                try:
                    res = self._cli_runner(updated)
                    code = int(res.get("exit_code", 0)) if isinstance(res, dict) else 0
                    out = str(res.get("stdout", "")) if isinstance(res, dict) else str(res or "")
                    err = str(res.get("stderr", "")) if isinstance(res, dict) else ""
                    stdout_path.write_text(out, encoding="utf-8")
                    stderr_path.write_text(err, encoding="utf-8")
                    current = self.store.get_task(task_id)
                    if not current or current["status"] == "cancelled" or cancel_marker.exists():
                        return
                    status = "completed" if code == 0 else "failed"
                    self.store.update_task(
                        task_id,
                        status=status,
                        exit_code=code,
                        result_text=extract_result_text(out, err),
                        error_text="" if code == 0 else (err or out or f"退出码 {code}").strip()[-4000:],
                        progress_text="执行完成" if code == 0 else f"执行失败 (exit={code})",
                        finished_at=time.time(),
                    )
                except Exception as exc:
                    self.store.update_task(
                        task_id,
                        status="failed",
                        error_text=str(exc),
                        progress_text="执行异常",
                        finished_at=time.time(),
                    )

            thread = threading.Thread(target=_run_mock, name=f"cli-{task_id}", daemon=True)
            with self._lock:
                self._threads[task_id] = thread
            thread.start()
            return updated

        cmd = build_cli_command(
            task["executor_host"],
            binary,
            task["cwd"],
            model=task["executor_model"],
            provider=task["executor_provider"],
            reasoning_effort=task["reasoning_effort"],
            sandbox=sandbox,
        )
        task_lifecycle = (task.get("lifecycle") or "detached").strip().lower()
        attached_owner = int(task.get("owner_pid") or self.owner_pid) if task_lifecycle == "attached" else 0
        wrapped = supervised_command(cancel_marker, cmd, owner_pid=attached_owner)

        stdout_file = stdout_path.open("wb")
        stderr_file = stderr_path.open("wb")
        creationflags = 0
        breakaway_note = ""
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        def _spawn(flags: int) -> subprocess.Popen[bytes]:
            return subprocess.Popen(
                wrapped,
                cwd=task["cwd"],
                stdin=subprocess.PIPE,
                stdout=stdout_file,
                stderr=stderr_file,
                creationflags=flags,
                env={**os.environ, "PYTHONUTF8": "1"},
            )

        try:
            if os.name == "nt" and task_lifecycle == "detached":
                breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
                try:
                    proc = _spawn(creationflags | breakaway)
                except OSError:
                    breakaway_note = "（未能脱离宿主 Job）"
                    proc = _spawn(creationflags)
            else:
                proc = _spawn(creationflags)
            if proc.stdin is not None:
                try:
                    proc.stdin.write(task["prompt"].encode("utf-8"))
                    proc.stdin.close()
                except OSError:
                    pass
        except OSError as exc:
            stdout_file.close()
            stderr_file.close()
            self.store.update_task(
                task_id,
                status="failed",
                error_text=f"启动 {task['executor_host']} CLI 失败: {exc}",
                progress_text="启动失败",
                finished_at=time.time(),
            )
            raise BridgeError("cli_launch_failed", f"启动 {task['executor_host']} CLI 失败: {exc}") from exc

        updated = self.store.update_task(
            task_id,
            status="running",
            pid=proc.pid,
            started_at=now,
            progress_text=f"已启动 {task['executor_host']} CLI (PID {proc.pid}){breakaway_note}",
        ) or task

        if not self._start_watcher:
            stdout_file.close()
            stderr_file.close()
            return updated

        def _watch():
            try:
                code = proc.wait()
            finally:
                stdout_file.close()
                stderr_file.close()
            if read_exit_record(updated) is not None:
                reconcile_task(self.store, updated, result_extractor=extract_result_text)
                return
            current = self.store.get_task(task_id)
            if not current or current["status"] == "cancelled" or cancel_marker.exists():
                if current and current["status"] != "cancelled":
                    self.store.update_task(
                        task_id,
                        status="cancelled",
                        exit_code=code,
                        progress_text="已中止",
                        finished_at=time.time(),
                    )
                return
            out_text = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.is_file() else ""
            err_text = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
            status = "completed" if code == 0 else "failed"
            self.store.update_task(
                task_id,
                status=status,
                exit_code=code,
                result_text=extract_result_text(out_text, err_text),
                error_text="" if code == 0 else (err_text or out_text or f"CLI 退出码 {code}").strip()[-4000:],
                progress_text="执行完成" if code == 0 else f"执行失败 (exit={code})",
                finished_at=time.time(),
            )

        thread = threading.Thread(target=_watch, name=f"watch-{task_id}", daemon=True)
        with self._lock:
            self._threads[task_id] = thread
        thread.start()
        return updated

    def cancel(self, task_id: str, *, reason: str = "") -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise BridgeError("not_found", f"未找到任务: {task_id}")
        if task["status"] not in ACTIVE_TASK_STATUSES:
            return task

        marker = Path(task["cancel_marker"]) if task.get("cancel_marker") else None
        if marker:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(time.time()), encoding="utf-8")
            except OSError:
                pass

        if task["executor_mode"] == "cli" and task.get("pid"):
            _force_kill_pid(int(task["pid"]))

        return self.store.update_task(
            task_id,
            status="cancelled",
            progress_text=(reason or "").strip() or "用户已中止执行",
            finished_at=time.time(),
        ) or task

    def shutdown_owned(self, *, reason: str = "所属 MCP 实例已退出，任务已中止") -> list[dict[str, Any]]:
        """Cancel all active attached CLI tasks owned by this manager instance (MCP queued tasks untouched)."""
        if not self.owner_instance:
            return []
        cancelled: list[dict[str, Any]] = []
        for task in self.store.list_owned_active(
            self.owner_instance,
            lifecycle="attached",
            executor_mode="cli",
        ):
            try:
                cancelled.append(self.cancel(task["task_id"], reason=reason))
            except BridgeError:
                pass
        return cancelled

    def rerun(
        self,
        task_id: str,
        *,
        executor_host: str | None = None,
        mode: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        reasoning_effort: str | None = None,
        lifecycle: str | None = None,
    ) -> dict[str, Any]:
        old = self.store.get_task(task_id)
        if not old:
            raise BridgeError("not_found", f"未找到任务: {task_id}")
        return self.dispatch(
            prompt=old["prompt"],
            title=old["title"],
            cwd=old["cwd"],
            executor_host=executor_host or old["executor_host"],
            mode=mode or old["executor_mode"],
            model=old["executor_model"] if model is None else model,
            provider=old["executor_provider"] if provider is None else provider,
            reasoning_effort=old["reasoning_effort"] if reasoning_effort is None else reasoning_effort,
            caller_host=old["caller_host"],
            caller_model=old["caller_model"],
            caller_session_id=old["caller_session_id"],
            lifecycle=old.get("lifecycle", "") if lifecycle is None else lifecycle,
        )

    def read_logs(self, task_id: str, *, tail_lines: int = 300) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise BridgeError("not_found", f"未找到任务: {task_id}")
        stdout_text, stdout_bytes, stdout_mtime = _read_tail(Path(task["stdout_path"]), max_lines=tail_lines)
        stderr_text, stderr_bytes, stderr_mtime = _read_tail(Path(task["stderr_path"]), max_lines=tail_lines)
        return {
            "task": task,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_bytes": stdout_bytes,
            "stderr_bytes": stderr_bytes,
            "last_output_at": max(stdout_mtime, stderr_mtime) or None,
        }
