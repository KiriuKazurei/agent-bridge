"""Local bridge control plane: registration, durable events, commands, limits.

Every test talks HTTP to a real loopback server, exactly like the DSH plugin
does, so the route wiring, auth roles and body limits are all exercised. The
last test goes one step further and drives the real `src/control.js` client
against that server in a separate Node process: the cross-language contract is
the part neither side can prove on its own.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

import pytest

from conductor.bridge_control import BridgeControl
from conductor.panel import create_server

urlopen = build_opener(ProxyHandler({})).open
ROOT = Path(__file__).resolve().parents[1]


class Bridge:
    def __init__(self, gateway):
        self.gateway = gateway
        self.server, self.read_token, _ = create_server(gateway, desktop=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.plugin_token = self.server.plugin_token
        self.human_token = self.server.human_token

    def close(self):
        if getattr(self, "closed", False):
            return
        self.closed = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def call(self, method, route, token, data=None, headers=None, raw=None):
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        request = Request(self.base + route, data=body, method=method, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json", **(headers or {})})
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    def expect(self, status, method, route, token, **kwargs):
        with pytest.raises(HTTPError) as error:
            self.call(method, route, token, **kwargs)
        assert error.value.code == status, error.value.read()
        return json.loads(error.value.read().decode() or "{}")


@pytest.fixture
def bridge(gateway):
    instance = Bridge(gateway)
    yield instance
    instance.close()


def wait_for_json(path, process, timeout=30):
    """Wait for a complete JSON file, not just its directory entry.

    The Node clients write through a temporary file and rename, but a reader
    that only checks `exists()` can still race an old/partial fixture. Parsing
    until valid makes the cross-process handoff deterministic.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            if process.poll() is not None:
                break
            time.sleep(0.05)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def envelope(gateway, kind, payload, *, instance="plugin-test", connection=None, profile="profile-test"):
    return {"protocol": "conductor-dsh-control", "version": 1,
            "message_id": "message-" + kind, "request_id": None,
            "project_id": gateway.ledger.project_id, "profile_id": profile,
            "plugin_instance_id": instance, "connection_id": connection,
            "sent_at": time.time(), "type": kind, "payload": payload}


def register(bridge, gateway, *, instance="plugin-test", capabilities=None):
    payload = {"plugin": {"name": "conductor-dsh", "version": "0.3.0", "revision": "sha256:test"},
               "dsh": {"version": "test", "profile_id": "profile-test"},
               "supported_versions": [1],
               "capabilities": capabilities if capabilities is not None
               else ["sessions.v1", "models.v1", "execution.mailbox.v1"],
               "mode": "executor", "project_path": str(gateway.context.project_path),
               "owner": {"pid": 1, "process_started_at": 1, "lock_owner": "owner-test"}}
    return bridge.call("POST", "/api/bridge/v1/register", bridge.plugin_token,
                       envelope(gateway, "register", payload, instance=instance))


def batch(bridge, gateway, connection, events, instance="plugin-test"):
    return bridge.call("POST", "/api/bridge/v1/events/batch", bridge.plugin_token,
                       envelope(gateway, "events.batch", {"events": events},
                                instance=instance, connection=connection))


def event(seq, *, kind="plugin.heartbeat", data=None):
    return {"seq": seq, "event_id": f"event-{seq}", "occurred_at": time.time(), "type": kind,
            "entity": None, "data": data if data is not None else {"owner": "owner-test"}}


def test_register_is_idempotent_and_negotiates_control_capability(bridge, gateway):
    first = register(bridge, gateway)
    second = register(bridge, gateway)
    assert first["connection_id"] == second["connection_id"]
    assert first["accepted_version"] == 1
    assert "control.v1" in first["accepted_capabilities"]
    assert first["heartbeat_seconds"] == 2 and first["stale_after_seconds"] == 10
    assert first["server_instance_id"]
    # approvals.v1 is not implemented here, so it must never be accepted.
    assert "approvals.v1" not in first["accepted_capabilities"]


def test_reregister_refreshes_capabilities_without_resetting_event_cursor(bridge, gateway):
    first = register(bridge, gateway, capabilities=["models.v1", "mcp.lifecycle.v1"])
    sent = event(1)
    batch(bridge, gateway, first["connection_id"], [sent])
    updated = register(bridge, gateway, capabilities=["sessions.v1"])
    assert updated["connection_id"] == first["connection_id"]
    assert updated["accepted_capabilities"] == ["sessions.v1", "control.v1"]
    assert batch(bridge, gateway, first["connection_id"], [sent])["ack_seq"] == 1
    restored = BridgeControl(gateway)
    assert restored._health(time.time())["connections"][0]["accepted_capabilities"] == [
        "sessions.v1", "control.v1"]


def test_registered_instance_cannot_change_profile(bridge, gateway):
    register(bridge, gateway)
    request = envelope(gateway, "register", {
        "supported_versions": [1], "mode": "executor", "capabilities": []}, profile="other-profile")
    refused = bridge.expect(403, "POST", "/api/bridge/v1/register", bridge.plugin_token, data=request)
    assert refused["error"]["code"] == "not_owner"


