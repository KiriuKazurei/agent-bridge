"""Loopback HTTP read interface; uses the shared ledger and no external Agent."""
import json
import threading
from urllib.request import Request, build_opener, ProxyHandler

urlopen = build_opener(ProxyHandler({})).open
from urllib.error import HTTPError

import pytest

from conductor.panel import create_server
from tests.conftest import chain_plan, pending_native_approval


def test_desktop_recovers_after_backend_crash_and_refuses_live_instance(gateway):
    import os
    import subprocess
    import sys
    from conductor.panel import _process_running
    project = gateway.context.project_path
    descriptor = project / ".conductor/approval-bridge.json"
    command = [sys.executable, "-u", "-m", "conductor.panel", "--project", str(project), "--port", "0", "--desktop"]
    assert _process_running(os.getpid()) and not _process_running(0)

    def start():
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert child.stdout.readline().startswith(b"http://127.0.0.1:")
        assert child.stdout.readline().strip()
        return child

    child = start()
    try:
        original = descriptor.read_bytes()
        duplicate = subprocess.run(command, input=b"", capture_output=True, timeout=15)
        assert duplicate.returncode != 0
        assert descriptor.read_bytes() == original
        child.kill(); child.wait(timeout=10)
        child.stdin.close(); child.stdout.close(); child.stderr.close()
        assert descriptor.exists()
        child = start()
        assert json.loads(descriptor.read_text(encoding="utf-8"))["pid"] != json.loads(original)["pid"]
        assert descriptor.with_name("approval-bridge.stale.json").read_bytes() == original
        child.communicate(input=b"", timeout=15)
        assert child.returncode == 0 and not descriptor.exists()
    finally:
        if child.poll() is None:
            child.kill(); child.communicate()


def test_panel_auth_state_and_task_details(gateway):
    gateway.plan_apply("p", "v1", **chain_plan())
    server, token, _lock = create_server(gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base, timeout=3) as response:
            assert "Conductor" in response.read().decode()
        with pytest.raises(HTTPError) as caught:
            urlopen(base + "/api/state", timeout=3)
        assert caught.value.code == 401
        request = Request(base + "/api/state", headers={"Authorization": "Bearer " + token})
        with urlopen(request, timeout=3) as response:
            result = json.load(response)
        assert result["graph"]["ready"] == ["t1"]
        view = result["workbench"]
        assert view["progress"] == {"accepted": 0, "total": 3, "cancelled": 0}
        assert len(view["agents"]) == 1 and view["agents"][0]["kind"] == "controller"
        assert all(t["phase"]["percent"] is None for t in view["tasks"])
        assert next(t for t in view["tasks"] if t["task_id"] == "t2")["upstream"] == ["t1"]
        request = Request(base + "/api/task?id=t1", headers={"Authorization": "Bearer " + token})
        with urlopen(request, timeout=3) as response:
            assert json.load(response)["task"]["task_id"] == "t1"
        request = Request(base + "/api/state", headers={"Host": "attacker.example", "Authorization": "Bearer " + token})
        with pytest.raises(HTTPError) as caught:
            urlopen(request, timeout=3)
        assert caught.value.code == 403
    finally:
        server.shutdown(); thread.join(3); server.server_close()


def test_workbench_distinguishes_delegation_dependencies_and_historical_binding(gateway):
    from conductor.workbench import build_workbench
    request = pending_native_approval(gateway)
    root = gateway.registry.executor_for("dsh:desktop").root
    (root / (request["attempt_id"] + ".running.json")).write_text(json.dumps({
        "attempt_id": request["attempt_id"], "parent_session_id": "historical-native-parent"}), encoding="utf-8")
    gateway.config.dsh_session_id = "different-current-parent"
    # The recorded request is authoritative for history, even after configuration changes.
    graph = {"tasks": [gateway._public_task(t) for t in gateway.ledger.list_tasks()],
             "edges": [{"from_task": "t1", "to_task": "t2", "edge_type": "blocks"}]}
    view = build_workbench(gateway, graph)
    controller = next(a for a in view["agents"] if a["kind"] == "controller")
    parent = next(a for a in view["agents"] if a["kind"] == "native_parent")
    child = next(a for a in view["agents"] if a["kind"] == "worker")
    assert parent["parent_id"] == controller["id"] and child["parent_id"] == parent["id"]
    assert parent["session_id"] == "historical-native-parent"
    assert child["session_id"] == "session-native-test"
    assert parent["relationship"] == "bridge" and child["relationship"] == "native_child"
    by_id = {t["task_id"]: t for t in view["tasks"]}
    assert by_id["t2"]["upstream"] == ["t1"] and by_id["t2"]["upstream_accepted"] == 0
    assert by_id["t2"]["worker_id"] is None  # Task dependencies never invent Agent children.
    assert by_id["t1"]["phase"]["kind"] == "workflow_stage" and by_id["t1"]["phase"]["percent"] is None
    (root / (request["attempt_id"] + ".running.json")).unlink()
    view = build_workbench(gateway, graph)
    assert not any(a["kind"] == "native_parent" for a in view["agents"])
    assert next(a for a in view["agents"] if a["kind"] == "worker")["relationship"] == "dispatch"


