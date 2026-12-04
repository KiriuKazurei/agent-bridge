"""Comprehensive test suite for Agent Bridge v2.0."""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conductor.executors import (
    ExecutorManager,
    build_cli_command,
    extract_result_text,
)
from conductor.mcp_deploy import (
    install_mcp_host,
    mcp_status,
    probe_mcp_server,
    uninstall_mcp_host,
)
from conductor.mcp_server import BridgeMcpServer, tool_specs
from conductor.panel import BridgeBackend, make_http_server
from conductor.probe import ActiveProbe, process_state
from conductor.store import BridgeStore
from conductor.version_manager import VersionManager


def test_store_and_model_routing_matrix(tmp_path: Path):
    store = BridgeStore(tmp_path)
    t1 = store.create_task(
        prompt="Implement feature A",
        title="Feature A",
        executor_host="codex",
        executor_mode="cli",
        executor_model="gpt-5.4",
        executor_provider="magpie",
        reasoning_effort="high",
        caller_host="antigravity",
        caller_model="Gemini 3.1 Pro",
        caller_session_id="ag-sess-1",
    )
    t2 = store.create_task(
        prompt="Generate icon",
        title="Icon",
        executor_host="cursor",
        executor_mode="mcp",
        executor_model="grok-4",
        caller_host="claude",
        caller_model="claude-sonnet-4-5",
    )
    store.update_task(t1["task_id"], status="running", started_at=time.time())
    store.update_task(t2["task_id"], status="completed", result_text="done", finished_at=time.time())

    routes = store.build_routes()
    assert routes["totals"]["total"] == 2
    assert routes["totals"]["active"] == 1
    assert routes["totals"]["completed"] == 1
    assert routes["totals"]["unique_pairs"] == 2
    assert routes["active"][0]["caller_model"] == "Gemini 3.1 Pro"
    assert routes["active"][0]["executor_model"] == "gpt-5.4"
    assert store.delete_task(t2["task_id"]) is True
    assert len(store.list_tasks()) == 1


def test_cli_command_builders_and_result_extraction():
    codex_cmd = build_cli_command("codex", "codex.exe", "E:/proj", model="gpt-5.4", provider="magpie", reasoning_effort="high")
    assert "exec" in codex_cmd
    assert "--model" in codex_cmd and "gpt-5.4" in codex_cmd
    assert any("model_provider" in a for a in codex_cmd)
    assert any("model_reasoning_effort" in a for a in codex_cmd)

    claude_cmd = build_cli_command("claude", "claude.exe", "E:/proj", model="claude-opus-4-1")
    assert "-p" in claude_cmd and "--dangerously-skip-permissions" in claude_cmd and "claude-opus-4-1" in claude_cmd

    cursor_cmd = build_cli_command("cursor", "cursor-agent.ps1", "E:/proj", model="grok-4")
    if sys.platform == "win32":
        assert cursor_cmd[0].lower().endswith(("pwsh.exe", "powershell.exe", "pwsh", "powershell"))
        assert "-File" in cursor_cmd

    codex_jsonl = '\n'.join([
        json.dumps({"type": "thread.started"}),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Codex finished cleanly"}}),
    ])
    assert extract_result_text(codex_jsonl) == "Codex finished cleanly"

    claude_jsonl = json.dumps({"type": "result", "result": "Claude final answer"})
    assert extract_result_text(claude_jsonl) == "Claude final answer"