@pytest.mark.parametrize("kind", ["catalog.refresh", "mcp.ensure", "mcp.reconnect", "runtime.restart"])
def test_management_requires_negotiated_capability(bridge, gateway, kind):
    connection = register(bridge, gateway, capabilities=[])["connection_id"]
    request = {"request_id": "req-unsupported", "type": kind,
               "target": {"host": "dsh", "connection_key": connection}, "parameters": {}}
    for _ in range(2):
        refused = bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                                data=envelope(gateway, "operation.request", request))
        assert refused["error"]["code"] == "capability_unavailable"
    queued = bridge.call("GET", f"/api/bridge/v1/commands?connection_id={connection}", bridge.plugin_token)
    assert queued["commands"] == []
    register(bridge, gateway, capabilities=["models.v1", "mcp.lifecycle.v1"])
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", {**request, "request_id": "req-supported"}))
    queued = bridge.call("GET", f"/api/bridge/v1/commands?connection_id={connection}", bridge.plugin_token)
    assert [item["command_id"] for item in queued["commands"]] == [accepted["command_id"]]


def test_explicit_connection_does_not_override_profile_target(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    request = {"request_id": "req-wrong-profile", "type": "mcp.status",
               "target": {"host": "dsh", "profile_id": "another-profile", "connection_key": connection},
               "parameters": {}}
    bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                  data=envelope(gateway, "operation.request", request))


@pytest.mark.parametrize("bad_tail, status", [
    ({"seq": 2, "event_id": "bad", "type": "plugin.heartbeat", "data": None}, 400),
    ({"seq": 1, "event_id": "conflict", "type": "plugin.heartbeat", "data": {}}, 409),
])
def test_rejected_event_batch_does_not_publish_partial_facts(bridge, gateway, bad_tail, status):
    connection = register(bridge, gateway)["connection_id"]
    first = event(1, kind="mcp.state_changed", data={"state": "ready", "tool_count": 7})
    refused = bridge.expect(status, "POST", "/api/bridge/v1/events/batch", bridge.plugin_token,
                            data=envelope(gateway, "events.batch", {"events": [first, bad_tail]},
                                          connection=connection))
    assert refused["ok"] is False
    assert bridge.call("GET", "/api/bridge/v1/mcp", bridge.read_token)["connections"] == []
    # A corrected retry at the same seq must not conflict with rejected facts.
    corrected = event(1, kind="mcp.state_changed", data={"state": "stopped", "tool_count": 0})
    assert batch(bridge, gateway, connection, [corrected])["ack_seq"] == 1


def test_profile_target_ignores_stale_activations_but_keeps_live_ambiguity(bridge, gateway):
    old = register(bridge, gateway, instance="plugin-old")["connection_id"]
    control = bridge.server.bridge
    control.clock = lambda: time.time() + 30
    current = register(bridge, gateway, instance="plugin-current")["connection_id"]
    request = {"request_id": "req-current-profile", "type": "mcp.status",
               "target": {"host": "dsh", "profile_id": "profile-test"}, "parameters": {}}
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", request))
    assert accepted["connection_id"] == current and current != old
    register(bridge, gateway, instance="plugin-another-live")
    refused = bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                            data=envelope(gateway, "operation.request", {
                                **request, "request_id": "req-ambiguous-profile"}))
    assert refused["ok"] is False


def test_plugin_token_cannot_reach_human_management_routes(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    operation = {"request_id": "req-1", "type": "mcp.status",
                 "target": {"host": "dsh"}, "expected_revision": None, "parameters": {}}
    refused = bridge.expect(403, "POST", "/api/bridge/v1/operations", bridge.plugin_token,
                            data=envelope(gateway, "operation.request", operation))
    assert refused["error"]["code"] == "not_owner"
    route = {"scope": "project_future_attempts", "parent_session_id": "session-a",
             "provider": "p", "model": "m"}
    bridge.expect(403, "POST", "/api/bridge/v1/routes", bridge.plugin_token,
                  data=envelope(gateway, "route.save", route))
    # The same call with the human token gets past authorization and is
    # accepted for the one online instance...
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", {
                               **operation, "request_id": "req-2",
                               "target": {"host": "dsh", "connection_key": connection}}))
    assert accepted["status"] == "accepted" and accepted["command_id"]
    # ...while an unknown target is refused with the real reason instead of
    # being silently routed to whichever instance happens to be online.
    offline = bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                            data=envelope(gateway, "operation.request", {
                                **operation, "request_id": "req-3",
                                "target": {"host": "dsh", "profile_id": "profile-missing"}}))
    assert offline["error"]["code"] == "plugin_offline"


def test_cross_origin_and_missing_token_are_refused(bridge, gateway):
    register(bridge, gateway)
    body = envelope(gateway, "operation.request",
                    {"request_id": "req-1", "type": "mcp.status", "target": {"host": "dsh"},
                     "expected_revision": None, "parameters": {}})
    bridge.expect(403, "POST", "/api/bridge/v1/operations", bridge.human_token,
                  data=body, headers={"Origin": "http://evil.example"})
    bridge.expect(401, "GET", "/api/bridge/v1/health", "")
    bridge.expect(401, "POST", "/api/bridge/v1/register", "", data=body)


