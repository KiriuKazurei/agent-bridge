import io
import json

from conductor.mcp_server import ConductorMcp, read_message

from tests.conftest import McpClient, chain_plan, mcp_process


def test_content_length_and_ping_frame():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
    raw = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    class Stream:
        buffer = io.BytesIO(raw)

    message = read_message(Stream())
    assert message["method"] == "ping"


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
        described, body = client.tool("conductor_describe")
        assert described["isError"] is False
        assert body["connected"] is False
        _result, connected = client.tool("conductor_connect")
        assert connected["connected"] is True
        assert "token" not in connected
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
