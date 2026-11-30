import json
import os
import sys
from pathlib import Path

import pytest

from conductor.adapters.base import build_envelope, delivery_block, parse_delivery
from conductor.adapters.herdr import CliHerdrBackend, MemoryHerdrBackend
from conductor.adapters.intercom import MemoryIntercom
from conductor.errors import ConductorError
from conductor.models import load_schema

from tests.conftest import deliver_ok, write_delivery, EVIDENCE, chain_plan, make_gateway, make_project, ok_delivery, requirement, task


def test_schema_roundtrip():
    envelope = build_envelope(
        task_id="t1",
        attempt_id="t1-a1",
        requirement_ids=["req-1"],
        goal="做完",
        scope="src",
        out_of_scope="",
        acceptance_criteria=["测试通过"],
        executor="dsh:profile=headless",
    )
    schema = load_schema("task_envelope.json")
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) <= set(envelope)
    delivery = ok_delivery()
    assert parse_delivery(delivery_block(delivery)) == delivery
    kinds = load_schema("review_evidence.json")["items"]["properties"]["kind"]["enum"]
    assert kinds == ["command", "log", "diff", "note", "artifact"]


def test_registry_pi_workbuddy_and_blocked_delivery(project):
    backend = MemoryHerdrBackend()
    backend.producer = deliver_ok
    gateway = make_gateway(project, backend)
    assert gateway.registry.executor_names() == ["dsh", "pi", "workbuddy", "intercom", "cursor", "antigravity", "codex"]
    body = chain_plan()
    body["tasks"][0]["executor"] = "pi:default"
    gateway.plan_apply("plan-1", "rev-1", **body)
    gateway.dispatch("run-pi", "t1")
    kinds = [call[3] for call in backend.calls if call[0] == "ensure"]
    assert "pi" in kinds
    assert gateway.status("t1")["tasks"][0]["status"] == "completed"

    buddy = MemoryHerdrBackend()
    def bad_output(_name, prompt):
        import re
        from pathlib import Path
        Path(re.search(r"^delivery_path: (.+)$", prompt, re.M)[1]).write_text("{bad", encoding="utf-8")
        return "bad"
    buddy.producer = bad_output
    gateway = make_gateway(project, buddy, owner="buddy-owner", session_id="buddy")
    plan = {
        "requirements": [requirement("req-b", "另一个")],
        "tasks": [task("tb", "工作", ["req-b"], executor="workbuddy:default")],
        "edges": [],
    }
    gateway.plan_apply("plan-b", "rev-b", **plan)
    gateway.dispatch("run-b", "tb")
    status = gateway.status("tb")["tasks"][0]
    assert status["status"] == "blocked"
    assert status["blocked_reason"] == "delivery_unparseable"
    assert status["herdr_status"] == "idle"
    assert status["runtime"]["delivery_error"]["raw_preserved"]
    with pytest.raises(ConductorError) as error:
        gateway.delivery_get("tb")
    assert error.value.code == "delivery_unparseable"
    assert any(call[3] == "workbuddy" for call in buddy.calls if call[0] == "ensure")