def test_oversized_body_is_refused_before_it_is_read(bridge, gateway):
    payload = bridge.expect(413, "POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                            raw=b"{}", headers={"Content-Length": str(2 * 1024 * 1024)})
    assert payload["error"]["details"]["limit"] == 1024 * 1024
    # Ordinary control bodies keep the 64 KiB ceiling.
    payload = bridge.expect(413, "POST", "/api/bridge/v1/register", bridge.plugin_token,
                            raw=b"{}", headers={"Content-Length": str(200 * 1024)})
    assert payload["error"]["details"]["limit"] == 64 * 1024


def test_events_are_acknowledged_contiguously_and_gaps_are_reported(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    assert batch(bridge, gateway, connection, [event(1), event(2)])["ack_seq"] == 2
    gap = batch(bridge, gateway, connection, [event(4)])
    assert gap["ack_seq"] == 2 and gap["gap_from"] == 3 and gap["received"] == 0
    # The same sequence number with different content is a conflict, not a silent overwrite.
    assert bridge.expect(409, "POST", "/api/bridge/v1/events/batch", bridge.plugin_token,
                         data=envelope(gateway, "events.batch",
                                       {"events": [event(2, data={"owner": "someone-else"})]},
                                       connection=connection))["error"]["code"] == "event_conflict"
    # The missing segment is still accepted once it arrives, in order.
    assert batch(bridge, gateway, connection, [event(3), event(4)])["ack_seq"] == 4


def test_unregistered_instance_cannot_publish(bridge, gateway):
    payload = bridge.expect(403, "POST", "/api/bridge/v1/events/batch", bridge.plugin_token,
                            data=envelope(gateway, "events.batch", {"events": [event(1)]},
                                          instance="plugin-unknown"))
    assert payload["error"]["code"] == "not_owner"


def test_command_long_poll_and_idempotent_receipt(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    operation = {"request_id": "req-status", "type": "mcp.status",
                 "target": {"host": "dsh", "connection_key": connection},
                 "expected_revision": None, "parameters": {}}
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", operation))
    assert accepted["status"] == "accepted" and accepted["command_id"]
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0.2",
                         bridge.plugin_token)
    assert [item["command_id"] for item in polled["commands"]] == [accepted["command_id"]]
    command = polled["commands"][0]
    assert command["type"] == "mcp.status" and command["operation_id"] == accepted["operation_id"]
    receipt = {"command_id": command["command_id"], "operation_id": accepted["operation_id"],
               "status": "succeeded", "observed_revision": "rev-2",
               "result": {"state": "ready", "tool_count": 3}, "error": None}
    first = bridge.call("POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                        bridge.plugin_token, envelope(gateway, "command.result", receipt, connection=connection))
    again = bridge.call("POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                        bridge.plugin_token, envelope(gateway, "command.result", receipt, connection=connection))
    assert first == again
    conflicting = {**receipt, "status": "failed"}
    assert bridge.expect(409, "POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                         bridge.plugin_token,
                         data=envelope(gateway, "command.result", conflicting,
                                       connection=connection))["error"]["code"] == "revision_conflict"
    stored = bridge.call("GET", f"/api/bridge/v1/operations/{accepted['operation_id']}", bridge.read_token)
    assert stored["operation"]["status"] == "succeeded"
    assert stored["operation"]["result"] == {"state": "ready", "tool_count": 3}
    # A command is delivered once and not re-queued after its receipt.
    assert bridge.call("GET",
                       f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0",
                       bridge.plugin_token)["commands"] == []


def test_legacy_plugin_receipt_vocabulary_is_normalized_at_the_boundary(bridge, gateway):
    """An older plugin sends its ledger words (`accepted`, `blocked`).

    The wire contract stays `received/failed`; the server maps the legacy word
    before hashing, so an upgraded plugin retrying the same receipt is not a
    conflict and the operation moves on with its real result.
    """
    connection = register(bridge, gateway)["connection_id"]
    request = {"request_id": "req-legacy-accepted", "type": "mcp.status",
               "target": {"host": "dsh", "connection_key": connection}, "parameters": {}}
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", request))
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0.2",
                         bridge.plugin_token)
    command = polled["commands"][0]
    legacy = {"command_id": command["command_id"], "operation_id": accepted["operation_id"],
              "status": "accepted", "observed_revision": None,
              "result": {"persisted": True}, "error": None}
    first = bridge.call("POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                        bridge.plugin_token,
                        envelope(gateway, "command.result", legacy, connection=connection))
    assert first["status"] == "received"
    # The same receipt replayed in the canonical vocabulary is one request.
    again = bridge.call("POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                        bridge.plugin_token,
                        envelope(gateway, "command.result", {**legacy, "status": "received"},
                                 connection=connection))
    assert again == first
    stored = bridge.call("GET", f"/api/bridge/v1/operations/{accepted['operation_id']}",
                         bridge.read_token)
    assert stored["operation"]["status"] == "accepted"
    assert stored["operation"]["result"] == {"persisted": True}

    blocked_request = {"request_id": "req-legacy-blocked", "type": "mcp.reconnect",
                       "target": {"host": "cursor"}, "parameters": {}}
    blocked = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                          envelope(gateway, "operation.request", blocked_request))
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0.2",
                         bridge.plugin_token)
    command = polled["commands"][0]
    receipt = {"command_id": command["command_id"], "operation_id": blocked["operation_id"],
               "status": "blocked", "observed_revision": None, "result": None,
               "error": {"code": "external_host_action_required", "message": "cursor owns its client"}}
    # A genuinely unknown word is still refused; the alias map is closed.
    unknown = {**receipt, "status": "accepted-ish"}
    refusal = bridge.expect(400, "POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                            bridge.plugin_token,
                            data=envelope(gateway, "command.result", unknown, connection=connection))
    assert refusal["error"]["code"] == "invalid_args"
    response = bridge.call("POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                           bridge.plugin_token,
                           envelope(gateway, "command.result", receipt, connection=connection))
    assert response["status"] == "failed"
    stored = bridge.call("GET", f"/api/bridge/v1/operations/{blocked['operation_id']}",
                         bridge.read_token)
    assert stored["operation"]["status"] == "failed"
    assert stored["operation"]["error"]["code"] == "external_host_action_required"


def test_optional_expected_revision_treats_omitted_and_null_as_one_request(bridge, gateway):
    """The plugin's validator accepts an absent CAS field, so the server must
    never turn an unspecified revision into a different request or a conflict."""
    connection = register(bridge, gateway)["connection_id"]
    omitted = {"request_id": "req-no-revision", "type": "mcp.status",
               "target": {"host": "dsh", "connection_key": connection}, "parameters": {}}
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", omitted))
    assert accepted["status"] == "accepted" and accepted["command_id"]
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0.2",
                         bridge.plugin_token)
    command = polled["commands"][0]
    # Canonical wire form: no null placeholder for a field the caller never set.
    assert "expected_revision" not in command
    # The same logical request spelled with an explicit null replays the first
    # outcome instead of conflicting on the idempotency digest.
    replay = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                         envelope(gateway, "operation.request", {**omitted, "expected_revision": None}))
    assert replay == accepted
    # A non-string revision is still refused: null is absence, not a free pass.
    refused = bridge.expect(400, "POST", "/api/bridge/v1/operations", bridge.human_token,
                            data=envelope(gateway, "operation.request", {
                                "request_id": "req-bad-revision", "type": "mcp.status",
                                "target": {"host": "dsh", "connection_key": connection},
                                "expected_revision": 7, "parameters": {}}))
    assert refused["error"]["code"] == "invalid_args"


