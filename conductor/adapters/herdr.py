"""Herdr backends. Memory is used by tests. CLI talks to the herdr binary."""

from __future__ import annotations

import subprocess
import threading

from conductor.errors import ConductorError


class MemoryHerdrBackend:
    def __init__(self):
        self.calls: list[tuple] = []
        self.workers: dict[str, dict] = {}
        self.notifications: list[tuple[str, str]] = []
        self.producer = None
        self.forced_status: str | None = None
        self.fail_prompt = False

    def ensure_worker(self, workspace, worker_name, kind, cwd, launch_cmd, use_shell_launch=False) -> str:
        self.calls.append(("ensure", workspace, worker_name, kind, cwd, launch_cmd, use_shell_launch))
        self.workers.setdefault(worker_name, {"status": "idle", "output": "", "prompts": [], "kind": kind})
        self.workers[worker_name]["kind"] = kind
        return f"pane-{worker_name}"

    def prompt(self, name: str, text: str) -> str:
        if name not in self.workers:
            raise ConductorError("runtime_failed", f"工人不存在: {name}")
        if self.fail_prompt:
            raise ConductorError("runtime_failed", "herdr prompt 失败")
        worker = self.workers[name]
        worker["prompts"].append(text)
        if self.producer is not None:
            worker["output"] = self.producer(name, text)
        worker["status"] = self.forced_status or ("idle" if worker["output"] else "working")
        return f"prompt-{len(worker['prompts'])}"

    def read(self, name: str) -> str:
        if name not in self.workers:
            raise ConductorError("runtime_failed", f"工人不存在: {name}")
        return self.workers[name]["output"]

    def status(self, name: str) -> str:
        if name not in self.workers:
            return "unknown"
        return self.workers[name]["status"]

    def notify(self, title: str, message: str) -> None:
        self.notifications.append((title, message))


class CliHerdrBackend:
    """Subprocess adapter. Commands match Herdr's agent/pane CLI and are serialized."""

    def __init__(self, command: list[str] | None = None, pane_id: str | None = None, cwd: str | None = None):
        self.command = command or ["herdr"]
        self.pane_id = pane_id
        self.cwd = cwd
        self._lock = threading.Lock()

    def _run(self, args: list[str], timeout: float = 120) -> str:
        with self._lock:
            try:
                completed = subprocess.run(
                    [*self.command, *args],
                    cwd=self.cwd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise ConductorError("runtime_failed", f"找不到 Herdr 命令: {self.command[0]}") from exc
            except subprocess.TimeoutExpired as exc:
                raise ConductorError("runtime_failed", "Herdr 命令超时") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise ConductorError("runtime_failed", detail or f"Herdr 退出码 {completed.returncode}")
        return completed.stdout

    def ensure_worker(self, workspace, worker_name, kind, cwd, launch_cmd, use_shell_launch=False) -> str:
        del workspace, cwd
        if not self.pane_id:
            raise ConductorError(
                "herdr_pane_required",
                "在 .conductor/config.toml 设置 herdr_pane，或导出 CONDUCTOR_HERDR_PANE",
            )
        if use_shell_launch:
            self._run(["pane", "run", self.pane_id, launch_cmd])
            return self.pane_id
        self._run(["agent", "start", worker_name, "--kind", kind, "--pane", self.pane_id])
        return self.pane_id

    def prompt(self, name: str, text: str) -> str:
        self._run(["agent", "prompt", name, text])
        return name

    def read(self, name: str) -> str:
        return self._run(["agent", "read", name, "--source", "recent-unwrapped"])

    def status(self, name: str) -> str:
        text = self._run(["agent", "list"])
        for line in text.splitlines():
            if name not in line:
                continue
            lowered = line.lower()
            for token in ("blocked", "working", "idle", "done"):
                if token in lowered:
                    return token
        return "unknown"

    def notify(self, title: str, message: str) -> None:
        try:
            self._run(["notify", title, message])
        except ConductorError:
            return
