from conductor.errors import ConductorError

from tests.conftest import EVIDENCE, chain_plan, requirement, task


def accept(gateway, task_id: str, request_id: str):
    gateway.review_start(request_id + "-start", task_id)
    return gateway.review_submit(request_id + "-ok", task_id, "accept", EVIDENCE, [])


def test_dag_dispatch_review_and_rework(gateway, backend):
    applied = gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    assert applied["ready"] == ["t1"]
    try:
        gateway.dispatch("early", "t2")
    except ConductorError as exc:
        assert exc.code == "not_ready"
    else:
        raise AssertionError("上游未验收不能派发")

    first = gateway.dispatch("run-t1", "t1")
    assert first["status"] == "running"
    again = gateway.dispatch("run-t1", "t1")
    assert again == first
    prompts = [prompt for worker in backend.workers.values() for prompt in worker["prompts"]]
    assert len(prompts) == 1
    assert "CONDUCTOR_DELIVERY" in prompts[0]

    status = gateway.status("t1")["tasks"][0]
    assert status["status"] == "completed"
    assert gateway.graph_get()["ready"] == []
    delivery = gateway.delivery_get("t1")
    assert delivery["delivery"]["summary"] == "done"

    try:
        gateway.review_submit("too-soon", "t1", "accept", EVIDENCE, [])
    except ConductorError as exc:
        assert exc.code == "review_state"
    else:
        raise AssertionError("未开始验收不能提交")

    accepted = accept(gateway, "t1", "review-t1")
    assert accepted["status"] == "accepted"
    assert "t2" in accepted["ready"]

    gateway.dispatch("run-t2", "t2")
    gateway.status("t2")
    accept(gateway, "t2", "review-t2")

    gateway.dispatch("run-t3", "t3")
    gateway.status("t3")
    gateway.review_start("review-t3-start", "t3")
    rejected = gateway.review_submit(
        "review-t3-no",
        "t3",
        "reject",
        [],
        [{"severity": "major", "message": "少了边界"}],
    )
    assert rejected["status"] == "rework"
    assert gateway.graph_get()["ready"] == []
    reworked = gateway.rework("rework-t3", "t3")
    assert reworked["rework_count"] == 1
    assert reworked["status"] == "ready"
    gateway.dispatch("run-t3-again", "t3")
    assert gateway.status("t3")["tasks"][0]["attempt"]["seq"] == 2
    accept(gateway, "t3", "review-t3-final")
    assert gateway.ledger.get_task("t3")["status"] == "accepted"
    done = gateway.requirement_upsert(
        "req-done",
        {
            "requirement_id": "req-1",
            "title": "需求",
            "description": "需求",
            "priority": "p1",
            "status": "done",
        },
    )
    assert done["status"] == "done"
    audit = gateway.audit_export()["markdown"]
    assert "t3" in audit
    assert "交付" in audit


def test_single_active_worker(gateway, backend):
    backend.producer = None
    gateway.plan_apply(
        "plan-parallel",
        "rev-parallel",
        [requirement()],
        [task("a", "甲", ["req-1"]), task("b", "乙", ["req-1"])],
        [],
    )
    gateway.dispatch("run-a", "a")
    try:
        gateway.dispatch("run-b", "b")
    except ConductorError as exc:
        assert exc.code == "worker_busy"
    else:
        raise AssertionError("同一时间只能有一个工人")


def test_note_only_evidence_is_rejected(gateway):
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    gateway.dispatch("run-t1", "t1")
    gateway.status("t1")
    gateway.review_start("start", "t1")
    try:
        gateway.review_submit("bad", "t1", "accept", [{"kind": "note", "note": "看起来行"}], [])
    except ConductorError as exc:
        assert exc.code == "evidence_required"
    else:
        raise AssertionError("只有备注不能验收")
    assert gateway.ledger.get_task("t1")["status"] == "in_review"


def test_rework_limit_and_scope_freeze(gateway):
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    gateway.dispatch("run-t1", "t1")
    gateway.status("t1")
    gateway.review_start("s1", "t1")
    gateway.review_submit("r1", "t1", "reject", [], [{"message": "不对"}])
    gateway.rework("w1", "t1")
    gateway.dispatch("run-t1b", "t1")
    gateway.status("t1")
    gateway.review_start("s2", "t1")
    gateway.review_submit("r2", "t1", "reject", [], [{"message": "还是不对"}])
    try:
        gateway.rework("w2", "t1")
    except ConductorError as exc:
        assert exc.code == "rework_limit"
    else:
        raise AssertionError("第二次整改必须被拒绝")

    try:
        body = chain_plan()
        body["tasks"][0]["title"] = "改范围"
        gateway.plan_apply("plan-2", "rev-2", **body)
    except ConductorError as exc:
        assert exc.code == "plan_drift"
    else:
        raise AssertionError("非 pending 任务不能改范围")


def test_pending_task_can_be_replanned_and_cycle_rolls_back(gateway):
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    body = chain_plan()
    body["tasks"][2]["title"] = "仍可修改"
    gateway.plan_apply("plan-2", "rev-2", **body)
    assert gateway.ledger.get_task("t3")["title"] == "仍可修改"

    cyclic = {
        "requirements": [requirement("req-c", "环")],
        "tasks": [task("c1", "甲", ["req-c"]), task("c2", "乙", ["req-c"])],
        "edges": [
            {"from_task": "c1", "to_task": "c2"},
            {"from_task": "c2", "to_task": "c1"},
        ],
    }
    try:
        gateway.plan_apply("plan-3", "rev-3", **cyclic)
    except ConductorError as exc:
        assert exc.code == "cycle_detected"
    else:
        raise AssertionError("环必须回滚")
    assert gateway.ledger.get_task("t1") is not None
    assert gateway.ledger.get_task("c1") is None


def test_allowlisted_command_evidence(project):
    from tests.conftest import make_backend, make_gateway

    root = project / ".conductor"
    root.mkdir()
    (root / "config.toml").write_text(
        'default_executor = "dsh:profile=headless"\n'
        'default_reviewer = "codex:default"\n'
        "rework_limit = 1\n"
        "single_active_worker = true\n"
        'review_commands = ["pytest -q"]\n',
        encoding="utf-8",
    )
    calls = []

    def runner(command, cwd):
        calls.append((command, cwd))
        return 0, "ok"

    gateway = make_gateway(project, make_backend())
    gateway.command_runner = runner
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    gateway.dispatch("run-t1", "t1")
    gateway.status("t1")
    gateway.review_start("s", "t1")
    result = gateway.review_submit(
        "ok",
        "t1",
        "accept",
        [{"kind": "command", "command": "pytest -q", "execute": True}],
        [],
    )
    assert result["status"] == "accepted"
    assert calls and calls[0][0] == "pytest -q"
