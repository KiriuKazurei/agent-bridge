import json
import os
import sys

import pytest

from conductor.adapters.base import build_envelope, delivery_block, parse_delivery
from conductor.adapters.herdr import CliHerdrBackend, MemoryHerdrBackend
from conductor.adapters.intercom import MemoryIntercom
from conductor.errors import ConductorError
from conductor.models import load_schema

from tests.conftest import EVIDENCE, chain_plan, make_gateway, make_project, ok_delivery, requirement, task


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
    backend.producer = lambda _name, _text: delivery_block(ok_delivery())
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
    buddy.producer = lambda _name, _text: "CONDUCTOR_DELIVERY\n{bad\nEND_CONDUCTOR_DELIVERY"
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
    bare = make_project(tmp_path / "bare")
    project = make_project(tmp_path / "work")
    try:
        gateway = make_gateway(bare, MemoryHerdrBackend())
        plan = {
            "requirements": [requirement()],
            "tasks": [task("ti", "消息", ["req-1"], executor="intercom:peer-1")],
            "edges": [],
        }
        gateway.plan_apply("plan-i", "rev-i", **plan)
        gateway.dispatch("run-i", "ti")
    except ConductorError as exc:
        assert exc.code == "intercom_unconfigured"
    else:
        raise AssertionError("未配置 Intercom 必须失败")

    transport = MemoryIntercom()
    transport.responses["peer-1"] = delivery_block(ok_delivery("via intercom"))
    backend = MemoryHerdrBackend()

    def acp_runner(brief: str) -> str:
        assert "只读验收" in brief
        return "ACP 草稿：还缺测试"

    gateway = make_gateway(
        project,
        backend,
        intercom=transport,
        acp_runner=acp_runner,
        owner="intercom-owner",
        session_id="intercom-session",
    )
    plan = {
        "requirements": [requirement("req-i", "消息需求")],
        "tasks": [task("ti", "消息", ["req-i"], executor="intercom:peer-1")],
        "edges": [],
    }
    gateway.plan_apply("plan-i", "rev-i", **plan)
    gateway.dispatch("run-i", "ti")
    assert transport.sent[0][0] == "peer-1"
    assert gateway.status("ti")["tasks"][0]["status"] == "completed"
    started = gateway.review_start("rev", "ti", "acp:validator")
    assert started["brief"] == "ACP 草稿：还缺测试"
    gateway.review_submit("ok", "ti", "accept", EVIDENCE, [])

    pane = make_gateway(project, backend, owner="pane-owner", session_id="pane-session")
    pane.plan_apply(
        "plan-p",
        "rev-p",
        [requirement("req-p", "pane")],
        [task("tp", "独立验收", ["req-p"])],
        [],
    )
    backend.producer = lambda _name, _text: delivery_block(ok_delivery())
    pane.dispatch("run-p", "tp")
    pane.status("tp")
    pane.review_start("pane-start", "tp", "codex:pane")
    assert any("review-codex" in call[2] for call in backend.calls if call[0] == "ensure")


def test_cli_backend_argv(project, tmp_path):
    script = tmp_path / "fake_herdr.py"
    script.write_text(
        "\n".join(
            [
                "import json, os, sys",
                "from pathlib import Path",
                "log = Path(os.environ['HERDR_LOG'])",
                "previous = log.read_text(encoding='utf-8') if log.exists() else ''",
                "log.write_text(previous + json.dumps(sys.argv[1:]) + '\\n', encoding='utf-8')",
                "cmd = sys.argv[1:]",
                "if cmd[:2] == ['agent', 'list']:",
                "    print('worker idle')",
                "elif cmd[:2] == ['agent', 'read']:",
                "    print(os.environ['HERDR_READ'])",
                "else:",
                "    print('ok')",
            ]
        ),
        encoding="utf-8",
    )
    log = tmp_path / "herdr.log"
    env_read = delivery_block(ok_delivery("cli"))
    backend = CliHerdrBackend(
        command=[sys.executable, str(script)],
        pane_id="pane-7",
        cwd=str(project),
    )
    os.environ["HERDR_LOG"] = str(log)
    os.environ["HERDR_READ"] = env_read
    try:
        missing = CliHerdrBackend(command=[sys.executable, str(script)], pane_id=None)
        try:
            missing.ensure_worker("ws", "worker", "dsh", str(project), "dsh headless")
        except ConductorError as exc:
            assert exc.code == "herdr_pane_required"
        else:
            raise AssertionError("没有 pane 不能启动")
        gateway = make_gateway(project, backend, owner="cli-owner", session_id="cli-session")
        gateway.plan_apply("plan-cli", "rev-cli", **chain_plan())
        gateway.dispatch("run-cli", "t1")
        assert gateway.status("t1")["tasks"][0]["status"] == "completed"
    finally:
        os.environ.pop("HERDR_LOG", None)
        os.environ.pop("HERDR_READ", None)
    recorded = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    assert ["agent", "start", recorded[0][2], "--kind", "dsh", "--pane", "pane-7"] == recorded[0]
    assert recorded[1][0:2] == ["agent", "prompt"]


def test_same_harness_review_is_rejected(gateway):
    body = chain_plan()
    body["tasks"][0]["reviewer"] = "dsh:reviewer"
    try:
        gateway.plan_apply("plan-1", "rev-1", **body)
    except ConductorError as exc:
        assert exc.code == "reviewer_not_independent"
    else:
        raise AssertionError("执行和验收不能是同一个 harness")


@pytest.mark.herdr
def test_live_herdr_opt_in():
    if os.environ.get("CONDUCTOR_HERDR_LIVE") != "1":
        pytest.skip("设置 CONDUCTOR_HERDR_LIVE=1 才做实机 Herdr 检查")
    backend = CliHerdrBackend()
    assert backend.command == ["herdr"]
