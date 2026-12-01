"""Tests for Codex executor adapter (Antigravity -> Codex) and Codex model discovery."""
from __future__ import annotations

import json
import time
from pathlib import Path
import pytest

from conductor.adapters.codex_executor import CodexExecutorAdapter
from conductor.adapters.herdr import MemoryHerdrBackend
from conductor.codex_models import discover_codex_models
from conductor.connections import connection_snapshot
from conductor.context import BrainContext
from conductor.gateway import build_gateway
from conductor.mcp_server import ConductorMcp
from conductor.panel_routes import HUMAN_POST_ROUTES, handle_locked_post, handle_unlocked_get


def _wait_for_status(gateway, task_id: str, expected: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = gateway.status(task_id)["tasks"][0]
        if last["status"] == expected:
            return last
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} stayed in {last['status'] if last else None}, expected {expected}")


def test_discover_codex_models_merges_third_party_catalog_cache_and_profiles(tmp_path: Path):
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        """\
model = "jp-shapi/gpt-6.2-astra"
model_reasoning_effort = "high"
model_catalog_json = "magpie-desktop-models.json"

[model_providers.magpie]
name = "magpie"
base_url = "http://127.0.0.1:3425/v1"
wire_api = "responses"
experimental_bearer_token = "super-secret-token"
http_headers = { Authorization = "Bearer secret" }

[profiles.fast]
model = "custom/fast-coder"
model_provider = "magpie"
model_reasoning_effort = "low"
""",
        encoding="utf-8",
    )
    (codex_home / "magpie-desktop-models.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "jp-shapi/gpt-6.2-astra",
                        "display_name": "GPT-6.2 Astra · 霜华",
                        "visibility": "list",
                        "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": ""},
                            {"effort": "high", "description": ""},
                            {"effort": "ultra", "description": ""},
                        ],
                    },
                    {
                        "slug": "jp-shapi/gpt-6.2-sol",
                        "display_name": "GPT-6.2 Sol · 霜华",
                        "visibility": "list",
                        "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [{"effort": "medium"}],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (codex_home / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {"slug": "gpt-6-luna", "display_name": "GPT-6 Luna", "visibility": "list"},
                    {"slug": "codex-internal-hidden", "display_name": "Hidden", "visibility": "hide"},
                ]
            }
        ),
        encoding="utf-8",
    )

    catalog = discover_codex_models(codex_home=codex_home)
    slugs = [m["slug"] for m in catalog["models"]]
    assert "jp-shapi/gpt-6.2-astra" in slugs
    assert "jp-shapi/gpt-6.2-sol" in slugs
    assert "gpt-6-luna" in slugs
    assert "custom/fast-coder" in slugs
    assert "codex-internal-hidden" not in slugs

    astra = next(m for m in catalog["models"] if m["slug"] == "jp-shapi/gpt-6.2-astra")
    assert astra["is_default"] is True
    assert astra["display_name"] == "GPT-6.2 Astra · 霜华"
    assert "model_catalog_json" in astra["sources"]
    assert "config_default" in astra["sources"]
    assert astra["supported_reasoning_levels"] == ["low", "high", "ultra"]

    # Secrets must be redacted from provider metadata
    assert len(catalog["providers"]) == 1
    provider = catalog["providers"][0]
    assert provider["id"] == "magpie"
    assert provider["base_url"] == "http://127.0.0.1:3425/v1"
    assert "experimental_bearer_token" not in provider
    assert "http_headers" not in provider

    # include_hidden=True returns hidden models too
    catalog_all = discover_codex_models(codex_home=codex_home, include_hidden=True)
    assert any(m["slug"] == "codex-internal-hidden" for m in catalog_all["models"])


