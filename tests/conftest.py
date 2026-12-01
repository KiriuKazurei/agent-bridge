from __future__ import annotations

import json
import subprocess
import sys
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

from conductor.adapters.base import delivery_block
from conductor.adapters.herdr import MemoryHerdrBackend
from conductor.context import BrainContext
from conductor.gateway import build_gateway

EVIDENCE = [{"kind": "log", "path": "artifacts/pytest.txt", "note": "passed"}]


@pytest.fixture(autouse=True)
def isolate_desktop_launch(monkeypatch):
    monkeypatch.setenv("CONDUCTOR_DESKTOP_AUTOSTART", "0")


def ok_delivery(summary: str = "done") -> dict:
    return {
        "task_id": "t1", "attempt_id": "t1-a1",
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


def pending_native_approval(gateway):
    """A native approval request bound to a real persisted attempt; no external Agent."""
    import time
    gateway.plan_apply("approval-plan", "v1", **chain_plan())
    gateway.dispatch("approval-run", "t1")
    attempt = gateway.ledger.latest_attempt("t1")
    runtime = json.loads(attempt["runtime_json"])
    runtime["native_session_id"] = "session-native-test"
    gateway.ledger.update_attempt(attempt["attempt_id"], executor_ref="dsh:desktop", runtime_json=json.dumps(runtime))
    root = gateway.registry.executor_for("dsh:desktop").root
    root.mkdir(exist_ok=True)
    (root / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": []}), encoding="utf-8")
    (root / (attempt["attempt_id"] + ".state.json")).write_text(json.dumps({"attempt_id": attempt["attempt_id"],
        "status": "blocked", "native_session_id": "session-native-test", "pending_approval_ids": ["native-request-test"]}), encoding="utf-8")
    return {"version": 1, "approval_id": "approval-test", "task_id": "t1", "attempt_id": attempt["attempt_id"],
            "native_session_id": "session-native-test", "native_approval_id": "native-request-test",
            "tool_name": "shell", "call_id": "call-test", "reason": "测试单次只读命令提权",
            "action": {"command": "Get-Date", "cwd": runtime["cwd"], "sandbox_permissions": "require_escalated"},
            "expires_at": time.time() + 300}


def make_workbench_fixture(folder):
    """Deterministic GUI fixture: multiple phases and an approval, never a real dispatch."""
    import time
    project = make_project(Path(folder))
    gateway = make_gateway(project)
    titles = {"demo-prepare": "演示 · 准备共享接口", "demo-a": "演示 · 并行 A 编写接口", "demo-b": "演示 · 并行 B 等待单次审批",
              "demo-aggregate": "演示 · 等待 A/B 验收后汇总", "demo-review": "演示 · 超长任务标题 中文 English/" + "LongTaskIdentifier" * 8,
              "demo-ready": "演示 · 就绪任务", "demo-cancelled": "演示 · 已取消的历史任务"}
    statuses = {"demo-prepare": "accepted", "demo-a": "running", "demo-b": "blocked", "demo-aggregate": "pending",
                "demo-review": "completed", "demo-ready": "ready", "demo-cancelled": "cancelled"}
    gateway.plan_apply("workbench-fixture", "v1", requirements=[requirement("demo", "界面夹具，不执行工具或模型")],
        tasks=[task(k, v, ["demo"], executor="dsh:desktop") for k, v in titles.items()],
        edges=[{"from_task": a, "to_task": b, "edge_type": "blocks"} for a, b in [
            ("demo-prepare", "demo-a"), ("demo-prepare", "demo-b"), ("demo-a", "demo-aggregate"), ("demo-b", "demo-aggregate")]])
    root = gateway.registry.executor_for("dsh:desktop").root
    root.mkdir(exist_ok=True)
    (root / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": []}), encoding="utf-8")
    with gateway.ledger._lock, gateway.ledger._conn:
        for key, status in statuses.items():
            gateway.ledger._conn.execute("UPDATE tasks SET status=? WHERE task_id=?", (status, key))
    for key, status in statuses.items():
        if status in {"pending", "ready"}:
            continue
        attempt = key + "-a1"
        gateway.ledger.insert_attempt({"attempt_id": attempt, "task_id": key, "seq": 1, "executor_ref": "dsh:desktop", "status": status})
        native = None if key == "demo-review" else "session-fixture-" + key
        runtime = {"cwd": str(project.resolve()), "agent_name": attempt, "dispatch_state": "delivered"}
        if native:
            runtime["native_session_id"] = native
        gateway.ledger.update_attempt(attempt, runtime_json=json.dumps(runtime))
        if native:
            (root / (attempt + ".running.json")).write_text(json.dumps({"attempt_id": attempt, "parent_session_id": "session-fixture-parent"}), encoding="utf-8")
        (root / (attempt + ".state.json")).write_text(json.dumps({"attempt_id": attempt,
            "native_session_id": native, "status": "working" if status == "running" else status,
            "pending_approval_ids": ["native-fixture-approval"] if key == "demo-b" else []}), encoding="utf-8")
    gateway.approvals.submit({"version": 1, "approval_id": "fixture-approval", "task_id": "demo-b", "attempt_id": "demo-b-a1",
        "native_session_id": "session-fixture-demo-b", "native_approval_id": "native-fixture-approval", "tool_name": "shell", "call_id": "fixture-call",
        "reason": "界面验证夹具，不执行任何工具或提权。", "action": {"command": "Get-Date", "cwd": str(project.resolve())}, "expires_at": time.time() + 600})
    return gateway


def make_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir(parents=True)
    (project / "README.md").write_text("project\n", encoding="utf-8")
    return project


def write_delivery(prompt: str, delivery: dict) -> str:
    data = dict(delivery)
    data["task_id"] = re.search(r"^task_id: (.+)$", prompt, re.M)[1]
    data["attempt_id"] = re.search(r"^attempt_id: (.+)$", prompt, re.M)[1]
    path = Path(re.search(r"^delivery_path: (.+)$", prompt, re.M)[1])
    path.write_text(json.dumps(data), encoding="utf-8")
    return delivery_block(data)


def deliver_ok(_name, prompt):
    return write_delivery(prompt, ok_delivery())


def make_backend() -> MemoryHerdrBackend:
    backend = MemoryHerdrBackend()
    backend.producer = deliver_ok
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
    config = project / ".conductor" / "config.toml"
    if not config.exists():
        config.parent.mkdir(exist_ok=True)
        config.write_text('default_executor = "dsh:profile=headless"\nsingle_active_worker = true\n', encoding="utf-8")
    evidence = project / "artifacts" / "pytest.txt"
    evidence.parent.mkdir(exist_ok=True)
    evidence.write_text("independent test output: passed", encoding="utf-8")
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


def session_transcript(tmp_path, rows, name="session.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def native_session_homes(tmp_path, monkeypatch, project):
    """Shared native metadata homes, never copied from the user's real chats."""
    import sqlite3
    codex, dsh = tmp_path / 'codex', tmp_path / 'dsh'
    codex.mkdir(); dsh.mkdir()
    monkeypatch.setenv('CODEX_HOME', str(codex)); monkeypatch.setenv('DSH_HOME', str(dsh))
    rows = codex_session_rows(); rows[0]['payload']['cwd'] = str(project)
    path = session_transcript(codex, rows)
    with sqlite3.connect(codex / 'state_5.sqlite') as db:
        db.execute('CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT, title TEXT, updated_at INTEGER, archived INTEGER)')
        db.execute('INSERT INTO threads VALUES (?,?,?,?,?,?)', (rows[0]['payload']['id'], str(path), str(project), '原生 Codex', 100, 0))
    folder = dsh / 'sessions' / 'project' / 'session-native'; folder.mkdir(parents=True)
    header = {'type': 'session', 'version': 4, 'id': 'session-native', 'cwd': str(project), 'createdAt': 1000, 'isSeeded': False}
    session_transcript(folder, [header, {'type': 'session/title', 'seq': 0, 'time': 1000, 'data': {'title': '原生 DSH'}}], 'session.v4.jsonl')
    session_transcript(folder, [{**header, 'version': 3, 'id': 'obsolete'}], 'session.v3.jsonl')
    return codex, dsh, path


def codex_session_rows():
    return [
        {"type": "session_meta", "payload": {"id": "codex-demo", "cwd": "E:/project", "cli_version": "0.149.1"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "重复的界面投影"}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "继续修复任务"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "已有计划"}]}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "call_id": "call-1", "arguments": "echo 42"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "call-1", "output": "42"}},
        {"type": "response_item", "payload": {"type": "reasoning", "encrypted_content": "PRIVATE_ENCRYPTED_REASONING"}},
    ]
