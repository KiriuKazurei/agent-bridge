import json
import os
import sys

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
    assert kinds == ["command", "log", "diff", "note"]


def test_registry_pi_workbuddy_and_blocked_delivery(project):
    backend = MemoryHerdrBackend()
    backend.producer = deliver_ok
    gateway = make_gateway(project, backend)
    assert gateway.registry.executor_names() == ["dsh", "pi", "workbuddy", "intercom"]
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
    assert any(call[3] == "workbuddy" for call in buddy.calls if call[0] == "ensure")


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
    adapter.dispatch_attempt(handle, "perform the task")
    request = json.loads((adapter.root / "t-a1.request.json").read_text(encoding="utf-8"))
    assert request["parent_session_id"] == "native-parent"
    assert request["model"] == "chosen-model"
    adapter.cancel(handle)
    assert (adapter.root / "t-a1.cancel").is_file()
    with pytest.raises((ConductorError, FileExistsError)):
        adapter.dispatch_attempt(handle, "same attempt must not be repeated")


def test_desktop_plugin_lifecycle_in_mock_native_host(tmp_path):
    import subprocess
    from pathlib import Path
    env = os.environ.copy()
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    result = subprocess.run(["node", "--test", "tests/desktop-plugin.test.mjs"],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True,
        encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.herdr
def test_live_herdr_opt_in():
    if os.environ.get("CONDUCTOR_HERDR_LIVE") != "1":
        pytest.skip("设置 CONDUCTOR_HERDR_LIVE=1 才做实机 Herdr 检查")
    from conductor.config import resolve_herdr_bin
    backend = CliHerdrBackend(command=[resolve_herdr_bin("herdr")])
    result = backend._json(["agent", "list"])
    assert isinstance(result["agents"], list)