def test_workbench_uses_revised_dependencies_and_keeps_cancelled_history(gateway):
    from conductor.workbench import build_workbench
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.cancel("cancel", "t1")
    before = build_workbench(gateway, gateway.graph_get())
    assert next(t for t in before["tasks"] if t["task_id"] == "t2")["upstream"] == ["t1"]
    gateway.dependencies_update("unlink", "t2", ["t1"], [], "旧任务作废，撤销下游前置")
    view = build_workbench(gateway, gateway.graph_get())
    tasks = {t["task_id"]: t for t in view["tasks"]}
    assert tasks["t1"]["status"] == "cancelled" and view["progress"]["cancelled"] == 1
    assert tasks["t2"]["upstream"] == [] and tasks["t2"]["status"] == "ready"
    assert tasks["t3"]["upstream"] == ["t2"] and tasks["t3"]["status"] == "pending"


def test_workbench_empty_progress_and_cancelled_tasks(gateway):
    from conductor.workbench import build_workbench
    empty = build_workbench(gateway, {"tasks": [], "edges": []})
    assert empty["agents"] == [] and empty["progress"]["total"] == 0
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.cancel("cancel", "t1")
    graph = gateway.graph_get()
    view = build_workbench(gateway, graph)
    assert view["progress"] == {"accepted": 0, "total": 2, "cancelled": 1}
    assert all(a["kind"] == "controller" for a in view["agents"])


def test_workbench_keeps_multiple_controllers_and_their_tasks_separate(gateway, project):
    from conductor.workbench import build_workbench
    from tests.conftest import make_gateway
    gateway.plan_apply("owners-plan", "v1", **chain_plan())
    other = make_gateway(project, host="dsh", owner="second", session_id="second-controller", access="write")
    try:
        gateway.handoff("owners-handoff", "dsh", "second", "second-controller", "t1")
        view = build_workbench(gateway, gateway.graph_get())
        controllers = {node["id"]: node for node in view["agents"] if node["kind"] == "controller"}
        assert len(controllers) == 2
        task_sets = [set(node["task_ids"]) for node in controllers.values()]
        assert task_sets[0].isdisjoint(task_sets[1])
        assert set.union(*task_sets) == {"t1", "t2", "t3"}
        for task in view["tasks"]:
            assert task["task_id"] in controllers[task["controller_id"]]["task_ids"]
    finally:
        other.ledger.close()


def test_workbench_mixed_phases_and_incomplete_session_metadata(tmp_path):
    from conductor.workbench import build_workbench, phase
    from tests.conftest import make_workbench_fixture
    gateway = make_workbench_fixture(tmp_path)
    try:
        view = build_workbench(gateway, gateway.graph_get())
        tasks = {t["task_id"]: t for t in view["tasks"]}
        assert tasks["demo-b"]["pending_approvals"] == 1
        assert tasks["demo-a"]["phase"]["index"] == 2
        assert tasks["demo-aggregate"]["upstream_accepted"] == 0 and len(tasks["demo-aggregate"]["upstream"]) == 2
        assert tasks["demo-aggregate"]["phase"]["index"] == 1
        assert tasks["demo-review"]["native_session_id"] is None
        assert tasks["demo-review"]["phase"]["label"] == "交付完成 · 等待验收"
        assert phase("blocked", True, {"dispatch_state": "unknown"})["index"] == 1
        assert phase("blocked", True, {}, "delivery_missing")["index"] == 3
        assert phase("failed", True, {"dispatch_state": "not_delivered"})["index"] == 1
        assert view["progress"] == {"accepted": 1, "total": 6, "cancelled": 1}
    finally:
        gateway.ledger.close()