def test_antigravity_dispatches_to_codex_cli_with_explicit_model_and_provider(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    captured = {}

    def fake_codex_runner(handle, prompt: str, resolved: dict) -> dict:
        captured["resolved"] = resolved
        captured["prompt"] = prompt
        out_file = Path(handle.cwd) / "codex_out.py"
        out_file.write_text("VALUE = 42\n", encoding="utf-8")
        delivery_path = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "delivery.json"
        delivery = {
            "task_id": "T-CODEX-1",
            "attempt_id": handle.name,
            "summary": "Implemented via Codex with third-party model",
            "files": ["codex_out.py"],
            "diff_stat": "1 file changed",
            "commands": [],
            "checklist": [{"item": "Create codex_out.py", "ok": True}],
        }
        delivery_path.write_text(json.dumps(delivery), encoding="utf-8")
        return {"exit_code": 0, "stdout": "done", "stderr": ""}

    ctx = BrainContext.create(project, host="antigravity", owner="agy-main", session_id="agy-sess-1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend(), codex_runner=fake_codex_runner)
    gw.connect()

    gw.plan_apply(
        "req-plan-codex-1",
        "rev-1",
        [{"requirement_id": "R1", "title": "Codex Exec", "description": "Agy -> Codex", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-CODEX-1",
                "title": "Write codex_out.py",
                "description": "Use custom model on Codex",
                "scope": "codex_out.py",
                "acceptance_criteria": ["codex_out.py defines VALUE = 42"],
                "requirement_ids": ["R1"],
                "executor": "codex:model=jp-shapi/gpt-6.2-astra,provider=magpie,effort=xhigh",
                # reviewer intentionally omitted to verify Antigravity defaults to antigravity:default
            }
        ],
        [],
    )

    dispatched = gw.dispatch("req-disp-codex-1", "T-CODEX-1")
    assert dispatched["status"] == "running"
    task_state = gw.status("T-CODEX-1")["tasks"][0]
    assert task_state["reviewer"] == "antigravity:default"

    _wait_for_status(gw, "T-CODEX-1", "completed")
    assert captured["resolved"]["model"] == "jp-shapi/gpt-6.2-astra"
    assert captured["resolved"]["provider"] == "magpie"
    assert captured["resolved"]["reasoning_effort"] == "xhigh"

    from conductor.workbench import build_workbench

    record = build_workbench(gw, gw.graph_get())["routing"]["attempts"][0]
    assert record["source"] == {"host": "antigravity", "session_id": gw.context.session_id}
    assert record["dispatch_state"] == "delivered"
    assert {key: record[key] for key in ("provider", "model", "reasoning_effort")} == {
        key: captured["resolved"][key] for key in ("provider", "model", "reasoning_effort")
    }

    review = gw.review_start("req-rev-codex-1", "T-CODEX-1")
    assert review["status"] == "in_review"
    accepted = gw.review_submit(
        "req-acc-codex-1",
        "T-CODEX-1",
        "accept",
        [{"kind": "log", "path": str(project / "codex_out.py")}],
        [],
    )
    assert accepted["status"] == "accepted"

    snap = connection_snapshot(gw)
    ids = {item["id"] for item in snap["agents"]}
    assert "codex:executor" in ids


def test_codex_cli_command_builder_includes_model_provider_and_effort():
    cmd = CodexExecutorAdapter._build_cli_command(
        "codex",
        "/tmp/work",
        {
            "model": "jp-shapi/gpt-6.2-astra",
            "provider": "magpie",
            "reasoning_effort": "high",
            "profile": "dev",
            "sandbox": "workspace-write",
        },
        ["--ephemeral"],
    )
    assert cmd[:5] == ["codex", "exec", "--skip-git-repo-check", "-C", "/tmp/work"]
    assert "--json" in cmd
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "jp-shapi/gpt-6.2-astra"
    assert 'model_provider="magpie"' in cmd
    assert 'model_reasoning_effort="high"' in cmd
    assert "--profile" in cmd and cmd[cmd.index("--profile") + 1] == "dev"
    assert "--sandbox" in cmd and cmd[cmd.index("--sandbox") + 1] == "workspace-write"
    assert "--ephemeral" in cmd
    assert cmd[-1] == "-"


def test_codex_mailbox_worker_and_mcp_tools(tmp_path: Path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'model = "jp-shapi/gpt-6.2-sol"\nmodel_catalog_json = "custom.json"\n',
        encoding="utf-8",
    )
    (codex_home / "custom.json").write_text(
        json.dumps({"models": [{"slug": "jp-shapi/gpt-6.2-sol", "display_name": "Sol"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    mcp = ConductorMcp()
    # conductor_codex_models works even before conductor_connect
    pre_resp = mcp.call("conductor_codex_models", {})
    assert pre_resp["isError"] is False
    pre_payload = json.loads(pre_resp["content"][0]["text"])
    assert [m["slug"] for m in pre_payload["models"]] == ["jp-shapi/gpt-6.2-sol"]

    # Connect as Antigravity and configure project Codex defaults
    conn = mcp.call("conductor_connect", {"project_path": str(project), "session_id": "agy-1", "host": "antigravity"})
    assert conn["isError"] is False

    cfg_resp = mcp.call(
        "conductor_codex_configure",
        {"model": "jp-shapi/gpt-6.2-sol", "provider": "magpie", "reasoning_effort": "medium", "exec_mode": "mailbox"},
    )
    assert cfg_resp["isError"] is False
    cfg_payload = json.loads(cfg_resp["content"][0]["text"])
    assert cfg_payload["codex_route"]["default_model"] == "jp-shapi/gpt-6.2-sol"
    assert cfg_payload["codex_route"]["default_provider"] == "magpie"
    assert cfg_payload["codex_route"]["exec_mode"] == "mailbox"

    # Panel API route /api/codex/models returns models + project route
    status_code, route_payload = handle_unlocked_get(mcp.gateway, "/api/codex/models", {})
    assert status_code == 200
    assert route_payload["project_codex_route"]["default_model"] == "jp-shapi/gpt-6.2-sol"

    # Panel POST /api/codex/configure updates config.toml safely via human route
    assert "/api/codex/configure" in HUMAN_POST_ROUTES
    saved = handle_locked_post(
        mcp.gateway,
        "/api/codex/configure",
        {"model": "jp-shapi/gpt-6.2-sol", "provider": "magpie", "reasoning_effort": "high", "exec_mode": "mailbox", "sandbox": "workspace-write"},
    )
    assert saved["saved"] is True
    assert saved["codex"]["default_model"] == "jp-shapi/gpt-6.2-sol"
    assert saved["codex"]["reasoning_effort"] == "high"

    # Codex desktop mailbox worker inbox/claim/complete round-trip
    inbox0 = mcp.call("conductor_worker_inbox", {"harness": "codex"})
    assert inbox0["isError"] is False
    assert mcp.gateway.registry.codex.availability()["mailbox_online"] is True

    mcp.gateway.plan_apply(
        "req-mb-plan",
        "rev-1",
        [{"requirement_id": "R1", "title": "MB", "description": "Mailbox", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-MB-1",
                "title": "Mailbox task",
                "description": "Handle via Codex mailbox",
                "scope": "mb.txt",
                "acceptance_criteria": ["mb.txt written"],
                "requirement_ids": ["R1"],
                "executor": "codex:mailbox",
                "reviewer": "antigravity:default",
            }
        ],
        [],
    )
    disp = mcp.gateway.dispatch("req-mb-disp", "T-MB-1")
    attempt_id = disp["attempt_id"]

    # Independent desktop and MCP connections share the file, not Python objects.
    panel = build_gateway(mcp.gateway.context)
    changed = handle_locked_post(panel, "/api/codex/configure", {"model": "next-model"})
    assert changed["codex"]["default_model"] == "next-model"
    assert not mcp.call("conductor_config_reload", {})["isError"]
    assert mcp.gateway.config.codex_default_model == "next-model"
    assert not mcp.call("conductor_codex_configure", {"model": "third-model"})["isError"]
    _, models = handle_unlocked_get(panel, "/api/codex/models", {})
    assert models["project_codex_route"]["default_model"] == "third-model"

    inbox1 = json.loads(mcp.call("conductor_worker_inbox", {"harness": "codex"})["content"][0]["text"])
    assert len(inbox1["items"]) == 1
    assert inbox1["items"][0]["attempt_id"] == attempt_id
    assert inbox1["items"][0]["model"] == "jp-shapi/gpt-6.2-sol"

    claimed = json.loads(mcp.call("conductor_worker_claim", {"harness": "codex", "attempt_id": attempt_id})["content"][0]["text"])
    assert claimed["model"] == "jp-shapi/gpt-6.2-sol"

    delivery_path = project / ".conductor" / "artifacts" / attempt_id / "delivery.json"
    delivery_path.parent.mkdir(parents=True, exist_ok=True)
    delivery_path.write_text(
        json.dumps(
            {
                "task_id": "T-MB-1",
                "attempt_id": attempt_id,
                "summary": "Done via mailbox",
                "files": ["mb.txt"],
                "diff_stat": "1 file",
                "commands": [],
                "checklist": [{"item": "ok", "ok": True}],
            }
        ),
        encoding="utf-8",
    )
    done = mcp.call("conductor_worker_complete", {"harness": "codex", "attempt_id": attempt_id, "status": "completed"})
    assert done["isError"] is False
    final_task = mcp.gateway.status("T-MB-1")["tasks"][0]
    assert final_task["status"] == "completed"
    handle_locked_post(panel, "/api/codex/configure", {"model": "latest-model"})
    from tests.conftest import requirement, task
    mcp.gateway.plan_apply("next-plan", "rev-2", [requirement()], [
        task("next", "Next", ["req-1"], executor="codex:mailbox", reviewer="antigravity:default")
    ], [])
    mcp.gateway.dispatch("next-dispatch", "next")
    inbox = json.loads(mcp.call("conductor_worker_inbox", {"harness": "codex"})["content"][0]["text"])
    assert any(item["model"] == "latest-model" for item in inbox["items"])


@pytest.mark.parametrize("has_delivery", [True, False])
def test_periodic_probe_observes_controller_and_exit_without_agent_report(gateway, has_delivery):
    import socket
    import subprocess
    import sys
    from conductor.agent_probe import ProjectProbe
    from tests.conftest import requirement, task

    gateway.configure({"codex_exec_mode": "mailbox"})
    from conductor.mailbox_worker import worker_inbox
    worker_inbox(gateway, "codex")
    gateway.plan_apply("plan", "rev", [requirement()], [
        task("lost", "Lost worker", ["req-1"], executor="codex:mailbox", reviewer="antigravity:default")
    ], [])
    attempt = gateway.dispatch("dispatch", "lost")["attempt_id"]
    state_path = gateway.registry.codex.root / (attempt + ".state.json")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=5)
    state.update(mode="cli", status="working", pid=child.pid, process_host=socket.gethostname())
    state_path.write_text(json.dumps(state), encoding="utf-8")
    if has_delivery:
        runtime = json.loads(gateway.ledger.latest_attempt("lost")["runtime_json"])
        delivery = Path(runtime["delivery_path"])
        delivery.parent.mkdir(parents=True, exist_ok=True)
        delivery.write_text("{}", encoding="utf-8")
    probe = ProjectProbe(gateway, interval=0.1)
    probe.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and gateway.ledger.get_task("lost")["status"] == "running":
            time.sleep(0.05)
        report = probe.latest()
        assert gateway.context.brain_id in report["controllers"]
        assert report["executors"][attempt]["state"] == "exited"
        assert report["executors"][attempt]["delivery_present"] is has_delivery
        assert gateway.ledger.get_task("lost")["status"] == "failed"
        assert len(gateway.ledger.list_attempts("lost")) == 1
    finally:
        probe.close()


def test_probe_distinguishes_quiet_process_and_repeating_output(tmp_path):
    import os
    from conductor.agent_probe import _log_activity, process_state
    assert process_state(os.getpid(), time.time()) == "present"
    assert process_state(None) == "unknown"
    assert _log_activity(tmp_path, "codex") == (0, False)
    log = tmp_path / "codex.stdout.log"
    log.write_text("invoke tool\nretry\n" * 12, encoding="utf-8")
    assert _log_activity(tmp_path, "codex") == (log.stat().st_mtime, True)
    log.write_text("completed\n", encoding="utf-8")
    assert _log_activity(tmp_path, "codex") == (log.stat().st_mtime, False)


def test_cli_stop_from_another_process_terminates_worker_and_child(tmp_path):
    import subprocess
    import sys
    from conductor.agent_probe import process_state
    from conductor.cli_supervisor import supervised_command
    marker = tmp_path / "attempt.cancel"
    pid_file = tmp_path / "pids"
    script = ("import os,subprocess,sys,time,pathlib; "
              "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(40)']); "
              "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())+' '+str(p.pid)); time.sleep(40)")
    command = supervised_command(marker, [sys.executable, "-c", script, str(pid_file)])
    with subprocess.Popen(command) as proc:
        try:
            deadline = time.monotonic() + 8
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            pids = list(map(int, pid_file.read_text().split()))
            marker.touch()
            proc.wait(timeout=5)
            assert all(process_state(pid) == "exited" for pid in pids)
            assert marker.with_suffix(".stopped").exists()
        finally:
            marker.touch()
