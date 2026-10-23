import io
import json

from conductor.mcp_server import ConductorMcp, read_message, tool_specs

from tests.conftest import McpClient, chain_plan, mcp_process


def test_content_length_and_ping_frame():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
    raw = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    class Stream:
        buffer = io.BytesIO(raw)

    message = read_message(Stream())
    assert message["method"] == "ping"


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