def test_snapshots_and_health_expose_only_observed_state(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    gateway.config.dsh_session_id = "session-a"
    health = bridge.call("GET", "/api/bridge/v1/health", bridge.read_token)
    assert health["connections"][0]["state"] == "online"
    assert health["connections"][0]["snapshots"] == {}
    sessions = {"revision": "rev-sessions-1",
                "sessions": [{"session_id": "session-a", "state": "idle", "role": "execution_parent",
                              "bindable": True, "cwd": str(gateway.context.project_path)}]}
    stored = bridge.call("POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                         envelope(gateway, "sessions.snapshot", sessions, connection=connection))
    assert stored["revision"] == "rev-sessions-1"
    listed = bridge.call("GET", "/api/bridge/v1/sessions", bridge.read_token)
    assert listed["revision"] == "rev-sessions-1" and listed["route_ready"] is True
    assert listed["sessions"][0]["session_id"] == "session-a"
    health = bridge.call("GET", "/api/bridge/v1/health", bridge.read_token)
    assert health["connections"][0]["snapshots"]["sessions.snapshot"]["revision"] == "rev-sessions-1"
    # No catalog snapshot yet: the answer says so instead of inventing an empty directory.
    assert bridge.call("GET", "/api/bridge/v1/models", bridge.read_token)["catalog"] is None
    assert bridge.call("GET", "/api/bridge/v1/mcp", bridge.read_token)["connections"] == []


def test_discovery_file_is_plugin_scoped_and_not_clobbered(bridge, gateway):
    published = bridge.server.bridge.publish_discovery("http://127.0.0.1:1")
    assert published["published"] is True
    path = gateway.ledger.root / "bridge-control.json"
    descriptor = json.loads(path.read_text(encoding="utf-8"))
    assert descriptor["api_version"] == "bridge-control/1"
    assert descriptor["plugin_token"] == bridge.plugin_token
    assert descriptor["project_id"] == gateway.ledger.project_id
    assert descriptor["expires_at"] > time.time()
    assert bridge.human_token not in path.read_text(encoding="utf-8")
    other = BridgeControl(gateway, plugin_token="other-token")
    refused = other.publish_discovery("http://127.0.0.1:2")
    assert refused == {"published": False, "reason": "live_instance",
                       "instance_id": bridge.server.bridge.instance_id}
    assert json.loads(path.read_text(encoding="utf-8"))["instance_id"] == bridge.server.bridge.instance_id
    assert bridge.server.bridge.remove_discovery() is True
    assert not path.exists()


def test_failed_operation_replay_keeps_its_http_status(bridge, gateway):
    """`accepted` means persisted only; a replayed refusal stays a refusal."""
    register(bridge, gateway)
    operation = {"request_id": "req-offline", "type": "mcp.status",
                 "target": {"host": "dsh", "profile_id": "profile-missing"},
                 "expected_revision": None, "parameters": {}}
    first = bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                          data=envelope(gateway, "operation.request", operation))
    assert first["error"]["code"] == "plugin_offline"
    again = bridge.expect(503, "POST", "/api/bridge/v1/operations", bridge.human_token,
                         data=envelope(gateway, "operation.request", operation))
    assert again == first
    stored = bridge.call("GET", f"/api/bridge/v1/operations/{first['error']['details']['operation_id']}",
                         bridge.read_token)
    assert stored["operation"]["status"] == "blocked"
    # Same id, different content is a conflict, never a silent new action.
    conflict = bridge.expect(409, "POST", "/api/bridge/v1/operations", bridge.human_token,
                             data=envelope(gateway, "operation.request", {**operation, "type": "mcp.stop"}))
    assert conflict["error"]["code"] == "revision_conflict"


class SteppingClock:
    """A clock that advances through fixed values and then holds the last one."""

    def __init__(self, *values):
        self.values = list(values)
        self.last = values[-1] if values else 0.0

    def __call__(self):
        if self.values:
            self.last = self.values.pop(0)
        return self.last


class ManualClock:
    """A clock the test moves explicitly, without consuming values per call."""

    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


def test_sessions_snapshot_must_be_renewed_before_the_ttl_expires(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    gateway.config.dsh_session_id = "session-a"
    clock = ManualClock(1000.0)
    bridge.server.bridge.clock = clock
    sessions = {"revision": "rev-sessions-renewed",
                "sessions": [{"session_id": "session-a", "state": "idle", "role": "execution_parent",
                              "bindable": True, "cwd": str(gateway.context.project_path)}]}
    bridge.call("POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                envelope(gateway, "sessions.snapshot", sessions, connection=connection))
    fresh = bridge.call("GET", "/api/bridge/v1/sessions", bridge.read_token)
    assert fresh["stale"] is False and fresh["route_ready"] is True
    clock.value = 1011.0
    expired = bridge.call("GET", "/api/bridge/v1/sessions", bridge.read_token)
    assert expired["stale"] is True and expired["route_ready"] is False
    # Republishing the same revision is an explicit freshness confirmation: the
    # server renews stored_at without inventing a new revision.
    bridge.call("POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                envelope(gateway, "sessions.snapshot", sessions, connection=connection))
    renewed = bridge.call("GET", "/api/bridge/v1/sessions", bridge.read_token)
    assert renewed["revision"] == "rev-sessions-renewed"
    assert renewed["stored_at"] == 1011.0
    assert renewed["stale"] is False and renewed["route_ready"] is True


def test_catalog_snapshot_same_revision_refreshes_expiry(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    clock = ManualClock(1000.0)
    bridge.server.bridge.clock = clock
    first = {"catalog_revision": "sha256:catalog-same-revision", "generated_at": 1000.0,
             "expires_at": 1010.0, "complete": True, "providers": []}
    bridge.call("POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                envelope(gateway, "catalog.snapshot", first, connection=connection))
    assert bridge.call("GET", "/api/bridge/v1/models", bridge.read_token)["stale"] is False
    clock.value = 1011.0
    assert bridge.call("GET", "/api/bridge/v1/models", bridge.read_token)["stale"] is True
    second = {**first, "generated_at": 1011.0, "expires_at": 1300.0}
    bridge.call("POST", "/api/bridge/v1/snapshots", bridge.plugin_token,
                envelope(gateway, "catalog.snapshot", second, connection=connection))
    renewed = bridge.call("GET", "/api/bridge/v1/models", bridge.read_token)
    assert renewed["revision"] == "sha256:catalog-same-revision"
    assert renewed["stored_at"] == 1011.0
    assert renewed["catalog"]["expires_at"] == 1300.0
    assert renewed["stale"] is False


def test_command_long_poll_is_liveness_when_it_returns(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    bridge.server.bridge.clock = SteppingClock(1000.0, 1300.0)
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0",
                         bridge.plugin_token)
    assert polled["commands"] == []
    bridge.server.bridge.clock = SteppingClock(1300.0)
    health = bridge.call("GET", "/api/bridge/v1/health", bridge.read_token)
    row = health["connections"][0]
    # A 300 s gap between arrival and return must not be recorded as liveness
    # from the arrival time; the poll itself is the fresh observation.
    assert row["last_seen"] == 1300.0 and row["last_seen_source"] == "commands"
    assert row["state"] == "online" and row["age_seconds"] == 0.0


def test_command_receipt_cannot_claim_a_different_operation(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                           envelope(gateway, "operation.request", {
                               "request_id": "req-mismatch", "type": "mcp.status",
                               "target": {"host": "dsh", "connection_key": connection},
                               "expected_revision": None, "parameters": {}}))
    polled = bridge.call("GET",
                         f"/api/bridge/v1/commands?connection_id={connection}&after_seq=0&wait_seconds=0.2",
                         bridge.plugin_token)
    command = polled["commands"][0]
    refused = bridge.expect(400, "POST", f"/api/bridge/v1/commands/{command['command_id']}/result",
                            bridge.plugin_token,
                            data=envelope(gateway, "command.result", {
                                "command_id": command["command_id"], "operation_id": "operation-someone-else",
                                "status": "succeeded", "observed_revision": None, "result": {}, "error": None},
                                connection=connection))
    assert refused["error"]["code"] == "invalid_args"
    # The command is still queued for its real owner, not silently consumed.
    assert bridge.call("GET", f"/api/bridge/v1/operations/{accepted['operation_id']}",
                       bridge.read_token)["operation"]["status"] == "accepted"


def test_acknowledged_sequence_survives_a_control_plane_restart(bridge, gateway):
    connection = register(bridge, gateway)["connection_id"]
    assert batch(bridge, gateway, connection, [event(1), event(2)])["ack_seq"] == 2
    restarted = Bridge(gateway)
    try:
        assert restarted.server.bridge.instance_id != bridge.server.bridge.instance_id
        assert batch(restarted, gateway, connection, [event(3)])["ack_seq"] == 3
        again = Bridge(gateway)
        try:
            assert batch(again, gateway, connection, [event(4)])["ack_seq"] == 4
        finally:
            again.close()
    finally:
        restarted.close()


NODE_CLIENT_SCRIPT = """
// The real plugin control client, driven outside the plugin host. It talks to
// the real Conductor control plane over loopback HTTP.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const { ControlClient, sessionsSnapshot } = await import(pathToFileURL(process.env.CONTROL_MODULE).href);
// The plugin's real command loop validates every polled command before running
// it; using the same module here keeps the cross-language contract honest.
const { validateOperation } = await import(
  pathToFileURL(path.join(path.dirname(process.env.CONTROL_MODULE), 'operations.js')).href);
const project = process.env.CONDUCTOR_PROJECT;
const barrier = process.env.CONDUCTOR_BARRIER;
const writeJson = async (file, value) => {
  const temp = `${file}.${process.pid}.tmp`;
  await fs.writeFile(temp, JSON.stringify(value), 'utf8');
  await fs.rename(temp, file);
};
const health = { items: new Map(),
  set(name, status, extra = {}) { this.items.set(name, { status, ...extra }); },
  get(name) { return this.items.get(name) ?? { status: 'unknown' }; } };
const logger = { warn: (...args) => console.error('[warn]', ...args), info: () => {}, debug: () => {} };
const identity = {
  instanceId: 'plugin-node-contract',
  profileId: 'profile-node-contract',
  startedAt: Math.floor(Date.now() / 1000),
  registerPayload: extra => ({
    plugin: { name: 'conductor-dsh', version: '0.3.0', revision: 'sha256:node-contract' },
    dsh: { version: 'node', profile_id: 'profile-node-contract' },
    supported_versions: [1], ...extra,
  }),
};
const client = new ControlClient({ ctx: {}, config: { mode: 'executor' }, identity, health, logger, project });
const result = { handled: [] };
try {
  const connection = await client.register({
    capabilities: ['sessions.v1', 'models.v1', 'execution.mailbox.v1', 'approvals.v1'],
    mode: 'executor',
    owner: { pid: process.pid, process_started_at: identity.startedAt, lock_owner: 'owner-node' },
  });
  result.register = { connection_id: connection.connection_id, accepted_version: connection.accepted_version,
    accepted_capabilities: connection.accepted_capabilities, heartbeat_seconds: connection.heartbeat_seconds,
    server_instance_id: connection.server_instance_id };
  await writeJson(path.join(barrier, 'ready.json'), result.register);
  await client.publishSnapshot('sessions.snapshot', sessionsSnapshot([{
    session_id: 'session-node-parent', native_parent_session_id: null, project_path: project, cwd: project,
    role: 'execution_parent', state: 'idle', bindable: true, blocked_reason: null, active_attempt_ids: [] }]));
  const now = Date.now() / 1000;
  await client.publishSnapshot('catalog.snapshot', { catalog_revision: 'sha256:node-catalog',
    generated_at: now, expires_at: now + 300, complete: true, providers: [] });
  await client.outbox.append({ type: 'plugin.heartbeat', payload: { owner: 'owner-node', active_attempts: [],
    pending_approvals: 0, catalog_revision: 'sha256:node-catalog' } });
  result.flush = await client.flushEvents();
  const deadline = Date.now() + 20000;
  let commands = 0;
  while (commands === 0 && Date.now() < deadline) {
    // `accepted` is the plugin ledger word; the receipt contract is `received`.
    const polled = await client.pollCommands({ waitSeconds: 2, onCommand: async command => {
      // Mirror `commandLoop` in index.js: the control plane's command JSON goes
      // through the same validator the agent tool and panel use.
      const operation = validateOperation({
        request_id: command.operation_id ?? command.command_id, type: command.type,
        target: command.target, expected_revision: command.expected_revision,
        parameters: command.parameters ?? {},
      });
      result.operation_validation = { ok: true, type: operation.type,
        expected_revision: operation.expected_revision };
      result.handled.push({ command_id: command.command_id, type: command.type, operation_id: command.operation_id });
      return { status: 'accepted', operation_id: command.operation_id,
        result: { handled_by: 'node-contract-client' }, error: null };
    } });
    commands += polled.commands ?? 0;
  }
  result.polled_commands = commands;
  result.state = client.state();
  result.health = await client.healthReport();
  result.ok = true;
} catch (error) {
  result.ok = false;
  result.error = { code: error?.code ?? null, message: String(error?.message ?? error) };
}
await writeJson(path.join(barrier, 'result.json'), result);
process.exitCode = result.ok ? 0 : 1;
"""


NODE_RECOVERY_SCRIPT = """
// The real plugin control client against a service that stops and restarts on
// a different loopback port with a rotated plugin token. The client must
// rediscover, re-register, republish snapshots and continue the same durable
// outbox without inventing an ack or dispatching native work.
import { promises as fs } from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';

const { ControlClient, sessionsSnapshot } = await import(pathToFileURL(process.env.CONTROL_MODULE).href);
const project = process.env.CONDUCTOR_PROJECT;
const barrier = process.env.CONDUCTOR_BARRIER;
const sha256 = text => createHash('sha256').update(String(text)).digest('hex');
const writeJson = async (file, value) => {
  const temp = `${file}.${process.pid}.tmp`;
  await fs.writeFile(temp, JSON.stringify(value), 'utf8');
  await fs.rename(temp, file);
};
const health = { items: new Map(),
  set(name, status, extra = {}) { this.items.set(name, { status, ...extra }); },
  get(name) { return this.items.get(name) ?? { status: 'unknown' }; } };
const logger = { warn: (...args) => console.error('[warn]', ...args), info: () => {}, debug: () => {} };
const identity = {
  instanceId: 'plugin-node-recovery',
  profileId: 'profile-node-recovery',
  startedAt: Math.floor(Date.now() / 1000),
  registerPayload: extra => ({
    plugin: { name: 'conductor-dsh', version: '0.3.0', revision: 'sha256:node-recovery' },
    dsh: { version: 'node', profile_id: 'profile-node-recovery' },
    supported_versions: [1], ...extra,
  }),
};
const client = new ControlClient({ ctx: {}, config: { mode: 'executor' }, identity, health, logger, project });
const sessions = () => sessionsSnapshot([{
  session_id: 'session-node-recovery', native_parent_session_id: null, project_path: project, cwd: project,
  role: 'execution_parent', state: 'idle', bindable: true, blocked_reason: null, active_attempt_ids: [] }]);
const catalog = () => {
  const now = Date.now() / 1000;
  return { catalog_revision: 'sha256:node-recovery-catalog', generated_at: now,
    expires_at: now + 300, complete: true, providers: [] };
};
const register = () => client.register({
  capabilities: ['sessions.v1', 'models.v1', 'execution.mailbox.v1'], mode: 'executor',
  owner: { pid: process.pid, process_started_at: identity.startedAt, lock_owner: 'owner-node-recovery' },
});
const result = { ok: false };
try {
  const first = await register();
  result.first_register = { connection_id: first.connection_id, server_instance_id: first.server_instance_id,
    base_url: client.descriptor.base_url, token_sha256: sha256(client.descriptor.plugin_token).slice(0, 12) };
  await client.publishSnapshot('sessions.snapshot', sessions());
  await client.publishSnapshot('catalog.snapshot', catalog());
  await client.outbox.append({ type: 'plugin.heartbeat', payload: {
    owner: 'owner-node-recovery', active_attempts: [], pending_approvals: 0,
    catalog_revision: 'sha256:node-recovery-catalog' } });
  result.first_flush = await client.flushEvents();
  await client.outbox.append({ type: 'plugin.heartbeat', payload: {
    owner: 'owner-node-recovery', active_attempts: [], pending_approvals: 0,
    catalog_revision: 'sha256:node-recovery-catalog' } });
  result.pending_before_restart = client.outbox.pending().length;
  await writeJson(path.join(barrier, 'ready.json'), {
    first_register: result.first_register, first_flush: result.first_flush,
    pending_before_restart: result.pending_before_restart });

  const deadline = Date.now() + 30000;
  for (;;) {
    try { await fs.access(path.join(barrier, 'restart.json')); break; }
    catch {}
    if (Date.now() > deadline) throw new Error('restart barrier timed out');
    await new Promise(resolve => setTimeout(resolve, 50));
  }

  try { await client.flushEvents(); }
  catch (error) {
    result.recovery_error = { code: error?.code ?? null, message: String(error?.message ?? error),
      details: error?.details ?? null };
  }
  result.pending_after_failure = client.outbox.pending().length;
  result.connection_after_failure = client.connection;
  result.reconnect_requested = client.reconnectRequested;
  result.descriptor_after_failure = client.descriptor
    ? { base_url: client.descriptor.base_url, instance_id: client.descriptor.instance_id } : null;

  const second = await register();
  result.second_register = { connection_id: second.connection_id, server_instance_id: second.server_instance_id,
    base_url: client.descriptor.base_url, token_sha256: sha256(client.descriptor.plugin_token).slice(0, 12) };
  await client.publishSnapshot('sessions.snapshot', sessions());
  await client.publishSnapshot('catalog.snapshot', catalog());
  result.second_flush = await client.flushEvents();
  result.state = client.state();
  result.health = await client.healthReport();
  result.ok = true;
} catch (error) {
  result.error = { code: error?.code ?? null, message: String(error?.message ?? error) };
}
await writeJson(path.join(barrier, 'result.json'), result);
process.exitCode = result.ok ? 0 : 1;
"""


def test_real_node_client_recovers_a_restarted_control_plane_on_a_new_port(gateway, tmp_path):
    """A real service restart on a new port and token must be rediscovered."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    gateway.config.dsh_session_id = "session-node-recovery"
    first = Bridge(gateway)
    second = None
    try:
        assert first.server.bridge.publish_discovery(first.base)["published"] is True
        barrier = tmp_path / "recovery-barrier"
        barrier.mkdir()
        script = tmp_path / "recovery-client.mjs"
        script.write_text(NODE_RECOVERY_SCRIPT, encoding="utf-8")
        env = os.environ.copy()
        env.update({"TEMP": str(tmp_path), "TMP": str(tmp_path),
                    "CONTROL_MODULE": str(ROOT / "plugins" / "conductor-dsh" / "src" / "control.js"),
                    "CONDUCTOR_PROJECT": str(gateway.context.project_path),
                    "CONDUCTOR_BARRIER": str(barrier)})
        log = tmp_path / "node-recovery-client.log"
        with log.open("w", encoding="utf-8") as sink:
            process = subprocess.Popen([node, str(script)], cwd=str(ROOT), env=env, stdout=sink, stderr=sink)
            first_ready = wait_for_json(barrier / "ready.json", process)
            assert first_ready is not None, f"the node client never registered: {log.read_text()}"
            assert first_ready["first_flush"]["acked_seq"] == 1
            assert first_ready["pending_before_restart"] == 1
            first_port, first_token = first.server.server_port, first.plugin_token
            first.close()
            assert first.server.bridge.remove_discovery() is True

            second = Bridge(gateway)
            assert second.server.server_port != first_port
            assert second.plugin_token != first_token
            assert second.server.bridge.publish_discovery(second.base)["published"] is True
            (barrier / "restart.json").write_text("{}", encoding="utf-8")
            code = process.wait(timeout=90)
        assert code == 0, log.read_text()
        result = json.loads((barrier / "result.json").read_text(encoding="utf-8"))
        assert result["ok"] is True, result
        assert result["first_register"]["server_instance_id"] != result["second_register"]["server_instance_id"]
        assert result["first_register"]["base_url"] != result["second_register"]["base_url"]
        assert result["first_register"]["token_sha256"] != result["second_register"]["token_sha256"]
        assert result["recovery_error"]["code"] == "control_unavailable"
        assert result["recovery_error"]["details"]["rediscovery"] is True
        assert result["connection_after_failure"] is None
        assert result["descriptor_after_failure"] is None
        assert result["reconnect_requested"] is True
        assert result["pending_after_failure"] == 1
        assert result["second_flush"]["acked_seq"] == 2
        assert result["state"]["registered"] is True and result["state"]["outbox_pending"] == 0
        health = second.call("GET", "/api/bridge/v1/health", second.read_token)
        row = health["connections"][0]
        assert row["state"] == "online"
        assert health["server"]["instance_id"] == second.server.bridge.instance_id
        assert set(row["snapshots"]) == {"sessions.snapshot", "catalog.snapshot"}
        sessions = second.call("GET", "/api/bridge/v1/sessions", second.read_token)
        assert sessions["stale"] is False and sessions["route_ready"] is True
        outbox = json.loads((gateway.ledger.root / "dsh" / "control-outbox.json").read_text(encoding="utf-8"))
        assert outbox["acked_seq"] == 2 and outbox["entries"] == []
    finally:
        first.close()
        if second is not None:
            second.close()


def test_real_node_client_completes_the_control_round_trip(bridge, gateway, tmp_path):
    """The actual `src/control.js` against the actual `/api/bridge/v1` server."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    published = bridge.server.bridge.publish_discovery(bridge.base)
    assert published["published"] is True, published
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    script = tmp_path / "control-client.mjs"
    script.write_text(NODE_CLIENT_SCRIPT, encoding="utf-8")
    env = os.environ.copy()
    env.update({"TEMP": str(tmp_path), "TMP": str(tmp_path),
                "CONTROL_MODULE": str(ROOT / "plugins" / "conductor-dsh" / "src" / "control.js"),
                "CONDUCTOR_PROJECT": str(gateway.context.project_path),
                "CONDUCTOR_BARRIER": str(barrier)})
    log = tmp_path / "node-control-client.log"
    # Files instead of pipes: a piped spawn is refused inside the harness sandbox.
    with log.open("w", encoding="utf-8") as sink:
        process = subprocess.Popen([node, str(script)], cwd=str(ROOT), env=env, stdout=sink, stderr=sink)
        registered = wait_for_json(barrier / "ready.json", process)
        assert registered is not None, f"the node client never registered: {log.read_text()}"
        accepted = bridge.call("POST", "/api/bridge/v1/operations", bridge.human_token,
                               envelope(gateway, "operation.request", {
                                   "request_id": "req-node-1", "type": "mcp.status",
                                   "target": {"host": "dsh", "connection_key": registered["connection_id"]},
                                   "parameters": {}}))
        assert accepted["status"] == "accepted" and accepted["command_id"]
        code = process.wait(timeout=90)
    assert code == 0, log.read_text()
    result = json.loads((barrier / "result.json").read_text(encoding="utf-8"))
    assert result["ok"] is True, result
    # The real plugin validator accepted the real server's command with no
    # revision observed: this is the exact path that once returned invalid_args.
    assert result["operation_validation"] == {"ok": True, "type": "mcp.status",
                                              "expected_revision": None}
    assert result["register"]["accepted_version"] == 1
    assert "control.v1" in result["register"]["accepted_capabilities"]
    assert "approvals.v1" not in result["register"]["accepted_capabilities"]
    assert result["flush"]["acked_seq"] == 1
    assert result["polled_commands"] == 1
    assert result["state"]["registered"] is True and result["state"]["outbox_pending"] == 0
    row = result["health"]["connections"][0]
    assert row["plugin_instance_id"] == "plugin-node-contract" and row["state"] == "online"
    assert set(row["snapshots"]) == {"sessions.snapshot", "catalog.snapshot"}
    assert row["heartbeat"]["owner"] == "owner-node"
    stored = bridge.call("GET", f"/api/bridge/v1/operations/{accepted['operation_id']}", bridge.read_token)
    # The receipt landed with the contract vocabulary, so the operation moved on.
    assert stored["operation"]["status"] == "accepted"
    assert stored["operation"]["result"] == {"handled_by": "node-contract-client"}
    listed = bridge.call("GET", "/api/bridge/v1/sessions", bridge.read_token)
    assert [item["session_id"] for item in listed["sessions"]] == ["session-node-parent"]
    outbox = json.loads((gateway.ledger.root / "dsh" / "control-outbox.json").read_text(encoding="utf-8"))
    assert outbox["acked_seq"] == 1 and outbox["entries"] == []
