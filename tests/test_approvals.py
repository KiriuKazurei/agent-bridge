"""Approval contract, ownership, expiry and multi-entry races; native actions are mocked."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conductor.approvals import ApprovalBroker
from conductor.errors import ConductorError
from conductor.mcp_server import ConductorMcp
from tests.conftest import pending_native_approval, make_gateway


def test_request_immutability_native_binding_and_no_grant_without_human(gateway):
    request = pending_native_approval(gateway)
    with pytest.raises(ConductorError, match="原生会话"):
        gateway.approvals.submit({**request, "native_session_id": "wrong-session"})
    item = gateway.approvals.submit(request)
    assert item["parent"]["session_id"] == gateway.context.session_id
    assert item == gateway.approvals.submit(request)
    assert item["decision"] is None
    with pytest.raises(ConductorError, match="相同 ID"):
        gateway.approvals.submit({**request, "action": {**request["action"], "command": "different"}})
    with pytest.raises(ConductorError, match="重复提交"):
        gateway.approvals.submit({**request, "approval_id": "another-id"})
    with pytest.raises(ConductorError, match="单次允许"):
        gateway.approvals.acknowledge(item["approval_id"], item["fingerprint"], "allowed-once")
    assert gateway.approvals.get(item["approval_id"])["status"] == "pending"


def test_parent_chat_wait_and_owner_scoped_explicit_reply(gateway, monkeypatch):
    item = gateway.approvals.submit(pending_native_approval(gateway))
    monkeypatch.setattr(gateway, "_sync", lambda task: task)
    result = gateway.wait(["t1"], 0)
    assert result["attention_required"] and not result["resubmit"]
    assert result["approvals"][0]["approval_id"] == item["approval_id"]
    other = make_gateway(gateway.context.project_path, owner="other", session_id="other")
    try:
        assert other.approvals.list(parent_brain_id=other.context.brain_id) == []
        denied = ConductorMcp(other).call("conductor_approval_decide", {"approval_id": item["approval_id"],
            "fingerprint": item["fingerprint"], "outcome": "rejected", "user_reply": "拒绝本次操作"})
        assert denied["isError"]
    finally:
        other.ledger.close()
    mcp = ConductorMcp(gateway)
    args = {"approval_id": item["approval_id"], "fingerprint": item["fingerprint"], "outcome": "allowed-once", "user_reply": " "}
    assert mcp.call("conductor_approval_decide", args)["isError"]
    result = mcp.call("conductor_approval_decide", {**args, "user_reply": "允许这次 Get-Date"})
    decided = json.loads(result["content"][0]["text"])
    assert not result["isError"] and decided["status"] == "decided" and decided["native_ack"] is None
    resolved = gateway.approvals.acknowledge(item["approval_id"], item["fingerprint"], "allowed-once")
    assert resolved["status"] == "resolved"
    assert resolved == gateway.approvals.acknowledge(item["approval_id"], item["fingerprint"], "allowed-once")
    with pytest.raises(ConductorError):
        gateway.approvals.acknowledge(item["approval_id"], item["fingerprint"], "rejected")


@pytest.mark.parametrize("cause", ["cancelling", "expire"])
def test_expiry_cancel_and_persistence(gateway, monkeypatch, cause):
    request = pending_native_approval(gateway)
    item = gateway.approvals.submit(request)
    assert ApprovalBroker(gateway).get(item["approval_id"])["fingerprint"] == item["fingerprint"]
    if cause == "cancelling":
        gateway.ledger.set_task_status("t1", "cancelling")
    else:
        monkeypatch.setattr("conductor.approvals.time.time", lambda: request["expires_at"] + 1)
    assert gateway.approvals.get(item["approval_id"])["status"] == ("cancelled" if cause == "cancelling" else "expired")
    with pytest.raises(ConductorError):
        gateway.approvals.decide(item["approval_id"], item["fingerprint"], "allowed-once", actor={"kind": "test"})


def test_two_connections_cannot_decide_different_outcomes(gateway):
    item = gateway.approvals.submit(pending_native_approval(gateway))
    second = make_gateway(gateway.context.project_path, owner="observer", session_id="observer")
    def decide(broker, outcome):
        try:
            return broker.decide(item["approval_id"], item["fingerprint"], outcome, actor={"kind": "test"})["decision"]["outcome"]
        except ConductorError:
            return "conflict"
    try:
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(decide, gateway.approvals, "allowed-once"), pool.submit(decide, second.approvals, "rejected")]
            results = [future.result() for future in futures]
        assert results.count("conflict") == 1
    finally:
        second.ledger.close()
