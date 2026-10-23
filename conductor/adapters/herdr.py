"""Herdr backends. Memory is used by tests. CLI talks to the herdr binary."""

from __future__ import annotations

import subprocess
import threading
import json
import shlex
import time
import os
from pathlib import Path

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

    def cancel(self, name: str) -> None:
        self.calls.append(("cancel", name))
        self.workers[name]["status"] = "idle"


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
                    encoding="utf-8",
                    errors="replace",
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

    def _json(self, args: list[str]) -> dict:
        try:
            data = json.loads(self._run(args))
            if "error" in data:
                raise ConductorError("runtime_failed", str(data["error"]))
            return data.get("result", data)
        except (ValueError, TypeError) as exc:
            raise ConductorError("runtime_protocol", "Herdr 未返回有效 JSON") from exc

    def ensure_worker(self, workspace, worker_name, kind, cwd, launch_cmd, use_shell_launch=False) -> str:
        agents = self._json(["agent", "list"]).get("agents", [])
        existing = next((a for a in agents if a.get("name") == worker_name), None)
        if existing:
            if existing.get("agent_status") not in {"idle", "done"}:
                raise ConductorError("worker_busy", "目标 Agent 尚未空闲")
            return existing["pane_id"]
        pane_id = self.pane_id
        if not pane_id:
            created = self._json(["workspace", "create", "--cwd", cwd, "--label", worker_name, "--no-focus"])
            pane_id = created["root_pane"]["pane_id"]
        else:
            pane = self._json(["pane", "get", pane_id]).get("pane", {})
            pane_cwd = pane.get("cwd")
            if not pane_cwd or os.path.normcase(str(Path(pane_cwd).resolve())) != os.path.normcase(str(Path(cwd).resolve())):
                raise ConductorError("workspace_mismatch", "固定 pane 与任务 cwd 不符；隔离运行请清空 herdr_pane")
        if use_shell_launch:
            self._run(["pane", "run", pane_id, launch_cmd])
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                candidates = self._json(["agent", "list"]).get("agents", [])
                agent = next((a for a in candidates if a.get("pane_id") == pane_id), None)
                if agent and agent.get("agent_status") in {"idle", "done"}:
                    self._run(["agent", "rename", pane_id, worker_name])
                    return pane_id
                if agent and agent.get("agent_status") == "blocked":
                    raise ConductorError("agent_blocked", "启动 Agent 需要用户决定")
                time.sleep(.2)
            raise ConductorError("agent_not_ready", "Agent 启动未就绪")
        args = shlex.split(launch_cmd, posix=(os.name != "nt"))
        self._json(["agent", "start", worker_name, "--kind", kind, "--pane", pane_id, *(["--", *args[1:]] if len(args) > 1 else [])])
        return pane_id

    def prompt(self, name: str, text: str) -> str:
        self._run(["agent", "prompt", name, text])
        return name

    def read(self, name: str) -> str:
        return self._run(["agent", "read", name, "--source", "recent-unwrapped"])

    def status(self, name: str) -> str:
        agents = self._json(["agent", "list"]).get("agents", [])
        target = next((a for a in agents if a.get("name") == name or a.get("pane_id") == name), None)
        return (target.get("agent_status", "unknown") if target else "unknown")

    def cancel(self, name: str) -> None:
        self._run(["agent", "send-keys", name, "ctrl+c"])

    def notify(self, title: str, message: str) -> None:
        try:
            self._run(["notification", "show", title, "--body", message])
        except ConductorError:
            return
