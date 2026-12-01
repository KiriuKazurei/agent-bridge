import io
import json
import subprocess
import sys
from pathlib import Path

from conductor.mcp_server import ConductorMcp, read_message, tool_specs

from tests.conftest import McpClient, chain_plan, mcp_process, os_env


def test_packaged_wheel_workflow_and_restart(project, tmp_path):
    import os
    import time
    import zipfile
    import pytest
    from tests.conftest import ok_delivery
    artifact = os.environ.get("CONDUCTOR_WHEEL")
    if not artifact:
        pytest.skip("设置 CONDUCTOR_WHEEL 验证实际 wheel，不在普通测试中重复打包")
    installed = tmp_path / "installed-wheel"
    with zipfile.ZipFile(artifact) as wheel:
        wheel.extractall(installed)
    for relative in ("schemas/delivery.json", "web/index.html", "validation/validate-delivery.ps1"):
        assert (installed / "conductor" / relative).is_file()
    root = project / ".conductor"
    root.mkdir()
    (root / "config.toml").write_text('default_executor="dsh:desktop"\nworkspace_mode="shared"\n'
        'single_active_worker=true\ndsh_session_id="fixture-parent"\ndsh_provider="fixture"\ndsh_model="fixture"\n', encoding="utf-8")
    mailbox = root / "dsh"
    mailbox.mkdir()
    (mailbox / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": [{"session_id": "fixture-parent"}]}), encoding="utf-8")
    env = os_env()
    env["PYTHONPATH"] = str(installed)
    client = McpClient(subprocess.Popen([sys.executable, "-u", "-m", "conductor.mcp_server"],
        cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
    try:
        assert client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "wheel-test", "version": "1"}})["result"]
        tools = client.request("tools/list")["result"]["tools"]
        assert {"conductor_resume", "conductor_rework_authorize", "conductor_restart"} <= {t["name"] for t in tools}
        assert not client.tool("conductor_connect", {"project_path": str(project), "session_id": "packaged-parent"})[0]["isError"]
        assert not client.tool("conductor_plan_apply", {"request_id": "plan", "plan_revision": "v1", **chain_plan()})[0]["isError"]
        result, dispatched = client.tool("conductor_dispatch", {"request_id": "dispatch", "task_id": "t1"})
        assert not result["isError"]
        attempt = dispatched["attempt_id"]
        (mailbox / (attempt + ".request.json")).replace(mailbox / (attempt + ".running.json"))
        directory = root / "artifacts" / attempt
        assert (directory / "validate-delivery.ps1").read_text(encoding="utf-8") == (installed / "conductor/validation/validate-delivery.ps1").read_text(encoding="utf-8")
        delivery = ok_delivery(); delivery.update(task_id="t1", attempt_id=attempt)
        (directory / "delivery.json").write_text(json.dumps(delivery), encoding="utf-8")
        (mailbox / (attempt + ".state.json")).write_text(json.dumps({"attempt_id": attempt, "status": "completed", "drained": True}), encoding="utf-8")
        assert client.tool("conductor_status", {"task_id": "t1"})[1]["tasks"][0]["status"] == "completed"
        assert not client.tool("conductor_review_start", {"request_id": "review", "task_id": "t1"})[0]["isError"]
        evidence = directory / "parent-fixture.log"
        evidence.write_text("packaged workflow fixture; no model or Unity executed\n", encoding="utf-8")
        result, accepted = client.tool("conductor_review_submit", {"request_id": "accept", "task_id": "t1", "decision": "accept",
            "evidence": [{"kind": "log", "path": str(evidence)}], "findings": []})
        assert not result["isError"] and accepted["status"] == "accepted"
        before = client.tool("conductor_describe")[1]
        assert not client.tool("conductor_restart", {"request_id": "restart"})[0]["isError"]
        after = client.tool("conductor_describe")[1]
        assert before["brain"] == after["brain"]
        assert before["runtime"]["worker_pid"] != after["runtime"]["worker_pid"]
        assert client.tool("conductor_status", {"task_id": "t1"})[1]["tasks"][0]["status"] == "accepted"
    finally:
        client.close()


