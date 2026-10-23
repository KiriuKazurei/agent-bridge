"""Loopback HTTP read interface; uses the shared ledger and no external Agent."""
import json
import threading
from urllib.request import Request, build_opener, ProxyHandler

urlopen = build_opener(ProxyHandler({})).open
from urllib.error import HTTPError

import pytest

from conductor.panel import create_server
from tests.conftest import chain_plan, pending_native_approval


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