@pytest.mark.parametrize("fault", [None, "null_exit", "extra_note", "wrong_attempt"])
def test_worker_preflight_uses_the_exported_delivery_schema(gateway, fault):
    import subprocess
    gateway.plan_apply("preflight-plan", "v1", **chain_plan())
    dispatched = gateway.dispatch("preflight-run", "t1")
    directory = Path(dispatched["workspace"]) / ".conductor/artifacts/t1-a1"
    payload = ok_delivery()
    if fault == "null_exit": payload["commands"][0]["exit_code"] = None
    if fault == "extra_note": payload["commands"][0]["note"] = "unsupported extra field"
    if fault == "wrong_attempt": payload["attempt_id"] = "t1-a9"
    draft = directory / "delivery.draft.json"
    draft.write_text(json.dumps(payload), encoding="utf-8")
    original = draft.read_bytes()
    result = subprocess.run([r"C:\Program Files\PowerShell\7\pwsh.exe", "-File", str(directory / "validate-delivery.ps1"), "-Path", str(draft)],
        capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert (result.returncode == 0) == (fault is None), result.stdout + result.stderr
    assert draft.read_bytes() == original
    assert json.loads((directory / "delivery.schema.json").read_text(encoding="utf-8")) == load_schema("delivery.json")


def test_intercom_and_acp_reviewer(tmp_path):
    project = make_project(tmp_path)
    gateway = make_gateway(project, acp_runner=lambda brief: "independent draft")
    gateway.plan_apply("plan", "v1", **chain_plan())
    gateway.dispatch("run", "t1")
    gateway.status("t1")
    started = gateway.review_start("review", "t1", "acp:validator")
    assert started["brief"] == "independent draft"
    gateway.review_submit("accept", "t1", "accept", EVIDENCE, [])
    assert gateway.registry.availability()["intercom"]["available"] is False
    assert gateway.registry.availability()["workbuddy"]["available"] is False


def test_cli_backend_argv(project, tmp_path):
    script = tmp_path / "fake_herdr.py"
    script.write_text("""
import json, os, sys, re
from pathlib import Path
cmd=sys.argv[1:]
state=Path(os.environ['HERDR_LOG'])
data=json.loads(state.read_text()) if state.exists() else {'calls':[], 'agents':[]}
data['calls'].append(cmd)
result={}
if cmd[:2]==['agent','list']:result={'agents':data['agents']}
elif cmd[:2]==['pane','get']:result={'pane':{'cwd':os.getcwd()}}
elif cmd[:2]==['agent','start']:
    data['agents']=[{'name':cmd[2],'agent_status':'idle','pane_id':'pane-7'}]
elif cmd[:2]==['agent','prompt']:
    prompt=cmd[3]
    path=Path(re.search(r'^delivery_path: (.+)$',prompt,re.M)[1])
    path.write_text(os.environ['HERDR_READ'],encoding='utf-8')
state.write_text(json.dumps(data))
print(json.dumps({'result':result}))
""", encoding="utf-8")
    log = tmp_path / "herdr.json"
    backend = CliHerdrBackend(command=[sys.executable,str(script)],pane_id="pane-7",cwd=str(project))
    os.environ['HERDR_LOG']=str(log)
    os.environ['HERDR_READ']=json.dumps(ok_delivery('cli'))
    try:
        gateway=make_gateway(project,backend)
        gateway.plan_apply('plan','v1',**chain_plan())
        gateway.dispatch('run','t1')
        assert gateway.status('t1')['tasks'][0]['status']=='completed'
    finally:
        os.environ.pop('HERDR_LOG',None);os.environ.pop('HERDR_READ',None)
    calls=json.loads(log.read_text())['calls']
    assert any(c[:2]==['agent','start'] and c[-2:]==['--','headless'] for c in calls)


def test_same_harness_review_is_rejected(gateway):
    body = chain_plan()
    body["tasks"][0]["reviewer"] = "dsh:reviewer"
    try:
        gateway.plan_apply("plan-1", "rev-1", **body)
    except ConductorError as exc:
        assert exc.code == "reviewer_not_independent"
    else:
        raise AssertionError("执行和验收不能是同一个 harness")


@pytest.mark.parametrize("pretty", [False, True])
def test_herdr_json_status_uses_exact_agent_identity(pretty):
    backend = CliHerdrBackend()
    response = {"result": {"agents": [{"name": "other", "agent_status": "blocked"},
                                      {"name": "worker", "agent_status": "working"}]}}
    backend._run = lambda _args: json.dumps(response, indent=2 if pretty else None)
    assert backend.status("worker") == "working"


def test_desktop_mailbox_preserves_native_parent_and_exact_model(project):
    import time
    from conductor.adapters.dsh_desktop import DshDesktopAdapter
    from conductor.config import ConductorConfig
    config = ConductorConfig(dsh_session_id="native-parent", dsh_provider="provider", dsh_model="chosen-model")
    adapter = DshDesktopAdapter(project, config)
    assert not adapter.availability()["available"]
    adapter.root.mkdir(parents=True)
    (adapter.root / "presence.json").write_text(json.dumps({"updated_at": time.time(),
        "sessions": [{"session_id": "native-parent"}]}), encoding="utf-8")
    handle = adapter.open_for(project_id="p", cwd=str(project), ref="dsh:desktop", run_id="t-a1")
    source = {"host": "codex", "session_id": "codex-chat", "task_id": "t", "brain_id": "brain"}
    adapter.dispatch_attempt(handle, "perform the task", route={"parent_session_id": "native-parent", "provider": "provider", "model": "chosen-model", "dispatch_source": source})
    request = json.loads((adapter.root / "t-a1.request.json").read_text(encoding="utf-8"))
    assert request["parent_session_id"] == "native-parent"
    assert request["model"] == "chosen-model"
    assert request["execution_options"] == {"reasoning_effort": None}
    assert request['dispatch_source'] == source
    adapter.cancel(handle)
    assert (adapter.root / "t-a1.cancel").is_file()
    with pytest.raises((ConductorError, FileExistsError)):
        adapter.dispatch_attempt(handle, "same attempt must not be repeated")


def test_native_busy_metadata_and_scoped_preflight(project):
    import time
    from conductor.adapters.dsh_desktop import DshDesktopAdapter
    from conductor.config import ConductorConfig
    from conductor.adapters.base import WorkerHandle
    config = ConductorConfig(dsh_session_id="parent", dsh_provider="p", dsh_model="busy")
    adapter = DshDesktopAdapter(project, config)
    adapter.root.mkdir(parents=True)
    (adapter.root / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": [{"session_id": "parent"}],
        "cooldowns": [{"provider": "p", "model": "busy", "retry_at": time.time()+30}]}), encoding="utf-8")
    with pytest.raises(ConductorError) as caught:
        adapter.preflight()
    assert caught.value.code == "model_cooling_down"
    config.dsh_model = "available"
    adapter.preflight()
    config.dsh_provider = "other-provider"; config.dsh_model = "busy"
    adapter.preflight()
    handle = WorkerHandle("legacy-a1", "dsh", "", str(project), "dsh")
    (adapter.root / "legacy-a1.state.json").write_text(json.dumps({"attempt_id": "legacy-a1", "status": "failed",
        "error": '503 qoder_model_busy {"retryAfterSeconds":30,"nested":403}', "updated_at": time.time()}), encoding="utf-8")
    details = adapter.details(handle)
    assert details["failure_class"] == "model_busy" and details["retry_after"] == 30 and details["drained"]
    state = {"attempt_id": "legacy-a1", "status": "working", "native_tool_calls": 2, "native_tool_results": 1,
        "native_progress": {"last_event_at": time.time(), "pending_tools": 1,
            "current_tool": {"tool_name": "pwsh", "started_at": time.time()-70, "elapsed_seconds": 70,
                "timeout_seconds": 60, "overdue": True}}, "updated_at": time.time()}
    (adapter.root / "legacy-a1.state.json").write_text(json.dumps(state), encoding="utf-8")
    assert adapter.poll(handle) == "working"
    details = adapter.details(handle)
    assert details["native_tool_calls"] == 2 and details["native_tool_results"] == 1
    assert details["native_progress"] == state["native_progress"]