def test_worker_import_paths_keep_repo_and_drop_finder_objects():
    from conductor.mcp_supervisor import worker_import_paths
    paths = worker_import_paths()
    assert paths[0] == str(Path(__file__).resolve().parents[1])
    assert all(isinstance(item, str) and item for item in paths)
    assert Path(paths[0], "conductor", "mcp_server.py").is_file()


def test_content_length_and_ping_frame():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
    raw = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    class Stream:
        buffer = io.BytesIO(raw)

    message = read_message(Stream())
    assert message["method"] == "ping"


def test_bound_stdio_worker_publishes_heartbeat_and_closes_its_own_connection(project):
    import time
    from tests.conftest import make_gateway
    from conductor.connections import connection_snapshot
    gateway = make_gateway(project, session_id='codex-main-1')
    client=McpClient(mcp_process(project))
    try:
        client.request('initialize')
        client.tool('conductor_connect')
        row=next(item for item in connection_snapshot(gateway)['agents'] if item['kind']=='controller')
        assert row['status']=='connected' and row['source']=='mcp_heartbeat'
        first=row['last_seen']; time.sleep(0.7)
        row=next(item for item in connection_snapshot(gateway)['agents'] if item['kind']=='controller')
        assert row['last_seen']>first
    finally: client.close()
    row=next(item for item in connection_snapshot(gateway)['agents'] if item['kind']=='controller')
    assert row['status']=='offline'
    gateway.ledger.close()


def test_tool_arrays_advertise_objects_and_validate_elements(gateway):
    specs = {tool["name"]: tool["inputSchema"] for tool in tool_specs()}
    for name, keys in [("conductor_plan_apply", ["requirements", "tasks", "edges"]),
                       ("conductor_review_submit", ["evidence", "findings"])]:
        for key in keys:
            assert specs[name]["properties"][key]["items"]["type"] == "object"
    result = ConductorMcp(gateway).call("conductor_plan_apply", {
        "request_id": "bad", "plan_revision": "v1", "requirements": ["not-an-object"], "tasks": [], "edges": []})
    assert result["isError"]
    assert gateway.ledger.list_tasks() == []


def test_stdio_initialize_plan_and_unknown_field(project, tmp_path):
    proc = mcp_process(project)
    client = McpClient(proc)
    try:
        initialized = client.request(
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        )
        assert initialized["result"]["serverInfo"]["name"] == "conductor"
        listed = client.request("tools/list")
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert "conductor_plan_apply" in names
        assert "conductor_review_submit" in names
        assert "conductor_handoff" in names
        assert "conductor_failure_reassess" in names
        assert "conductor_dependencies_update" in names
        assert {"conductor_approval_inbox", "conductor_approval_decide"} <= names
        described, body = client.tool("conductor_describe")
        assert described["isError"] is False
        assert body["connected"] is False
        _result, connected = client.tool("conductor_connect")
        assert connected["connected"] is True
        assert "token" not in connected
        _result, inbox = client.tool("conductor_approval_inbox")
        assert inbox == {"approvals": []}
        plan = chain_plan()
        _result, applied = client.tool(
            "conductor_plan_apply",
            {"request_id": "stdio-plan", "plan_revision": "rev-1", **plan},
        )
        assert applied["ready"] == ["t1"]
        _result, graph = client.tool("conductor_graph_get")
        assert graph["ready"] == ["t1"]
        failed, error = client.tool("conductor_graph_get", {"extra": True})
        assert failed["isError"] is True
        assert error["error"] == "unknown_field"
    finally:
        client.close()

    import sqlite3

    db = sqlite3.connect(project / ".conductor" / "ledger.db")
    count = db.execute("SELECT COUNT(*) FROM brain_requests").fetchone()[0]
    assert count == 1
    db.close()
    proc = None


