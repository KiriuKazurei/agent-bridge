"""Tests for bidirectional Antigravity <-> Cursor bridging and unified MCP management."""
from __future__ import annotations

import json
import time
from pathlib import Path

from conductor.adapters.herdr import MemoryHerdrBackend
from conductor.connections import connection_snapshot
from conductor.context import BrainContext
from conductor.gateway import build_gateway
from conductor.mcp_manager import SUPPORTED_MCP_HOSTS, install_mcp_host, mcp_status, probe_mcp_server, uninstall_mcp_host
from conductor.mcp_reload import reload_registered_mcp
from conductor.mcp_server import ConductorMcp
from conductor.media import sha256_file

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 32


def _wait_for_status(gateway, task_id: str, expected: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = gateway.status(task_id)["tasks"][0]
        if last["status"] == expected:
            return last
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} stayed in {last['status'] if last else None}, expected {expected}")


def test_antigravity_dispatches_image_task_to_cursor_and_accepts(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()

    def fake_cursor_runner(handle, prompt: str, model: str) -> dict:
        assert model == "grok-4.6"
        media_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        img = media_dir / "hero.png"
        img.write_bytes(PNG_BYTES)
        delivery_path = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "delivery.json"
        delivery = {
            "task_id": "T-IMG-1",
            "attempt_id": handle.name,
            "summary": "Generated hero banner with Grok",
            "files": [str(img)],
            "diff_stat": "",
            "commands": [],
            "checklist": [{"item": "PNG hero banner generated", "ok": True}],
            "artifacts": [
                {
                    "artifact_id": "hero-1",
                    "kind": "image",
                    "path": str(img),
                    "mime_type": "image/png",
                    "size_bytes": len(PNG_BYTES),
                    "sha256": sha256_file(img),
                    "width": 1024,
                    "height": 576,
                    "model_used": "grok-4.6",
                }
            ],
        }
        delivery_path.write_text(json.dumps(delivery), encoding="utf-8")
        return {"exit_code": 0, "stdout": "ok", "stderr": ""}

    ctx = BrainContext.create(project, host="antigravity", owner="agy-main", session_id="agy-sess-1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend(), cursor_runner=fake_cursor_runner)
    gw.connect()

    gw.plan_apply(
        "req-plan-1",
        "rev-1",
        [{"requirement_id": "R1", "title": "Hero Art", "description": "Generate banner", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-IMG-1",
                "title": "Generate hero image",
                "description": "Use Grok in Cursor to generate a 16:9 hero PNG",
                "scope": "media only",
                "acceptance_criteria": ["Output valid PNG hero banner"],
                "requirement_ids": ["R1"],
                "executor": "cursor:model=grok-4.6",
                "reviewer": "antigravity:default",
                "task_type": "media",
                "media_spec": {"output_kinds": ["image"], "aspect_ratio": "16:9", "format": "png", "count": 1},
            }
        ],
        [],
    )

    dispatched = gw.dispatch("req-disp-1", "T-IMG-1")
    assert dispatched["status"] == "running"
    assert dispatched["executor"] == "cursor:model=grok-4.6"

    completed = _wait_for_status(gw, "T-IMG-1", "completed")
    assert completed["task_type"] == "media"

    delivery_resp = gw.delivery_get("T-IMG-1")
    art = delivery_resp["delivery"]["artifacts"][0]
    assert art["kind"] == "image"
    assert art["model_used"] == "grok-4.6"

    review = gw.review_start("req-rev-1", "T-IMG-1")
    assert review["status"] == "in_review"
    assert "## artifacts" in review["brief"]

    accepted = gw.review_submit(
        "req-sub-1",
        "T-IMG-1",
        "accept",
        [{"kind": "artifact", "path": art["path"], "sha256": art["sha256"], "mime_type": "image/png"}],
        [],
    )
    assert accepted["status"] == "accepted"


def test_cursor_dispatches_task_to_antigravity_cli_and_mailbox(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()

    def fake_agy_runner(handle, prompt: str) -> dict:
        out_file = Path(handle.cwd) / "result.txt"
        out_file.write_text("hello from agy", encoding="utf-8")
        delivery_path = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "delivery.json"
        delivery = {
            "task_id": "T-AGY-1",
            "attempt_id": handle.name,
            "summary": "Completed via Antigravity CLI",
            "files": ["result.txt"],
            "diff_stat": "1 file changed",
            "commands": [],
            "checklist": [{"item": "Write result.txt", "ok": True}],
        }
        delivery_path.write_text(json.dumps(delivery), encoding="utf-8")
        return {"exit_code": 0, "stdout": "done", "stderr": ""}

    ctx = BrainContext.create(project, host="cursor", owner="cursor-main", session_id="cur-sess-1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend(), antigravity_runner=fake_agy_runner)
    gw.connect()

    gw.plan_apply(
        "req-plan-2",
        "rev-1",
        [{"requirement_id": "R1", "title": "Reverse dispatch", "description": "Cursor -> Agy", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-AGY-1",
                "title": "Run task on Antigravity",
                "description": "Write result.txt",
                "scope": "result.txt",
                "acceptance_criteria": ["result.txt exists"],
                "requirement_ids": ["R1"],
                "executor": "antigravity:cli",
                "reviewer": "cursor:default",
            },
            {
                "task_id": "T-AGY-MB",
                "title": "Mailbox task on Antigravity",
                "description": "Queue mailbox request",
                "scope": "mailbox",
                "acceptance_criteria": ["request queued"],
                "requirement_ids": ["R1"],
                "executor": "antigravity:mailbox",
                "reviewer": "cursor:default",
            },
        ],
        [],
    )

    gw.dispatch("req-disp-cli", "T-AGY-1")
    _wait_for_status(gw, "T-AGY-1", "completed")
    review = gw.review_start("req-rev-cli", "T-AGY-1")
    assert review["status"] == "in_review"
    res = gw.review_submit(
        "req-acc-cli",
        "T-AGY-1",
        "accept",
        [{"kind": "log", "path": str(project / "result.txt")}],
        [],
    )
    assert res["status"] == "accepted"

    # Mailbox mode writes durable request.json
    mb = gw.dispatch("req-disp-mb", "T-AGY-MB")
    req_file = project / ".conductor" / "antigravity" / f"{mb['attempt_id']}.request.json"
    assert req_file.is_file()

    # Connection snapshot exposes cursor and antigravity executors
    snap = connection_snapshot(gw)
    ids = {item["id"] for item in snap["agents"]}
    assert "cursor:agent" in ids
    assert "antigravity:executor" in ids


def test_mcp_connect_accepts_antigravity_host(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    mcp = ConductorMcp()
    resp = mcp.call(
        "conductor_connect",
        {"project_path": str(project), "session_id": "agy-chat-42", "host": "antigravity"},
    )
    assert resp["isError"] is False
    payload = json.loads(resp["content"][0]["text"])
    assert (payload.get("brain") or payload)["host"] == "antigravity"


def test_mcp_manager_and_reload_support_antigravity_cursor_codex(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    cursor_home = tmp_path / ".cursor"
    codex_home = tmp_path / ".codex"
    agy_home = tmp_path / ".gemini-config"
    homes = (cursor_home, codex_home, agy_home)

    # Pre-populate another server in Antigravity config to ensure isolation
    agy_home.mkdir(parents=True)
    (agy_home / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"other-server": {"command": "echo", "env": {"SECRET": "keep-me"}}}}),
        encoding="utf-8",
    )

    for host in ("antigravity", "cursor", "codex"):
        receipt = install_mcp_host(host, apply=True, homes=homes)
        assert receipt["status"] == "registered"
        assert receipt["changed"] is True

    status = mcp_status(homes=homes)
    by_host = {item["host"]: item for item in status["hosts"]}
    assert set(by_host) == set(SUPPORTED_MCP_HOSTS)
    assert all(item["registered"] for item in by_host.values())

    # Reload bumps all 3 hosts and preserves other-server
    reloaded = reload_registered_mcp(project, "req-reload-all", cursor_home, codex_home, antigravity_home=agy_home)
    assert reloaded["mcp"]["antigravity"]["updated"] is True
    assert reloaded["mcp"]["cursor"]["updated"] is True
    assert reloaded["mcp"]["codex"]["updated"] is True

    agy_data = json.loads((agy_home / "mcp_config.json").read_text(encoding="utf-8"))
    assert agy_data["mcpServers"]["other-server"]["env"]["SECRET"] == "keep-me"
    assert agy_data["mcpServers"]["conductor"]["env"]["CONDUCTOR_MCP_RELOAD"] == reloaded["mcp"]["generation"]

    # Uninstall removes only conductor
    for host in SUPPORTED_MCP_HOSTS:
        removed = uninstall_mcp_host(host, homes=homes)
        assert removed["status"] == "removed"
        assert (Path(removed["backup"]) / Path(removed["config_path"]).name).is_file()
    assert not any(item["registered"] for item in mcp_status(homes=homes)["hosts"])
    agy_after = json.loads((agy_home / "mcp_config.json").read_text(encoding="utf-8"))
    assert "conductor" not in agy_after["mcpServers"]
    assert "other-server" in agy_after["mcpServers"]

    # Probe stdio MCP server works
    probe = probe_mcp_server(timeout=15.0)
    assert probe["ok"] is True
    assert probe["tool_count"] >= 20


def test_desktop_mailbox_zero_cli_roundtrip_via_mcp_worker_tools(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()

    # 1. Antigravity Desktop dispatches a media task to cursor:desktop (no cursor-agent CLI needed)
    agy_mcp = ConductorMcp()
    assert agy_mcp.call(
        "conductor_connect",
        {"project_path": str(project), "session_id": "agy-desktop-1", "host": "antigravity"},
    )["isError"] is False

    plan_resp = agy_mcp.call(
        "conductor_plan_apply",
        {
            "request_id": "req-mb-plan",
            "plan_revision": "rev-1",
            "requirements": [{"requirement_id": "R1", "title": "Desktop Art", "description": "Gen", "priority": "p1", "status": "active"}],
            "tasks": [
                {
                    "task_id": "T-DESK-1",
                    "title": "Cursor Desktop Grok image",
                    "description": "Generate PNG inside Cursor Desktop chat",
                    "scope": "media",
                    "acceptance_criteria": ["Valid PNG saved"],
                    "requirement_ids": ["R1"],
                    "executor": "cursor:desktop",
                    "reviewer": "antigravity:default",
                    "task_type": "media",
                    "media_spec": {"output_kinds": ["image"], "format": "png"},
                }
            ],
            "edges": [],
        },
    )
    assert plan_resp["isError"] is False

    disp_resp = agy_mcp.call("conductor_dispatch", {"request_id": "req-mb-disp", "task_id": "T-DESK-1"})
    assert disp_resp["isError"] is False
    disp = json.loads(disp_resp["content"][0]["text"])
    attempt_id = disp["attempt_id"]

    # 2. Cursor Desktop connects via MCP, checks inbox (refreshing presence), claims, writes PNG + delivery.json, completes
    cur_mcp = ConductorMcp()
    assert cur_mcp.call(
        "conductor_connect",
        {"project_path": str(project), "session_id": "cursor-desktop-1", "host": "cursor"},
    )["isError"] is False

    inbox_resp = cur_mcp.call("conductor_worker_inbox", {"harness": "cursor"})
    assert inbox_resp["isError"] is False
    inbox = json.loads(inbox_resp["content"][0]["text"])
    assert len(inbox["items"]) == 1
    assert inbox["items"][0]["attempt_id"] == attempt_id
    # Presence heartbeat makes cursor desktop executor available immediately
    assert agy_mcp.gateway.registry.cursor.availability()["mailbox_online"] is True

    claim_resp = cur_mcp.call("conductor_worker_claim", {"harness": "cursor", "attempt_id": attempt_id})
    assert claim_resp["isError"] is False
    claimed = json.loads(claim_resp["content"][0]["text"])
    assert "Generate PNG inside Cursor Desktop chat" in claimed["prompt"]

    media_dir = project / ".conductor" / "artifacts" / attempt_id / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    img = media_dir / "desktop-grok.png"
    img.write_bytes(PNG_BYTES)
    delivery = {
        "task_id": "T-DESK-1",
        "attempt_id": attempt_id,
        "summary": "Generated in Cursor Desktop without CLI",
        "files": [str(img)],
        "diff_stat": "",
        "commands": [],
        "checklist": [{"item": "PNG saved", "ok": True}],
        "artifacts": [
            {
                "artifact_id": "desk-img-1",
                "kind": "image",
                "path": str(img),
                "mime_type": "image/png",
                "size_bytes": len(PNG_BYTES),
                "sha256": sha256_file(img),
                "width": 1024,
                "height": 1024,
            }
        ],
    }
    (project / ".conductor" / "artifacts" / attempt_id / "delivery.json").write_text(
        json.dumps(delivery), encoding="utf-8"
    )

    comp_resp = cur_mcp.call(
        "conductor_worker_complete",
        {"harness": "cursor", "attempt_id": attempt_id, "status": "completed"},
    )
    assert comp_resp["isError"] is False

    # 3. Antigravity Desktop syncs status, reviews, and accepts
    st = json.loads(agy_mcp.call("conductor_status", {"task_id": "T-DESK-1"})["content"][0]["text"])
    assert st["tasks"][0]["status"] == "completed"

    rev = json.loads(agy_mcp.call("conductor_review_start", {"request_id": "req-mb-rev", "task_id": "T-DESK-1"})["content"][0]["text"])
    assert rev["status"] == "in_review"

    acc = json.loads(
        agy_mcp.call(
            "conductor_review_submit",
            {
                "request_id": "req-mb-acc",
                "task_id": "T-DESK-1",
                "decision": "accept",
                "evidence": [{"kind": "artifact", "path": str(img), "sha256": sha256_file(img), "mime_type": "image/png"}],
                "findings": [],
            },
        )["content"][0]["text"]
    )
    assert acc["status"] == "accepted"