@pytest.mark.parametrize("case", json.loads((Path(__file__).parent / "fixtures/failure-cases.json").read_text(encoding="utf-8")))
def test_request_rejection_classification_requires_specific_evidence(case):
    from conductor.failures import classify_failure, INFRA_FAILURES
    result = classify_failure(case["message"], **({"now": case["now"]} if "now" in case else {}))
    assert result["failure_class"] == case["expected"]
    for key in ("retry_at", "retry_after"):
        if key in case:
            assert result[key] == case[key]
    assert 'upstream_request_rejected' not in INFRA_FAILURES


def test_desktop_plugin_lifecycle_in_mock_native_host(tmp_path):
    import subprocess
    from pathlib import Path
    env = os.environ.copy()
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    result = subprocess.run(["node", "--test", "tests/desktop-plugin.test.mjs"],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True,
        encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.herdr
def test_live_herdr_opt_in():
    if os.environ.get("CONDUCTOR_HERDR_LIVE") != "1":
        pytest.skip("设置 CONDUCTOR_HERDR_LIVE=1 才做实机 Herdr 检查")
    from conductor.config import resolve_herdr_bin
    backend = CliHerdrBackend(command=[resolve_herdr_bin("herdr")])
    result = backend._json(["agent", "list"])
    assert isinstance(result["agents"], list)