def test_structured_progress_reads_existing_log_snapshots():
    from conductor.progress import output_events

    def snapshot(*records):
        return output_events("\n".join(
            record if isinstance(record, str) else json.dumps(record) for record in records
        ))

    command = {"type": "command_execution", "id": "cmd1", "command": "pytest"}
    start = {"type": "item.started", "item": command}
    end = {"type": "item.completed", "item": {**command, "aggregated_output": "failure\nline 2", "exit_code": 1}}
    assert snapshot(start)[0]["status"] == "进行中"
    for events in (snapshot(start, end), snapshot(end)):
        assert len(events) == 1
        assert events[0]["summary"] == "pytest"
        assert events[0]["status"] == "失败"
        assert "failure\nline 2" in events[0]["detail"]
        assert "退出码：1" in events[0]["detail"]

    events = snapshot(
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "查看文件"},
            {"type": "tool_use", "id": "read1", "name": "Read", "input": {"path": "a.py"}},
        ]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "read1", "content": "contents"},
        ]}},
        {"type": "result", "is_error": False, "result": "结束"},
    )
    assert [event["kind"] for event in events] == ["消息", "工具", "结果"]
    assert events[1]["summary"] == "Read"
    assert all(part in events[1]["detail"] for part in ("a.py", "contents"))

    cursor = snapshot({"type": "tool_call", "subtype": "completed", "call_id": "1",
                       "tool_call": {"shellToolCall": {"args": {"command": "pwd"}, "result": {"success": {"stdout": "here"}}}}})
    assert cursor[0]["summary"] == "pwd" and "here" in cursor[0]["detail"]
    other = snapshot("日志第一行", "  第二行", {"type": "future.event", "value": 42}, '{"type":')
    assert other[0]["detail"] == "日志第一行\n  第二行"
    assert "42" in other[1]["detail"] and other[2]["detail"] == '{"type":'
    assert snapshot() == []


def test_executor_cli_run_and_rerun(tmp_path: Path):
    store = BridgeStore(tmp_path)

    def fake_runner(task):
        return {
            "exit_code": 0,
            "stdout": json.dumps({"type": "result", "result": f"ok:{task['prompt']}"}) + "\n",
            "stderr": "",
        }

    mgr = ExecutorManager(store, cli_runner=fake_runner)
    task = mgr.dispatch(
        prompt="hello bridge",
        executor_host="codex",
        mode="cli",
        model="gpt-5.4",
        caller_host="antigravity",
        caller_model="Gemini 3.1 Pro",
    )
    for _ in range(40):
        cur = store.get_task(task["task_id"])
        if cur and cur["status"] == "completed":
            break
        time.sleep(0.05)
    cur = store.get_task(task["task_id"])
    assert cur is not None
    assert cur["status"] == "completed"
    assert cur["result_text"] == "ok:hello bridge"

    # Rerun with model override — zero defensive authorization required
    t2 = mgr.rerun(task["task_id"], model="o3-mini")
    assert t2["task_id"] != task["task_id"]
    assert t2["executor_model"] == "o3-mini"
    assert t2["caller_model"] == "Gemini 3.1 Pro"


def test_real_subprocess_cancel_and_probe(tmp_path: Path, monkeypatch):
    """Launch a real sleeping python subprocess via cli_supervisor and verify immediate cancel + probe."""
    store = BridgeStore(tmp_path)
    # Create a tiny wrapper script pretending to be a CLI that prints a line and sleeps
    sleeper = tmp_path / "fake_cli.py"
    sleeper.write_text(
        "import sys, time\nprint('started working', flush=True)\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    bat = tmp_path / "fake_cli.cmd"
    bat.write_text(f'@"{sys.executable}" "{sleeper}"\r\n', encoding="utf-8")
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(bat))

    mgr = ExecutorManager(store)
    task = mgr.dispatch(
        prompt="sleep task",
        executor_host="claude",
        mode="cli",
        model="claude-sonnet-4-5",
        caller_host="antigravity",
        caller_model="Gemini 3.1 Pro",
    )
    assert task["status"] == "running"
    assert task["pid"] is not None

    time.sleep(0.4)
    probe = ActiveProbe(store)
    snap = probe.sample()
    exec_info = snap["executors"][task["task_id"]]
    assert exec_info["health"] == "active"
    assert exec_info["process_state"] == "present"

    cancelled = mgr.cancel(task["task_id"])
    assert cancelled["status"] == "cancelled"

    # Verify the OS process actually terminated quickly
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if process_state(task["pid"]) == "exited":
            break
        time.sleep(0.1)
    assert process_state(task["pid"]) == "exited"


def test_probe_loop_detection(tmp_path: Path):
    store = BridgeStore(tmp_path)
    task = store.create_task(prompt="loop", executor_host="codex", executor_mode="cli")
    Path(task["stdout_path"]).write_text("repeating line\n" * 20, encoding="utf-8")
    store.update_task(task["task_id"], status="running", pid=sys.modules["os"].getpid(), started_at=time.time())

    probe = ActiveProbe(store)
    snap = probe.sample()
    assert snap["executors"][task["task_id"]]["health"] == "looping"


