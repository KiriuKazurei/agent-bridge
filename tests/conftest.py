from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

from conductor.adapters.base import delivery_block
from conductor.adapters.herdr import MemoryHerdrBackend
from conductor.context import BrainContext
from conductor.gateway import build_gateway

EVIDENCE = [{"kind": "log", "path": "artifacts/pytest.txt", "note": "passed"}]


def ok_delivery(summary: str = "done") -> dict:
    return {
        "summary": summary,
        "files": ["src/app.py"],
        "diff_stat": "1 file changed",
        "commands": [{"command": "pytest", "exit_code": 0, "output_path": None}],
        "checklist": [{"item": "criteria", "ok": True}],
    }


def requirement(requirement_id: str = "req-1", title: str = "需求", parent_id: str | None = None) -> dict:
    data = {
        "requirement_id": requirement_id,
        "title": title,
        "description": title,
        "priority": "p1",
        "status": "active",
    }
    if parent_id:
        data["parent_id"] = parent_id
    return data


def task(task_id: str, title: str, requirement_ids: list[str], **extra) -> dict:
    data = {
        "task_id": task_id,
        "title": title,
        "description": title,
        "scope": "src",
        "out_of_scope": "docs",
        "acceptance_criteria": ["测试通过"],
        "requirement_ids": requirement_ids,
    }
    data.update(extra)
    return data


def chain_plan() -> dict:
    return {
        "requirements": [requirement()],
        "tasks": [
            task("t1", "先做基础", ["req-1"]),
            task("t2", "再做接口", ["req-1"]),
            task("t3", "最后接上", ["req-1"]),
        ],
        "edges": [
            {"from_task": "t1", "to_task": "t2", "edge_type": "blocks"},
            {"from_task": "t2", "to_task": "t3"},
        ],
    }


def make_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir(parents=True)
    (project / "README.md").write_text("project\n", encoding="utf-8")
    return project


def make_backend() -> MemoryHerdrBackend:
    backend = MemoryHerdrBackend()
    backend.producer = lambda _name, _text: delivery_block(ok_delivery())
    return backend


def make_gateway(project: Path, backend=None, *, intercom=None, acp_runner=None, command_runner=None, **context):
    defaults = dict(
        host="codex",
        owner="main",
        role="brain",
        session_binding="user_bound",
        session_id="s1",
        access="write",
    )
    defaults.update(context)
    ctx = BrainContext.create(project, **defaults)
    gateway = build_gateway(
        ctx,
        backend=backend if backend is not None else make_backend(),
        intercom=intercom,
        acp_runner=acp_runner,
        command_runner=command_runner,
    )
    gateway.connect()
    return gateway


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture
def backend():
    return make_backend()


@pytest.fixture
def gateway(project, backend):
    return make_gateway(project, backend)


def mcp_process(project: Path, **extra):
    args = [
        sys.executable,
        "-m",
        "conductor.mcp_server",
        "--project",
        str(project),
        "--host",
        "codex",
        "--owner",
        "main",
        "--role",
        "brain",
        "--session-binding",
        "user_bound",
        "--session-id",
        "codex-main-1",
        "--herdr-bin",
        "conductor-herdr-should-not-run",
    ]
    env = os_env()
    return subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=env,
    )


def os_env():
    import os

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONUNBUFFERED"] = "1"
    return env


class McpClient:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.n = 0

    def request(self, method: str, params=None):
        self.n += 1
        message = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            message["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        self.proc.stdin.flush()
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        if not line:
            err = b""
            if self.proc.stderr is not None:
                err = self.proc.stderr.read()
            raise AssertionError(err.decode("utf-8", errors="replace"))
        return json.loads(line.decode("utf-8"))

    def tool(self, name: str, arguments=None):
        response = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        result = response["result"]
        payload = json.loads(result["content"][0]["text"])
        return result, payload

    def close(self):
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)