def test_desktop_plugin_and_human_scopes(gateway):
    native = pending_native_approval(gateway)
    server, read_token, _ = create_server(gateway, desktop=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    def call(route, token, data=None, **headers):
        req = Request(base + route, data=json.dumps(data).encode() if data is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", **headers})
        with urlopen(req, timeout=4) as response:
            return json.load(response)
    try:
        restart = {"request_id": "desktop-restart"}
        for token in (read_token, server.plugin_token):
            with pytest.raises(HTTPError) as caught:
                call("/api/runtime/restart", token, restart)
            assert caught.value.code == 403
        with pytest.raises(HTTPError) as caught:
            call("/api/runtime/restart", server.human_token, restart, Origin="http://attacker.example")
        assert caught.value.code == 403
        before = gateway.ledger.list_attempts(native["task_id"])
        generation = call("/api/runtime/restart", server.human_token, restart)
        assert call("/api/runtime/restart", server.human_token, restart) == generation
        assert gateway.ledger.list_attempts(native["task_id"]) == before
        binding = call("/api/approval/context?native_session_id=session-native-test", server.plugin_token)
        assert binding["task_id"] == native["task_id"] and binding["parent"]["host"] == "codex"
        item = call("/api/approvals/request", server.plugin_token, native)
        assert call("/api/approvals", read_token)["approvals"][0]["status"] == "pending"
        decision = {"approval_id": item["approval_id"], "fingerprint": item["fingerprint"], "outcome": "allowed-once"}
        for token in (read_token, server.plugin_token):
            with pytest.raises(HTTPError) as caught:
                call("/api/approvals/decide", token, decision)
            assert caught.value.code == 403
        with pytest.raises(HTTPError) as caught:
            call("/api/approvals/decide", server.human_token, decision, Origin="http://attacker.example")
        assert caught.value.code == 403
        assert call("/api/approvals/decide", server.human_token, decision)["status"] == "decided"
        assert call("/api/approvals/ack", server.plugin_token, decision)["status"] == "resolved"
        with pytest.raises(HTTPError):
            call("/api/state", server.plugin_token)
    finally:
        server.shutdown(); thread.join(3); server.server_close()


def test_one_click_reload_bumps_conductor_configs_and_preserves_other_servers(gateway, tmp_path, monkeypatch):
    import tomllib
    secret = "obsidian-bearer-do-not-leak"
    cursor = tmp_path / "cursor"
    codex = tmp_path / "codex"
    cursor.mkdir(); codex.mkdir()
    cursor_path = cursor / "mcp.json"
    codex_path = codex / "config.toml"
    cursor_path.write_text(json.dumps({"mcpServers": {
        "obsidian": {"type": "http", "headers": {"Authorization": secret}},
        "conductor": {"command": "python", "args": ["-m", "conductor.mcp_server"], "env": {"OTHER": "keep"}},
    }}, indent=2) + "\n", encoding="utf-8")
    codex_path.write_text(
        '# kept\nmodel = "selected"\n[mcp_servers.kept]\ncommand = "existing"\n[mcp_servers.kept.env]\nPRIVATE = "retained"\n\n'
        '[mcp_servers.conductor]\ncommand = "python"\nargs = ["-m", "conductor.mcp_server"]\nenabled = true\n\n'
        '[mcp_servers.conductor.env]\nOTHER = "keep"\n', encoding="utf-8")
    monkeypatch.setattr("conductor.panel.host_homes", lambda: (cursor, codex))
    native = pending_native_approval(gateway)
    server, read_token, _ = create_server(gateway, desktop=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def call(route, token, data=None, **headers):
        req = Request(base + route, data=json.dumps(data).encode() if data is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", **headers})
        with urlopen(req, timeout=4) as response:
            return json.load(response)

    try:
        body = {"request_id": "reload-one"}
        for token in (read_token, server.plugin_token):
            with pytest.raises(HTTPError) as caught:
                call("/api/runtime/reload", token, body)
            assert caught.value.code == 403
        with pytest.raises(HTTPError) as caught:
            call("/api/runtime/reload", server.human_token, body, Origin="http://attacker.example")
        assert caught.value.code == 403
        before = gateway.ledger.list_attempts(native["task_id"])
        result = call("/api/runtime/reload", server.human_token, body)
        replay = call("/api/runtime/reload", server.human_token, body)
        assert replay == result
        assert result["restart"]["generation"]
        generation = result["mcp"]["generation"]
        assert len(generation) == 32 and result["mcp"]["cursor"]["updated"] and result["mcp"]["codex"]["updated"]
        assert secret not in json.dumps(result) and "retained" not in json.dumps(result)
        saved = json.loads(cursor_path.read_text(encoding="utf-8"))
        assert saved["mcpServers"]["obsidian"]["headers"]["Authorization"] == secret
        assert saved["mcpServers"]["conductor"]["env"] == {"OTHER": "keep", "CONDUCTOR_MCP_RELOAD": generation}
        assert saved["mcpServers"]["conductor"]["args"] == ["-m", "conductor.mcp_server"]
        parsed = tomllib.loads(codex_path.read_text(encoding="utf-8"))
        assert parsed["mcp_servers"]["kept"]["env"]["PRIVATE"] == "retained"
        assert parsed["mcp_servers"]["conductor"]["command"] == "python"
        assert parsed["mcp_servers"]["conductor"]["env"]["OTHER"] == "keep"
        assert parsed["mcp_servers"]["conductor"]["env"]["CONDUCTOR_MCP_RELOAD"] == generation
        assert gateway.ledger.list_attempts(native["task_id"]) == before
        cursor_before = cursor_path.read_text(encoding="utf-8")
        assert call("/api/runtime/reload", server.human_token, body) == result
        assert cursor_path.read_text(encoding="utf-8") == cursor_before
        again = call("/api/runtime/reload", server.human_token, {"request_id": "reload-two"})
        assert again["mcp"]["generation"] != generation
        saved = json.loads(cursor_path.read_text(encoding="utf-8"))
        assert saved["mcpServers"]["obsidian"]["headers"]["Authorization"] == secret
        assert saved["mcpServers"]["conductor"]["env"]["CONDUCTOR_MCP_RELOAD"] == again["mcp"]["generation"]
        cursor_path.write_text("{", encoding="utf-8")
        with pytest.raises(HTTPError) as caught:
            call("/api/runtime/reload", server.human_token, {"request_id": "reload-bad"})
        assert caught.value.code == 409
        assert cursor_path.read_text(encoding="utf-8") == "{"
        assert tomllib.loads(codex_path.read_text(encoding="utf-8"))["mcp_servers"]["kept"]["env"]["PRIVATE"] == "retained"
    finally:
        server.shutdown(); thread.join(3); server.server_close()


@pytest.mark.parametrize("failure", ["parse", "write"])
def test_reload_second_host_failure_preserves_both_configs(gateway, tmp_path, monkeypatch, failure):
    from conductor import mcp_reload
    from conductor.errors import ConductorError
    cursor, codex = tmp_path / "cursor", tmp_path / "codex"
    cursor.mkdir(); codex.mkdir()
    cursor_path, codex_path = cursor / "mcp.json", codex / "config.toml"
    cursor_path.write_text('{"mcpServers":{"conductor":{"command":"python"}}}', encoding="utf-8")
    codex_path.write_text("[" if failure == "parse" else '[mcp_servers.conductor]\ncommand="python"\n', encoding="utf-8")
    before = [cursor_path.read_bytes(), codex_path.read_bytes()]
    write = mcp_reload._atomic_write
    def fail_second(path, text):
        if path == codex_path:
            raise OSError("injected second-host write failure")
        write(path, text)
    if failure == "write":
        monkeypatch.setattr(mcp_reload, "_atomic_write", fail_second)
    with pytest.raises(ConductorError) as caught:
        mcp_reload.reload_registered_mcp(gateway.context.project_path, "second-fails", cursor, codex)
    assert caught.value.code == "mcp_reload_failed"
    assert [cursor_path.read_bytes(), codex_path.read_bytes()] == before
    assert not (gateway.ledger.root / "runtime-restart.json").exists()
    assert not (gateway.ledger.root / "mcp-reload.json").exists()


def test_reload_interleaved_replay_preserves_latest_generation(gateway, tmp_path):
    from conductor.mcp_reload import reload_registered_mcp
    cursor, codex = tmp_path / "cursor", tmp_path / "codex"
    cursor.mkdir(); codex.mkdir()
    path = cursor / "mcp.json"
    path.write_text('{"mcpServers":{"conductor":{"command":"python"}}}', encoding="utf-8")
    project = gateway.context.project_path
    first = reload_registered_mcp(project, "first", cursor, codex)
    latest = reload_registered_mcp(project, "second", cursor, codex)
    before = [path.read_bytes(), (gateway.ledger.root / "runtime-restart.json").read_bytes()]
    assert reload_registered_mcp(project, "first", cursor, codex) == first
    assert before == [path.read_bytes(), (gateway.ledger.root / "runtime-restart.json").read_bytes()]
    assert first["mcp"]["generation"] != latest["mcp"]["generation"]