def test_mcp_deploy_all_four_hosts_and_live_handshake(tmp_path: Path):
    overrides = {
        "antigravity": tmp_path / "ag" / "mcp_config.json",
        "cursor": tmp_path / "cursor" / "mcp.json",
        "codex": tmp_path / "codex" / "config.toml",
        "claude": tmp_path / "claude" / ".claude.json",
    }
    # Pre-seed other MCP entries to ensure we never clobber user configs
    overrides["cursor"].parent.mkdir(parents=True, exist_ok=True)
    overrides["cursor"].write_text(json.dumps({"mcpServers": {"other": {"command": "echo"}}}), encoding="utf-8")
    overrides["codex"].parent.mkdir(parents=True, exist_ok=True)
    overrides["codex"].write_text('[mcp_servers.other]\ncommand = "echo"\n', encoding="utf-8")

    # Install all 4 hosts in one call
    res = install_mcp_host("all", overrides=overrides)
    assert res["status"] == "registered"
    assert len(res["results"]) == 4

    status = mcp_status(overrides)
    assert status["server"]["tool_count"] == 9
    assert all(h["registered"] for h in status["hosts"])

    # Verify unrelated servers survived
    cursor_json = json.loads(overrides["cursor"].read_text(encoding="utf-8"))
    assert "other" in cursor_json["mcpServers"] and "conductor" in cursor_json["mcpServers"]
    codex_toml = overrides["codex"].read_text(encoding="utf-8")
    assert "[mcp_servers.other]" in codex_toml and "[mcp_servers.conductor]" in codex_toml

    # Uninstall Claude & verify
    un = uninstall_mcp_host("claude", overrides=overrides)
    assert un["removed"] is True
    after = mcp_status(overrides)
    claude_entry = next(h for h in after["hosts"] if h["host"] == "claude")
    assert claude_entry["registered"] is False

    # Real stdio MCP handshake test
    handshake = probe_mcp_server(timeout=10.0)
    assert handshake["ok"] is True
    assert handshake["tool_count"] == 9


def test_mcp_server_nine_tools_and_mcp_worker_roundtrip(tmp_path: Path):
    assert len(tool_specs()) == 9
    server = BridgeMcpServer(default_project=tmp_path)

    def call(name: str, arguments: dict):
        resp = server.handle_message({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })
        assert resp is not None
        assert resp["result"]["isError"] is False
        return json.loads(resp["result"]["content"][0]["text"])

    # Dispatch in MCP worker mode
    d = call("bridge_dispatch", {
        "prompt": "Review module X",
        "executor": "cursor",
        "mode": "mcp",
        "model": "claude-4-sonnet",
        "caller_host": "antigravity",
        "caller_model": "Gemini 3.1 Pro",
        "project_path": str(tmp_path),
    })
    tid = d["task"]["task_id"]
    assert d["task"]["status"] == "queued"

    # Worker polls & claims
    polled = call("worker_poll", {"host": "cursor", "model": "claude-4-sonnet", "session_id": "cur-1", "project_path": str(tmp_path)})
    assert polled["claimed_task"]["task_id"] == tid

    # Worker reports progress
    prog = call("worker_progress", {"task_id": tid, "progress": "Analyzing AST", "project_path": str(tmp_path)})
    assert prog["cancelled"] is False
    assert prog["task"]["progress_text"] == "Analyzing AST"

    # Probe sees active worker & route
    pr = call("bridge_probe", {"project_path": str(tmp_path)})
    assert pr["probe"]["summary"]["active_tasks"] == 1
    assert pr["routes"]["active"][0]["caller_model"] == "Gemini 3.1 Pro"

    # Worker completes
    done = call("worker_complete", {"task_id": tid, "status": "completed", "result": "All clean", "project_path": str(tmp_path)})
    assert done["task"]["status"] == "completed"
    assert done["task"]["result_text"] == "All clean"

    # Wait returns immediately
    waited = call("bridge_wait", {"task_ids": [tid], "timeout_seconds": 3, "project_path": str(tmp_path)})
    assert waited["completed"] is True


