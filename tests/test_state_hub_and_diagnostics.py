"""Tests for StateHub, diagnostics collection, and panel ETag/SSE/diagnostics routes."""

from __future__ import annotations

import json
import threading
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from conductor.diagnostics import collect_diagnostics
from conductor.panel import create_server
from conductor.state_hub import StateHub, state_fingerprint

urlopen = build_opener(ProxyHandler({})).open


def test_state_hub_fingerprint_and_version_bump():
    hub = StateHub()
    payload = {
        "graph": {"tasks": [{"task_id": "t1", "status": "ready"}], "edges": [], "requirements": []},
        "approvals": [],
        "dsh": {"provider": "magpie"},
        "connections": {"checked_at": 100.0, "agents": [{"id": "dsh:desktop", "status": "offline", "sessions": []}]},
    }
    v1, changed1 = hub.observe_payload(payload)
    assert changed1 is True
    assert v1 > 1

    # Volatile checked_at changes must not bump version.
    payload_same = {**payload, "connections": {**payload["connections"], "checked_at": 200.0}}
    v2, changed2 = hub.observe_payload(payload_same)
    assert changed2 is False
    assert v2 == v1
    assert state_fingerprint(payload) == state_fingerprint(payload_same)

    # Actual task status change must bump version.
    payload_next = {
        **payload,
        "graph": {"tasks": [{"task_id": "t1", "status": "running"}], "edges": [], "requirements": []},
    }
    v3, changed3 = hub.observe_payload(payload_next)
    assert changed3 is True
    assert v3 == v1 + 1

    # A route receipt can change while the task list has the same summary.
    payload_routed = {**payload_next, "workbench": {"routing": {"attempts": [{"dispatch_state": "delivered"}]}}}
    v4, changed4 = hub.observe_payload(payload_routed)
    assert changed4 is True and v4 == v3 + 1

    # wait_for_change returns immediately when since_version is behind.
    latest, evt = hub.wait_for_change(v1, timeout=0.1)
    assert latest == v4 and evt is not None and evt["type"] == "state_changed"
    progress = {"tasks": [{"task_id": "t1", "live_progress": {"native_tool_calls": 1}}]}
    advanced = {**payload_routed, "workbench": {**payload_routed["workbench"], **progress}}
    v5, changed = hub.observe_payload(advanced)
    assert changed and v5 == v4 + 1


def test_collect_diagnostics_redacts_tokens(gateway):
    gw = gateway
    (gw.ledger.root / "approval-bridge.json").write_text(
        json.dumps({"version": 1, "pid": 12345, "url": "http://127.0.0.1:9999", "token": "super-secret-token"}),
        encoding="utf-8",
    )
    diag = collect_diagnostics(gw)
    serialized = json.dumps(diag, ensure_ascii=False)
    assert "super-secret-token" not in serialized
    assert diag["discovery"]["approval_bridge"]["present"] is True
    assert diag["discovery"]["approval_bridge"]["pid"] == 12345
    assert any(c["id"] == "python" and c["status"] == "ok" for c in diag["checks"])
    assert any(c["id"] == "ledger" for c in diag["checks"])


def test_panel_state_etag_since_version_sse_and_diagnostics(gateway):
    gw = gateway
    server, token, _ = create_server(gw, port=0, desktop=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with urlopen(Request(f"{base}/api/state", headers=headers)) as resp:
            assert resp.status == 200
            etag = resp.headers.get("ETag")
            body = json.loads(resp.read().decode("utf-8"))
        assert etag and body["state_version"] >= 2

        # Matching If-None-Match yields 304 Not Modified.
        try:
            urlopen(Request(f"{base}/api/state", headers={**headers, "If-None-Match": etag}))
            raise AssertionError("expected 304")
        except HTTPError as err:
            assert err.code == 304

        # Matching since_version keeps connection observations fresh without repeating the workbench.
        with urlopen(Request(f"{base}/api/state?since_version={body['state_version']}", headers=headers)) as resp:
            short = json.loads(resp.read().decode("utf-8"))
        assert short["unchanged"] is True
        assert short["state_version"] == body["state_version"]
        assert short["connections"]["checked_at"] >= body["connections"]["checked_at"]
        assert "workbench" not in short

        # SSE ready event works with once=1.
        with urlopen(Request(f"{base}/api/events?once=1&token={token}")) as resp:
            assert "text/event-stream" in (resp.headers.get("Content-Type") or "")
            sse_text = resp.read().decode("utf-8")
        assert "event: ready" in sse_text
        assert f'"state_version": {body["state_version"]}' in sse_text

        # Diagnostics endpoint returns structured checks.
        with urlopen(Request(f"{base}/api/diagnostics", headers=headers)) as resp:
            diag = json.loads(resp.read().decode("utf-8"))
        assert diag["checks"] and diag["project"]["path"] == str(gw.context.project_path)
    finally:
        server.state_hub.close()
        server.shutdown()
        server.server_close()