def test_global_stdio_requires_binding_and_isolates_projects(tmp_path):
    clients = []
    projects = [tmp_path / "project-a", tmp_path / "project-b"]
    try:
        for index, project in enumerate(projects):
            project.mkdir()
            proc = subprocess.Popen([sys.executable, "-m", "conductor.mcp_server"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=str(tmp_path), env=os_env())
            client = McpClient(proc)
            clients.append(client)
            assert client.request("initialize")["result"]["serverInfo"]["name"] == "conductor"
            assert "conductor_dsh_configure" in {t["name"] for t in client.request("tools/list")["result"]["tools"]}
            assert client.tool("conductor_describe")[1]["mode"] == "global"
            assert client.tool("conductor_plan_apply", {"request_id": "x", "plan_revision": "v1", **chain_plan()})[0]["isError"]
            assert not (project / ".conductor").exists()
            assert client.tool("conductor_connect")[0]["isError"]
            result, bound = client.tool("conductor_connect", {"project_path": str(project), "session_id": f"chat-{index}"})
            assert not result["isError"]
            assert bound["project_path"] == str(project.resolve())
            assert client.tool("conductor_connect", {"project_path": str(tmp_path), "session_id": "other"})[1]["error"] == "binding_mismatch"
            assert client.tool("conductor_graph_get")[1]["tasks"] == []
        first = clients[0]
        result, configured = first.tool("conductor_dsh_configure", {"session_id": "native-a", "provider": "chosen", "model": "exact"})
        assert not result["isError"]
        assert configured["model"] == "exact"
        assert first.tool("conductor_plan_apply", {"request_id": "x", "plan_revision": "v1", **chain_plan()})[1]["ready"] == ["t1"]
        assert clients[1].tool("conductor_graph_get")[1]["tasks"] == []
        import tomllib
        assert tomllib.loads((projects[0] / ".conductor/config.toml").read_text(encoding="utf-8"))["dsh_model"] == "exact"
        assert "dsh_model" not in tomllib.loads((projects[1] / ".conductor/config.toml").read_text(encoding="utf-8"))
    finally:
        for client in clients:
            client.close()


def test_cursor_parent_binds_separately_and_keeps_codex_default(tmp_path):
    project = tmp_path / "cursor-project"
    project.mkdir()
    proc = subprocess.Popen([sys.executable, "-m", "conductor.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(tmp_path), env=os_env())
    client = McpClient(proc)
    try:
        client.request("initialize")
        names = {tool["name"] for tool in client.request("tools/list")["result"]["tools"]}
        assert "conductor_resume" in names
        result, bound = client.tool("conductor_connect", {"project_path": str(project), "session_id": "cursor-chat-1", "host": "cursor"})
        assert not result["isError"]
        assert bound["host"] == "cursor"
        assert bound["session_id"] == "cursor-chat-1"
        assert client.tool("conductor_connect", {"project_path": str(project), "session_id": "cursor-chat-1", "host": "codex"})[1]["error"] == "binding_mismatch"
        assert client.tool("conductor_plan_apply", {"request_id": "cursor-plan", "plan_revision": "v1", **chain_plan()})[1]["ready"] == ["t1"]
        reviewers = {task["reviewer"] for task in client.tool("conductor_graph_get")[1]["tasks"]}
        assert reviewers == {"cursor:default"}
    finally:
        client.close()


def test_cursor_installer_preserves_other_servers_and_omits_secrets(tmp_path):
    import importlib.util
    script = Path(__file__).resolve().parents[1] / "scripts/install-cursor-mcp.py"
    spec = importlib.util.spec_from_file_location("install_cursor_mcp", script)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    path = tmp_path / "mcp.json"
    secret = "token-must-stay-out-of-receipt"
    path.write_text(json.dumps({"mcpServers": {"obsidian": {"type": "http", "headers": {"Authorization": secret}}}}, indent=2), encoding="utf-8")
    assert installer.install(tmp_path, apply=False)["changed"] == [str(path)]
    assert secret in path.read_text(encoding="utf-8")
    receipt = installer.install(tmp_path, apply=True)
    assert secret not in json.dumps(receipt)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["obsidian"]["headers"]["Authorization"] == secret
    assert saved["mcpServers"]["conductor"]["args"] == ["-m", "conductor.mcp_server"]
    assert installer.install(tmp_path, apply=True)["changed"] == []


def test_global_installer_preserves_config_and_is_idempotent(tmp_path):
    import importlib.util
    import tomllib
    script = Path(__file__).resolve().parents[1] / "scripts/install-codex-mcp.py"
    spec = importlib.util.spec_from_file_location("install_codex_mcp", script)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    config = tmp_path / "config.toml"
    original = '# retained comment\nmodel = "selected"\n[mcp_servers.kept]\ncommand = "existing"\n[mcp_servers.kept.env]\nPRIVATE = "retained"\n'
    config.write_text(original, encoding="utf-8")
    installer.install(tmp_path, apply=False)
    assert config.read_text(encoding="utf-8") == original
    receipt = installer.install(tmp_path, apply=True)
    text = config.read_text(encoding="utf-8")
    assert text.startswith(original.rstrip())
    data = tomllib.loads(text)
    assert data["mcp_servers"]["conductor"]["args"] == ["-m", "conductor.mcp_server"]
    assert data["model"] == "selected"
    assert (Path(receipt["backup"]) / "0-config.toml").read_text(encoding="utf-8") == original
    assert installer.install(tmp_path, apply=True)["changed"] == []


def test_global_mode_does_not_silently_override_restricted_access():
    result = subprocess.run([sys.executable, "-m", "conductor.mcp_server", "--access", "project_read_only"],
        input=b"", capture_output=True, env=os_env(), timeout=10)
    assert result.returncode == 2
    assert b"--project" in result.stderr


def test_stdio_project_probe_runs_while_client_is_silent(project):
    import time
    client = McpClient(mcp_process(project))
    try:
        client.request("initialize")
        _, identity = client.tool("conductor_connect")
        report_path = project / ".conductor/connections/agent-probe.json"
        first = None
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if report_path.is_file():
                stamp = json.loads(report_path.read_bytes())["checked_at"]
                if first is None:
                    first = stamp
                elif stamp > first:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("no second periodic observation without MCP calls")
        result, report = client.tool("conductor_agent_probe")
        assert not result["isError"] and not report["stale"]
        assert identity["brain_id"] in report["controllers"]
    finally:
        client.close()


def test_stdio_reassesses_historical_rejection_without_dispatching_a_new_model(project):
    import time
    from tests.conftest import requirement, task
    client = McpClient(mcp_process(project))
    message = 'LlmError: 403: {"type":"invalid_request_error","message":"request illegal","upstream_code":11140}'
    try:
        client.request("initialize")
        client.tool("conductor_connect")
        result, _ = client.tool("conductor_configure", {"workspace_mode": "shared", "max_active_workers": 1})
        assert not result["isError"]
        result, _ = client.tool("conductor_dsh_configure", {"session_id": "fixture-parent", "provider": "fixture-provider", "model": "fixture-model", "reasoning_effort": None})
        assert not result["isError"]
        root = project / ".conductor/dsh"; root.mkdir()
        (root / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": [{"session_id": "fixture-parent"}]}), encoding="utf-8")
        client.tool("conductor_plan_apply", {"request_id": "native-plan", "plan_revision": "v1", "requirements": [requirement()],
            "tasks": [task("native", "native", ["req-1"], executor="dsh:desktop")], "edges": []})
        result, _ = client.tool("conductor_dispatch", {"request_id": "native-dispatch", "task_id": "native"})
        assert not result["isError"]
        (root / "native-a1.request.json").rename(root / "native-a1.running.json")
        state = root / "native-a1.state.json"
        state.write_text(json.dumps({"attempt_id": "native-a1", "status": "failed", "drained": True, "native_tool_calls": 0,
            "pending_approval_ids": [], "pending_approvals": [], "failure_class": "executor", "error": message}), encoding="utf-8")
        (root / "native-a1.error.log").write_text(message, encoding="utf-8")
        original = state.read_bytes()
        assert client.tool("conductor_status", {"task_id": "native"})[1]["tasks"][0]["status"] == "failed"
        result, assessed = client.tool("conductor_failure_reassess", {"request_id": "assess", "task_id": "native",
            "expected_attempt_id": "native-a1", "reason": "审查原生请求拒绝并恢复当前执行配置"})
        assert not result["isError"] and assessed["recovery_allowed"]
        result, retried = client.tool("conductor_retry", {"request_id": "retry", "task_id": "native", "expected_attempt_id": "native-a1"})
        assert not result["isError"] and retried["failure_assessment_id"] == assessed["assessment_id"]
        assert retried["status"] == "ready" and not (root / "native-a2.request.json").exists()
        assert state.read_bytes() == original
    finally:
        client.close()


def test_stdio_explicitly_removes_cancelled_dependency_and_persists_audit(project):
    client = McpClient(mcp_process(project))
    try:
        client.request("initialize")
        client.tool("conductor_connect")
        client.tool("conductor_plan_apply", {"request_id": "plan", "plan_revision": "v1", **chain_plan()})
        assert client.tool("conductor_cancel", {"request_id": "cancel", "task_id": "t1"})[1]["status"] == "cancelled"
        assert "t2" not in client.tool("conductor_graph_get")[1]["ready"]
        arguments = {"request_id": "remove", "task_id": "t2", "expected_blockers": ["t1"],
                     "blockers": [], "reason": "旧任务已作废，显式撤销其前置边"}
        result, changed = client.tool("conductor_dependencies_update", arguments)
        assert not result["isError"] and changed["status"] == "ready"
        assert client.tool("conductor_dependencies_update", arguments)[1] == changed
        graph = client.tool("conductor_graph_get")[1]
        assert "t2" in graph["ready"] and "t3" not in graph["ready"]
        assert next(t for t in graph["tasks"] if t["task_id"] == "t1")["status"] == "cancelled"
        assert changed["change_id"] in client.tool("conductor_audit_export")[1]["markdown"]
    finally:
        client.close()
    client = McpClient(mcp_process(project))
    try:
        client.request("initialize"); client.tool("conductor_connect")
        assert "t2" in client.tool("conductor_graph_get")[1]["ready"]
        assert changed["change_id"] in client.tool("conductor_audit_export")[1]["markdown"]
    finally:
        client.close()


def _restart_client(project, *, source=None, session="restart-parent"):
    env = os_env()
    if source:
        env["PYTHONPATH"] = str(source)
    proc = subprocess.Popen([sys.executable, "-u", "-m", "conductor.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(source or Path(__file__).resolve().parents[1]), env=env)
    client = McpClient(proc)
    client.request("initialize")
    result, binding = client.tool("conductor_connect", {"project_path": str(project.resolve()), "session_id": session, "owner": "main"})
    assert not result["isError"]
    return client, binding


def test_restart_preserves_native_approval_attempt_and_original_parent(gateway, project):
    from tests.conftest import pending_native_approval
    native = pending_native_approval(gateway)
    pending = gateway.approvals.submit(native)
    state_file = project / ".conductor/dsh" / (native["attempt_id"] + ".state.json")
    original = state_file.read_bytes()
    client, binding = _restart_client(project, session=gateway.context.session_id)
    try:
        before = client.tool("conductor_describe")[1]
        config = project / ".conductor/config.toml"; original_config = config.read_bytes()
        config.write_bytes(original_config + b'\nmax_active_workers = 2\n')
        result, error = client.tool("conductor_restart", {"request_id": "cannot-bypass-active-config"})
        assert result["isError"] and error["error"] == "restart_failed"
        assert client.tool("conductor_describe")[1]["runtime"]["worker_pid"] == before["runtime"]["worker_pid"]
        config.write_bytes(original_config)
        result, restarted = client.tool("conductor_restart", {"request_id": "restart-one"})
        assert not result["isError"] and restarted["restarted"] and restarted["binding_preserved"]
        assert restarted["worker_pid"] != restarted["previous_worker_pid"]
        assert restarted["supervisor_pid"] == before["runtime"]["supervisor_pid"]
        assert client.tool("conductor_restart", {"request_id": "restart-one"})[1] == restarted
        after = client.tool("conductor_describe")[1]
        assert after["brain"] == before["brain"] and after["runtime"]["restart_count"] == 1
        inbox = client.tool("conductor_approval_inbox")[1]["approvals"]
        assert any(a["approval_id"] == pending["approval_id"] and a["fingerprint"] == pending["fingerprint"] and a["status"] == "pending" for a in inbox)
        assert state_file.read_bytes() == original and len(gateway.ledger.list_attempts(native["task_id"])) == 1
        assert client.tool("conductor_connect", {"project_path": str(project.parent), "session_id": "another"})[1]["error"] == "binding_mismatch"
    finally:
        client.close()


def test_restart_loads_new_code_and_generic_call_uses_fresh_schema(tmp_path):
    import shutil
    source = tmp_path / "installed"
    shutil.copytree(Path(__file__).resolve().parents[1] / "conductor", source / "conductor", ignore=shutil.ignore_patterns("__pycache__"))
    project = tmp_path / "project"; project.mkdir()
    client, _ = _restart_client(project, source=source)
    try:
        initial_tools = client.request("tools/list")["result"]["tools"]
        assert "conductor_probe_after_restart" not in {t["name"] for t in initial_tools}
        module = source / "conductor/mcp_server.py"
        text = module.read_text(encoding="utf-8")
        text = text.replace("TOOLS = [*RUNTIME_TOOLS,", 'TOOLS = [*RUNTIME_TOOLS, ("conductor_probe_after_restart", "fixture", {"value": {"type": "string"}}, ["value"]),')
        text = text.replace('"conductor_connect": self._connect,', '"conductor_probe_after_restart": lambda args: {"fresh": args["value"]}, "conductor_connect": self._connect,')
        module.write_text(text, encoding="utf-8")
        result, _ = client.tool("conductor_restart", {"request_id": "load-new-code"}); assert not result["isError"]
        tools = client.tool("conductor_runtime_tools")[1]["tools"]
        assert "conductor_probe_after_restart" in {t["name"] for t in tools}
        assert client.tool("conductor_runtime_call", {"name": "conductor_probe_after_restart", "arguments": {"value": "loaded"}})[1] == {"fresh": "loaded"}
        result, _ = client.tool("conductor_runtime_call", {"name": "conductor_probe_after_restart", "arguments": {}})
        assert result["isError"]
        result, _ = client.tool("conductor_runtime_call", {"name": "conductor_runtime_call", "arguments": {}})
        assert result["isError"]
    finally:
        client.close()


def test_project_restart_signal_restarts_bound_clients_only(tmp_path):
    import time
    from conductor.runtime import request_project_restart
    projects = [tmp_path / "a", tmp_path / "b"]
    for project in projects: project.mkdir()
    clients = []
    try:
        for index, project in enumerate((projects[0], projects[0], projects[1])):
            clients.append(_restart_client(project, session=f"parent-{index}")[0])
        before = [c.tool("conductor_describe")[1]["runtime"] for c in clients]
        signal = request_project_restart(projects[0], "desktop-click")
        assert request_project_restart(projects[0], "desktop-click") == signal
        end = time.monotonic() + 8
        while time.monotonic() < end:
            after = [c.tool("conductor_describe")[1]["runtime"] for c in clients]
            if all(v["generation"] == signal["generation"] for v in after[:2]): break
            time.sleep(0.1)
        assert all(after[i]["worker_pid"] != before[i]["worker_pid"] for i in (0, 1))
        assert after[2]["worker_pid"] == before[2]["worker_pid"]
        assert all(after[i]["supervisor_pid"] == before[i]["supervisor_pid"] for i in range(3))
    finally:
        for client in clients: client.close()


def test_project_restart_interleaved_and_concurrent_replay(project):
    from concurrent.futures import ThreadPoolExecutor
    from conductor.runtime import request_project_restart
    from conductor.errors import ConductorError
    first = request_project_restart(project, "first")
    latest = request_project_restart(project, "second")
    path = project / ".conductor/runtime-restart.json"
    before = path.read_bytes()
    assert request_project_restart(project, "first") == first
    assert path.read_bytes() == before and json.loads(before) == latest
    def request(_):
        try:
            return request_project_restart(project, "concurrent")
        except ConductorError as exc:
            assert exc.code == "effect_unknown"  # Existing cross-connection policy: never replay in flight.
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, range(2)))
    final = json.loads(path.read_bytes())
    assert any(result == final for result in results)
    assert all(result is None or result == final for result in results)
    assert request_project_restart(project, "concurrent") == final


def test_restart_recovers_from_failed_startup_and_dead_worker_without_replaying(project):
    import os
    import signal
    client, binding = _restart_client(project)
    try:
        client.tool("conductor_plan_apply", {"request_id": "plan", "plan_revision": "v1", **chain_plan()})
        config = project / ".conductor/config.toml"; original = config.read_bytes()
        config.write_text('invalid = [', encoding="utf-8")
        result, error = client.tool("conductor_restart", {"request_id": "bad-start"})
        assert result["isError"] and error["error"] == "restart_failed"
        config.write_bytes(original)
        assert not client.tool("conductor_restart", {"request_id": "retry-start"})[0]["isError"]
        pid = client.tool("conductor_describe")[1]["runtime"]["worker_pid"]
        os.kill(pid, signal.SIGTERM)
        result, error = client.tool("conductor_status")
        assert result["isError"] and error["error"] == "worker_unavailable"
        from conductor.config import patch_config
        patch_config(config, {"codex_default_model": "new-after-exit"})
        assert not client.tool("conductor_restart", {"request_id": "after-crash"})[0]["isError"]
        assert client.tool("conductor_describe")[1]["codex_route"]["default_model"] == "new-after-exit"
        graph = client.tool("conductor_graph_get")[1]
        assert len(graph["tasks"]) == 3 and graph["ready"] == ["t1"]
        import sqlite3
        with sqlite3.connect(project / ".conductor/ledger.db") as db:
            assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0
    finally:
        client.close()


def test_restart_and_runtime_forwarding_keep_read_only_access(project):
    proc = subprocess.Popen([sys.executable, "-m", "conductor.mcp_server", "--project", str(project),
        "--owner", "reader", "--session-id", "reader", "--access", "project_read_only"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=os_env())
    client = McpClient(proc)
    try:
        client.request("initialize"); client.tool("conductor_connect")
        malformed = client.request("tools/call", {"name": ["invalid"]})
        assert malformed["result"]["isError"]
        assert client.request("ping")["result"] == {}
        assert not client.tool("conductor_restart", {"request_id": "reader-restart"})[0]["isError"]
        result, error = client.tool("conductor_runtime_call", {"name": "conductor_plan_apply",
            "arguments": {"request_id": "reader-plan", "plan_revision": "v1", **chain_plan()}})
        assert result["isError"] and error["error"] == "access_denied"
        assert client.tool("conductor_describe")[1]["brain"]["access"] == "project_read_only"
    finally:
        client.close()


def test_config_reload_keeps_identity_and_failed_task_does_not_block_route(gateway, backend):
    from tests.conftest import requirement, task
    server = ConductorMcp(gateway)
    brain = gateway.context
    path = gateway.ledger.root / "config.toml"
    with path.open("a", encoding="utf-8") as stream:
        stream.write('\nworkspace_mode = "shared"\nmax_active_workers = 1\n')
    assert server.call("conductor_describe", {})["isError"] is False
    assert gateway.describe()["configuration"]["stale"]
    gateway.plan_apply("p", "v1", [requirement()], [task("a", "a", ["req-1"])], [])
    result = server.call("conductor_dispatch", {"request_id": "stale", "task_id": "a"})
    assert json.loads(result["content"][0]["text"])["error"] == "config_stale"
    assert gateway.ledger.latest_attempt("a") is None
    assert not server.call("conductor_config_reload", {})["isError"]
    assert gateway.context == brain and gateway.workspaces.mode == "shared"
    backend.producer = None
    gateway.dispatch("d", "a")
    old = path.read_bytes()
    denied = server.call("conductor_dsh_configure", {"session_id": "parent", "provider": "p", "model": "changed"})
    assert json.loads(denied["content"][0]["text"])["error"] == "project_busy"
    assert path.read_bytes() == old
    backend.workers[next(iter(backend.workers))]["status"] = "failed"
    assert gateway.status("a")["tasks"][0]["status"] == "failed"
    configured = server.call("conductor_dsh_configure", {"session_id": "parent", "provider": "p", "model": "changed", "reasoning_effort": None})
    assert not configured["isError"]
    assert gateway.config.dsh_model == "changed" and gateway.config.dsh_reasoning_effort is None
    assert not gateway.describe()["configuration"]["stale"]
    assert len(gateway.ledger.list_attempts("a")) == 1