def test_panel_http_api_end_to_end(tmp_path: Path):
    overrides = {
        "antigravity": tmp_path / "ag.json",
        "cursor": tmp_path / "cursor.json",
        "codex": tmp_path / "codex.toml",
        "claude": tmp_path / "claude.json",
    }
    backend = BridgeBackend(
        tmp_path,
        probe_interval=10.0,
        mcp_overrides=overrides,
        version_manager=VersionManager(state_dir=tmp_path / "versions"),
    )
    backend.start()
    httpd, token = make_http_server(backend, port=0)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def api(method: str, path: str, body: dict | None = None, auth: bool = True):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    try:
        # Unauthorized rejected
        with pytest.raises(urllib.error.HTTPError) as exc:
            api("GET", "/api/state", auth=False)
        assert exc.value.code == 401

        code, state = api("GET", "/api/state")
        assert code == 200
        assert state["service"]["version"] == "2.0.0"

        # Dispatch MCP task via API, then cancel via API
        _, d = api("POST", "/api/tasks/dispatch", {
            "prompt": "Panel test task",
            "executor": "claude",
            "mode": "mcp",
            "model": "claude-opus-4-1",
            "caller_host": "codex",
            "caller_model": "gpt-5.4",
        })
        tid = d["task"]["task_id"]
        _, logs = api("GET", f"/api/task/logs?id={tid}")
        assert logs["events"] == []
        Path(d["task"]["stdout_path"]).write_text('{"type":"result","result":"已完成"}\n', encoding="utf-8")
        _, logs = api("GET", f"/api/task/logs?id={tid}")
        assert logs["events"][0]["summary"] == "已完成"
        assert json.loads(logs["stdout"])["result"] == "已完成"
        _, c = api("POST", "/api/tasks/cancel", {"task_id": tid})
        assert c["task"]["status"] == "cancelled"

        # One-click MCP install via API
        _, inst = api("POST", "/api/mcp/install", {"host": "all"})
        assert inst["ok"] is True
        assert all(h["registered"] for h in inst["mcp"]["hosts"])

        # Pin default model for Codex and verify dispatch inherits it automatically
        _, saved = api("POST", "/api/routing/defaults", {
            "host": "codex",
            "model": "gpt-6.2-astra",
            "provider": "magpie",
            "reasoning_effort": "high",
            "mode": "mcp",
        })
        assert saved["saved"]["model"] == "gpt-6.2-astra"
        _, inherited = api("POST", "/api/tasks/dispatch", {
            "prompt": "Auto model test",
            "executor": "codex",
            "caller_host": "antigravity",
            "caller_model": "Gemini 3.1 Pro",
        })
        assert inherited["task"]["executor_model"] == "gpt-6.2-astra"
        assert inherited["task"]["executor_provider"] == "magpie"
        assert inherited["task"]["reasoning_effort"] == "high"
        assert inherited["task"]["executor_mode"] == "mcp"
    finally:
        httpd.shutdown()
        httpd.server_close()
        backend.close()


def test_dispatch_auto_records_recent_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = tmp_path / "global-projects.json"
    monkeypatch.setenv("AGENT_BRIDGE_PROJECTS_FILE", str(registry))

    proj_a = tmp_path / "proj-a"
    proj_b = tmp_path / "proj-b"
    proj_a.mkdir()
    proj_b.mkdir()

    server = BridgeMcpServer(proj_a)
    for prompt, target in [("Task in A", proj_a), ("Task in B", proj_b)]:
        resp = server.handle_message({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "bridge_dispatch",
                "arguments": {
                    "prompt": prompt,
                    "executor": "cursor",
                    "mode": "mcp",
                    "project_path": str(target),
                },
            },
        })
        assert resp is not None
        assert resp["result"]["isError"] is False
        time.sleep(0.01)

    backend = BridgeBackend(
        proj_a,
        probe_interval=60.0,
        version_manager=VersionManager(state_dir=tmp_path / "versions"),
    )
    try:
        state = backend.state_payload()
        recent = state["recent_projects"]
        assert proj_a.resolve().as_posix() in recent
        assert proj_b.resolve().as_posix() in recent
        assert recent[0] == proj_a.resolve().as_posix()
        assert recent[1] == proj_b.resolve().as_posix()
    finally:
        backend.close()
