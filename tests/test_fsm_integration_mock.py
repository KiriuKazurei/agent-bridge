from conductor.errors import ConductorError
import json
import threading
from pathlib import Path
import pytest

from tests.conftest import EVIDENCE, chain_plan, requirement, task


def test_native_approval_blocks_wait_and_exposes_context_then_resumes(gateway):
    import time
    gateway.config.dsh_session_id = "parent"
    gateway.config.dsh_provider = "provider"
    gateway.config.dsh_model = "model"
    root = gateway.registry.desktop.root
    root.mkdir()
    (root / "presence.json").write_text(json.dumps({"updated_at": time.time(),
        "sessions": [{"session_id": "parent"}]}), encoding="utf-8")
    gateway.plan_apply("p", "v1", [requirement()], [task("native", "native", ["req-1"], executor="dsh:desktop")], [])
    gateway.dispatch("d", "native")
    state = root / "native-a1.state.json"
    state.write_text(json.dumps({"attempt_id": "native-a1", "status": "blocked", "native_session_id": "child",
        "pending_approval_ids": ["ask-1"], "pending_approvals": [{"id": "ask-1", "toolName": "pwsh", "reason": "permission"}]}), encoding="utf-8")
    observed = gateway.wait(["native"], timeout_seconds=1)
    assert not observed["timed_out"]
    assert observed["tasks"][0]["status"] == "blocked"
    assert observed["tasks"][0]["runtime"]["pending_approvals"][0]["reason"] == "permission"
    with pytest.raises(ConductorError, match="不能整改重派"):
        gateway.rework("no-active-replay", "native")
    with pytest.raises(ConductorError) as refresh_error:
        gateway.configure({"workspace_mode": "shared"})
    assert refresh_error.value.code == "project_busy"
    state.write_text(json.dumps({"attempt_id": "native-a1", "status": "working"}), encoding="utf-8")
    observed = gateway.status("native")["tasks"][0]
    assert observed["status"] == "running"
    assert observed["runtime"]["pending_approvals"] == []
    assert observed["runtime"]["native_session_id"] == "child"


def test_prompt_echo_and_partial_output_cannot_complete(gateway, backend):
    backend.producer = lambda _name, text: text
    backend.forced_status = "working"
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1")
    assert gateway.status("t1")["tasks"][0]["status"] == "running"
    runtime = json.loads(gateway.ledger.latest_attempt("t1")["runtime_json"])
    Path(runtime["delivery_path"]).write_text("{partial", encoding="utf-8")
    assert gateway.status("t1")["tasks"][0]["status"] == "running"
    backend.workers[runtime["agent_name"]]["status"] = "idle"
    assert gateway.status("t1")["tasks"][0]["blocked_reason"] == "delivery_unparseable"
    assert gateway.rework("repair-ended-attempt", "t1")["status"] == "ready"
    gateway.dispatch("repair-run", "t1")
    prompt = gateway.ledger.latest_attempt("t1")["prompt_snapshot"]
    assert "delivery_unparseable" in prompt


def test_rework_includes_findings_and_rejects_old_delivery(gateway, backend):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1")
    gateway.status("t1")
    old = gateway.delivery_get("t1")["delivery"]
    gateway.review_start("r", "t1")
    gateway.review_submit("no", "t1", "reject", [], [{"message": "MISSING_GUARD"}])
    gateway.rework("rw", "t1")
    backend.producer = lambda _name, prompt: __import__('tests.conftest', fromlist=['write_delivery']).write_delivery(prompt, old)
    gateway.dispatch("d2", "t1")
    runtime = json.loads(gateway.ledger.latest_attempt("t1")["runtime_json"])
    assert "MISSING_GUARD" in backend.workers[runtime["agent_name"]]["prompts"][0]
    Path(runtime["delivery_path"]).write_text(json.dumps(old), encoding="utf-8")
    assert gateway.status("t1")["tasks"][0]["blocked_reason"] == "stale_delivery"


def test_cancelling_retains_slot_until_worker_settles(gateway, backend):
    backend.producer = None
    gateway.plan_apply("p", "v1", [requirement()], [task("a", "A", ["req-1"]), task("b", "B", ["req-1"])], [])
    gateway.dispatch("d", "a")
    backend.cancel = lambda _name: None
    assert gateway.cancel("stop", "a")["status"] == "cancelling"
    with pytest.raises(ConductorError, match="槽位"):
        gateway.dispatch("next", "b")
    worker = next(iter(backend.workers.values()))
    worker["status"] = "idle"
    assert gateway.status("a")["tasks"][0]["status"] == "cancelled"


@pytest.mark.parametrize("evidence,findings,code", [
    ([{"kind": "log", "path": "missing.log"}], [], "evidence_invalid"),
    ([{"kind": "command", "command": "never-ran", "exit_code": 0}], [], "evidence_invalid"),
    (EVIDENCE, [{"severity": "blocker", "message": "broken"}], "blocking_findings"),
])
def test_accept_rejects_unverified_evidence(gateway, evidence, findings, code):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1"); gateway.status("t1"); gateway.review_start("r", "t1")
    with pytest.raises(ConductorError) as caught:
        gateway.review_submit("accept", "t1", "accept", evidence, findings)
    assert caught.value.code == code
    assert gateway.ledger.get_task("t2")["status"] == "pending"


def test_source_changes_invalidate_review(gateway, project):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1"); gateway.status("t1"); gateway.review_start("r", "t1")
    (project / "README.md").write_text("changed", encoding="utf-8")
    with pytest.raises(ConductorError) as caught:
        gateway.review_submit("ok", "t1", "accept", EVIDENCE, [])
    assert caught.value.code == "source_changed"
    assert gateway.ledger.get_task("t1")["status"] == "completed"
    assert gateway.ledger.latest_review("t1")["status"] == "stale"
    restarted = gateway.review_start("fresh-review", "t1")
    assert restarted["review_id"] != gateway.ledger.list_reviews("t1")[0]["review_id"]
    assert gateway.review_submit("fresh-accept", "t1", "accept", EVIDENCE, [])["status"] == "accepted"


@pytest.mark.parametrize("reason", ["not_drained", "approval", "queued"])
def test_rework_rejects_failed_native_attempt_that_is_not_settled(gateway, reason):
    root = native_failure(gateway)
    gateway.status("native")
    state_path = root / "native-a1.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(failure_class="executor", error="application failure", drained=reason != "not_drained",
        pending_approval_ids=["approval"] if reason == "approval" else [], pending_approvals=[])
    state_path.write_text(json.dumps(state), encoding="utf-8")
    if reason != "queued":
        (root / "native-a1.request.json").replace(root / "native-a1.running.json")
    before = gateway.ledger.list_attempts("native")
    with pytest.raises(ConductorError) as caught:
        gateway.rework("must-not-rework", "native")
    assert caught.value.code == "rework_not_drained"
    assert gateway.ledger.list_attempts("native") == before
    assert gateway.ledger.get_task("native")["rework_count"] == 0


def test_rework_rolls_back_attempt_and_budget_when_transaction_fails(gateway):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1"); gateway.status("t1"); gateway.review_start("r", "t1")
    gateway.review_submit("reject", "t1", "reject", [], [{"message": "needs repair"}])
    before = gateway.ledger.list_attempts("t1")
    gateway.ledger._conn.execute("CREATE TRIGGER fail_rework BEFORE UPDATE ON tasks WHEN NEW.status='ready' BEGIN SELECT RAISE(ABORT, 'injected write failure'); END")
    try:
        with pytest.raises(ConductorError):
            gateway.rework("failed-write", "t1")
        assert gateway.ledger.list_attempts("t1") == before
        assert gateway.ledger.get_task("t1")["rework_count"] == 0
    finally:
        gateway.ledger._conn.execute("DROP TRIGGER fail_rework")
    assert gateway.rework("retry-write", "t1")["attempt_id"] == "t1-a2"


def test_bounded_wait_does_not_redispatch(gateway, backend):
    backend.producer = None
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1")
    result = gateway.wait(["t1"], 0)
    assert result["timed_out"] and result["resubmit"] is False
    assert sum(len(w["prompts"]) for w in backend.workers.values()) == 1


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
    assert "delivery_path:" in prompts[0]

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


def native_failure(gateway, *, retry_after=0, drained=True):
    import time
    gateway.config.dsh_session_id = "parent"
    gateway.config.dsh_provider = "provider"
    gateway.config.dsh_model = "busy-model"
    root = gateway.registry.desktop.root
    root.mkdir(exist_ok=True)
    (root / "presence.json").write_text(json.dumps({"updated_at": time.time(), "sessions": [{"session_id": "parent"}]}), encoding="utf-8")
    gateway.plan_apply("native-plan", "v1", [requirement()], [task("native", "native", ["req-1"], executor="dsh:desktop")], [])
    gateway.dispatch("native-dispatch", "native")
    state = {"attempt_id": "native-a1", "status": "failed", "drained": drained, "failure_class": "model_busy",
        "error": '503 qoder_model_busy {"retryAfterSeconds": 30, "subCode":"CALL_COUNT_LIMIT", "nested":"403"}',
        "updated_at": time.time(), "retry_at": time.time() + retry_after, "native_tool_calls": 0}
    (root / "native-a1.state.json").write_text(json.dumps(state), encoding="utf-8")
    return root


def test_legacy_quota_reset_blocks_early_retry_without_rewriting_native_state(gateway):
    import time
    root = native_failure(gateway)
    path = root / "native-a1.state.json"
    deadline = int(time.time()) + 7200
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(failure_class="rate_limited", retry_at=time.time()-1, retry_after=30,
        error='LlmError: 429: {"type":"rate_limit_exceeded","reset_at":' + str(deadline*1000) + '}')
    path.write_text(json.dumps(state), encoding="utf-8")
    before = path.read_bytes()
    task = gateway.status("native")["tasks"][0]
    assert task["runtime"]["retry_at"] == deadline
    # Simulate a completed failure persisted by the previous 30-second classifier.
    runtime = task["runtime"]
    runtime.update(retry_at=time.time()-1, retry_after=30)
    gateway.ledger.update_attempt("native-a1", runtime_json=json.dumps(runtime))
    assert gateway.status("native")["tasks"][0]["runtime"]["retry_at"] == deadline
    with pytest.raises(ConductorError) as caught:
        gateway.retry("too-early", "native", "native-a1")
    assert caught.value.code == "retry_backoff"
    assert len(gateway.ledger.list_attempts("native")) == 1
    assert gateway.ledger.get_task("native")["infra_retry_count"] == 0
    assert path.read_bytes() == before


@pytest.mark.parametrize("calls", [0, 1])
@pytest.mark.parametrize("error_message", ['LlmError: pi-ai provider "agent2" has no configured model "missing"',
                                           'LlmError: no adapter registered for provider "auto"'])
def test_legacy_missing_model_configuration_retry_requires_zero_native_calls(gateway, calls, error_message):
    root = native_failure(gateway)
    (root / "native-a1.request.json").replace(root / "native-a1.running.json")
    path = root / "native-a1.state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(failure_class="executor", error=error_message,
        retry_at=0, retry_after=0, native_tool_calls=calls, pending_approval_ids=[], pending_approvals=[])
    path.write_text(json.dumps(state), encoding="utf-8")
    before = path.read_bytes()
    gateway.status("native")
    with pytest.raises(ConductorError) as quality_error:
        gateway.rework("not-quality", "native")
    assert quality_error.value.code == "infra_retry_required"
    if calls:
        with pytest.raises(ConductorError) as caught:
            gateway.retry("retry-config", "native", "native-a1")
        assert caught.value.code == "assessment_not_pre_execution"
        assert len(gateway.ledger.list_attempts("native")) == 1
    else:
        result = gateway.retry("retry-config", "native", "native-a1")
        assert result["attempt_id"] == "native-a2" and result["infra_retry_count"] == 1
        assert result["rework_count"] == 0
    assert path.read_bytes() == before


def test_switching_route_does_not_wait_for_the_previous_models_cooldown(gateway):
    root = native_failure(gateway, retry_after=7200)
    (root / "native-a1.request.json").replace(root / "native-a1.running.json")
    gateway.status("native")
    before = (root / "native-a1.state.json").read_bytes()
    with pytest.raises(ConductorError) as caught:
        gateway.retry("same-model", "native", "native-a1")
    assert caught.value.code == "retry_backoff"
    gateway.configure({"dsh_session_id": "parent", "dsh_provider": "provider", "dsh_model": "available"})
    result = gateway.retry("new-model", "native", "native-a1")
    assert result["attempt_id"] == "native-a2" and result["infra_retry_count"] == 1
    assert result["rework_count"] == 0
    assert (root / "native-a1.state.json").read_bytes() == before


def test_explicit_quality_budget_grant_is_audited_idempotent_and_does_not_spend_infra(gateway):
    gateway.plan_apply("plan", "v1", **chain_plan())
    before = gateway.ledger.get_task("t1")
    granted = gateway.rework_authorize("grant", "t1", 5, "用户明确授权持续重试，允许追加整改")
    assert granted["rework_count"] == 0 and granted["rework_limit"] == before["rework_limit"] + 5
    assert gateway.rework_authorize("grant", "t1", 5, "用户明确授权持续重试，允许追加整改") == granted
    after = gateway.ledger.get_task("t1")
    assert after["infra_retry_count"] == before["infra_retry_count"] and after["infra_retry_limit"] == before["infra_retry_limit"]
    assert not gateway.ledger.latest_attempt("t1") and len(gateway.ledger.rework_authorizations("t1")) == 1
    from tests.conftest import make_gateway
    foreign = make_gateway(gateway.context.project_path, owner="foreign", session_id="foreign")
    with pytest.raises(ConductorError) as error:
        foreign.rework_authorize("steal", "t1", 1, "没有任务所有权")
    assert error.value.code == "not_owner"
    for index, (count, reply) in enumerate([(True, "test"), (0, "test"), (11, "test"), (1, " ")]):
        with pytest.raises(ConductorError): gateway.rework_authorize(f"bad-{index}", "t1", count, reply)


@pytest.mark.parametrize("unsafe", [None, "drained", "approval", "unknown", "request"])
def test_cancelled_native_dependency_requires_real_drain_without_zero_tool_call_assumption(gateway, unsafe):
    gateway.plan_apply("dependency-plan", "v0", [requirement()],
        [task("native", "native", ["req-1"], executor="dsh:desktop"), task("next", "next", ["req-1"])],
        [{"from_task": "native", "to_task": "next", "edge_type": "blocks"}])
    root = native_failure(gateway)
    assert gateway.status("native")["tasks"][0]["status"] == "failed"
    gateway.cancel("cancel-native", "native")
    state_path = root / "native-a1.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(status="cancelled", drained=True, native_tool_calls=76, pending_approval_ids=[], pending_approvals=[])
    (root / "native-a1.request.json").rename(root / "native-a1.running.json")
    if unsafe == "drained":
        state["drained"] = False
    elif unsafe == "approval":
        state.update(pending_approval_ids=["ask"], pending_approvals=[{"id": "ask"}])
    elif unsafe == "unknown":
        state["status"] = "working"
    elif unsafe == "request":
        (root / "native-a1.request.json").write_text("{}", encoding="utf-8")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    before_state, before_attempt, before_task = state_path.read_bytes(), gateway.ledger.latest_attempt("native"), gateway.ledger.get_task("native")
    if unsafe:
        with pytest.raises(ConductorError) as error:
            gateway.dependencies_update("remove", "next", ["native"], [], "旧任务作废")
        assert error.value.code == "dependency_source_busy"
        assert gateway.ledger.dependency_changes() == [] and gateway.ledger.get_task("next")["status"] == "pending"
    else:
        assert gateway.dependencies_update("remove", "next", ["native"], [], "旧任务作废")["status"] == "ready"
    assert state_path.read_bytes() == before_state
    assert gateway.ledger.latest_attempt("native") == before_attempt
    assert gateway.ledger.get_task("native") == before_task
    assert not gateway.ledger.latest_attempt("next")


def test_busy_failure_separates_retry_budget_preserves_attempt_and_allows_route_change(gateway):
    from conductor.mcp_server import ConductorMcp
    root = native_failure(gateway, retry_after=-1)
    observed = gateway.status("native")["tasks"][0]
    assert observed["status"] == "failed" and observed["runtime"]["drained"]
    assert observed["runtime"]["failure_class"] == "model_busy"
    assert gateway.ledger.get_task("native")["dispatch_claim"] is None
    before = gateway.ledger.latest_attempt("native")
    with pytest.raises(ConductorError) as error:
        gateway.rework("wrong-budget", "native")
    assert error.value.code == "infra_retry_required"
    server = ConductorMcp(gateway)
    changed = server.call("conductor_dsh_configure", {"session_id": "parent", "provider": "provider", "model": "other-model", "reasoning_effort": None})
    assert not changed["isError"]
    prepared = gateway.retry("infra-retry", "native", "native-a1")
    assert prepared["infra_retry_count"] == 1 and prepared["rework_count"] == 0
    assert gateway.retry("infra-retry", "native", "native-a1") == prepared
    with pytest.raises(ConductorError):
        gateway.retry("duplicate-different-request", "native", "native-a1")
    gateway.dispatch("native-dispatch-2", "native")
    request = json.loads((root / "native-a2.request.json").read_text(encoding="utf-8"))
    assert request["model"] == "other-model" and request["execution_options"]["reasoning_effort"] is None
    assert gateway.ledger.get_attempt("native-a1")["prompt_snapshot"] == before["prompt_snapshot"]
    assert json.loads(gateway.ledger.get_attempt("native-a1")["runtime_json"])["execution_options"]["model"] == "busy-model"


def test_retry_backoff_budget_and_explicit_legacy_authorization(gateway):
    root = native_failure(gateway, retry_after=60)
    gateway.status("native")
    with pytest.raises(ConductorError) as caught:
        gateway.retry("too-soon", "native", "native-a1")
    assert caught.value.code == "retry_backoff"
    assert len(gateway.ledger.list_attempts("native")) == 1
    state = root / "native-a1.state.json"
    data = json.loads(state.read_text(encoding="utf-8")); data["retry_at"] = 1
    state.write_text(json.dumps(data), encoding="utf-8")
    # Simulate a migrated task: no automatic grant despite new project defaults.
    gateway.ledger._conn.execute("UPDATE tasks SET infra_retry_limit=0,rework_count=1 WHERE task_id='native'")
    gateway.ledger._conn.commit()
    with pytest.raises(ConductorError) as caught:
        gateway.retry("legacy-no-grant", "native", "native-a1")
    assert caught.value.code == "infra_retry_limit"
    first = gateway.retry_authorize("explicit-grant", "native", 1, "允许这个测试任务增加一次基础设施重试")
    assert gateway.retry_authorize("explicit-grant", "native", 1, "允许这个测试任务增加一次基础设施重试") == first
    prepared = gateway.retry("authorized-retry", "native", "native-a1")
    assert prepared["infra_retry_limit"] == 1 and prepared["infra_retry_count"] == 1 and prepared["rework_count"] == 1
    assert gateway.ledger._conn.execute("SELECT COUNT(*) FROM retry_authorizations").fetchone()[0] == 1
    assert "允许这个测试任务增加一次基础设施重试" in gateway.audit_export()["markdown"]
    gateway.dispatch("authorized-dispatch", "native")
    data["attempt_id"] = "native-a2"
    (root / "native-a2.state.json").write_text(json.dumps(data), encoding="utf-8")
    gateway.status("native")
    with pytest.raises(ConductorError) as caught:
        gateway.retry("no-third-attempt", "native", "native-a2")
    assert caught.value.code == "infra_retry_limit"
    assert len(gateway.ledger.list_attempts("native")) == 2


def test_undrained_busy_and_unknown_cannot_reload_or_retry(gateway):
    native_failure(gateway, drained=False)
    assert gateway.status("native")["tasks"][0]["status"] == "running"
    with pytest.raises(ConductorError) as caught:
        gateway.configure()
    assert caught.value.code == "project_busy"
    with pytest.raises(ConductorError):
        gateway.retry("never-replay-undrained", "native", "native-a1")
    assert len(gateway.ledger.list_attempts("native")) == 1


def test_cancellation_settles_on_native_failed_and_frees_slot(gateway):
    root = native_failure(gateway)
    # Cancellation races with native terminal failure: it still drains.
    gateway.ledger.set_task_status("native", "cancelling")
    assert gateway.status("native")["tasks"][0]["status"] == "cancelled"
    assert gateway.ledger.get_task("native")["dispatch_claim"] is None


def request_rejected_failure(gateway, message=None):
    """Old plugin evidence with an explicit executor classification, preserved verbatim."""
    root = native_failure(gateway, retry_after=-1)
    (root / "native-a1.request.json").rename(root / "native-a1.running.json")
    path = root / "native-a1.state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(failure_class="executor", pending_approval_ids=[], pending_approvals=[],
        error=message or 'LlmError: 403: {"message":"上游返回 403: request illegal","type":"invalid_request_error","upstream_code":11140}')
    path.write_text(json.dumps(state), encoding="utf-8")
    (root / "native-a1.error.log").write_text(state["error"], encoding="utf-8")
    gateway.status("native")
    gateway.ledger._conn.execute("UPDATE tasks SET infra_retry_count=1,infra_retry_limit=2,rework_count=1 WHERE task_id='native'")
    gateway.ledger._conn.commit()
    return root


def test_historical_request_rejection_has_audited_recovery_without_rewriting_evidence(gateway):
    root = request_rejected_failure(gateway)
    before = {path.name: path.read_bytes() for path in root.glob('native-a1.*')}
    old_attempt = gateway.ledger.latest_attempt("native")
    with pytest.raises(ConductorError) as caught:
        gateway.retry("before-assessment", "native", "native-a1")
    assert caught.value.code == "retry_reassessment_required"
    with pytest.raises(ConductorError) as caught:
        gateway.rework("wrong-quality-budget", "native")
    assert caught.value.code == "infra_retry_required"
    assessed = gateway.failure_reassess("assess", "native", "native-a1", "核对请求拒绝证据，为当前路由准备有界恢复")
    assert assessed["original_failure_class"] == "executor"
    assert assessed["reassessed_failure_class"] == "upstream_request_rejected" and assessed["recovery_allowed"]
    assert gateway.failure_reassess("assess", "native", "native-a1", "核对请求拒绝证据，为当前路由准备有界恢复") == assessed
    assert gateway.ledger._conn.execute("SELECT COUNT(*) FROM failure_assessments").fetchone()[0] == 1
    assert gateway.ledger.latest_attempt("native") == old_attempt
    assert gateway.ledger.get_task("native")["infra_retry_count"] == 1
    assert gateway.status("native")["tasks"][0]["failure_assessment"] == assessed
    assert "upstream_request_rejected" in gateway.audit_export()["markdown"]
    retried = gateway.retry("after-assessment", "native", "native-a1")
    assert retried["failure_assessment_id"] == assessed["assessment_id"]
    assert retried["infra_retry_count"] == 2 and retried["infra_retry_limit"] == 2 and retried["rework_count"] == 1
    assert gateway.retry("after-assessment", "native", "native-a1") == retried
    assert len(gateway.ledger.list_attempts("native")) == 2
    assert gateway.ledger.get_attempt("native-a1")["prompt_snapshot"] == old_attempt["prompt_snapshot"]
    assert {path.name: path.read_bytes() for path in root.glob('native-a1.*')} == before


@pytest.mark.parametrize("change", ["configuration", "evidence", "classifier"])
def test_failure_assessment_expires_without_spending_retry_budget(gateway, monkeypatch, change):
    root = request_rejected_failure(gateway)
    gateway.failure_reassess("assess", "native", "native-a1", "审查当前证据")
    if change == "configuration":
        gateway.configure({"max_active_workers": 2})
    elif change == "evidence":
        path = root / "native-a1.state.json"
        state = json.loads(path.read_text(encoding="utf-8")); state["additional_diagnostic"] = "changed"
        path.write_text(json.dumps(state), encoding="utf-8")
    else:
        monkeypatch.setattr("conductor.gateway.CLASSIFIER_REVISION", "future-revision")
    with pytest.raises(ConductorError) as caught:
        gateway.retry("stale-assessment", "native", "native-a1")
    assert caught.value.code == "retry_assessment_stale"
    assert gateway.ledger.get_task("native")["infra_retry_count"] == 1
    assert len(gateway.ledger.list_attempts("native")) == 1
    refreshed = gateway.failure_reassess("new-assess", "native", "native-a1", "按当前规则、配置和证据重新审查")
    assert refreshed["recovery_allowed"]
    assert gateway.ledger._conn.execute("SELECT COUNT(*) FROM failure_assessments").fetchone()[0] == 2


@pytest.mark.parametrize("key,value,code", [
    ("drained", False, "retry_not_drained"), ("native_tool_calls", 1, "assessment_not_pre_execution"),
    ("native_tool_calls", None, "assessment_not_pre_execution"), ("native_tool_calls", False, "assessment_not_pre_execution"),
    ("pending_approval_ids", ["ask"], "assessment_not_pre_execution"), ("status", "working", "retry_not_drained")])
def test_failure_assessment_requires_explicit_pre_execution_evidence(gateway, key, value, code):
    root = request_rejected_failure(gateway)
    path = root / "native-a1.state.json"
    state = json.loads(path.read_text(encoding="utf-8")); state[key] = value
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ConductorError) as caught:
        gateway.failure_reassess("unsafe-assessment", "native", "native-a1", "尝试重评估")
    assert caught.value.code == code
    assert gateway.ledger.latest_failure_assessment("native-a1") is None
    assert gateway.ledger.get_task("native")["infra_retry_count"] == 1


def test_generic_403_and_foreign_brain_cannot_unlock_retry(gateway, project):
    from tests.conftest import make_gateway
    request_rejected_failure(gateway, "LlmError: 403 forbidden")
    other = make_gateway(project, session_id="other-chat")
    with pytest.raises(ConductorError) as caught:
        other.failure_reassess("foreign", "native", "native-a1", "其他聊天尝试")
    assert caught.value.code == "not_owner"
    assessment = gateway.failure_reassess("assess-denied", "native", "native-a1", "检查普通 403")
    assert not assessment["recovery_allowed"] and assessment["reassessed_failure_class"] == "upstream_denied"
    with pytest.raises(ConductorError) as caught:
        gateway.retry("denied", "native", "native-a1")
    assert caught.value.code == "retry_failure_class"
    assert "drained=true" in caught.value.message
    assert len(gateway.ledger.list_attempts("native")) == 1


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


def test_cursor_parent_reviews_in_chat_without_spawning_codex(project):
    from tests.conftest import make_backend, make_gateway
    backend = make_backend()
    gateway = make_gateway(project, backend, host="cursor", owner="cursor-main", session_id="cursor-chat")
    gateway.plan_apply("plan", "v1", **chain_plan())
    assert gateway.ledger.get_task("t1")["reviewer"] == "cursor:default"
    gateway.dispatch("run", "t1")
    gateway.status("t1")
    started = gateway.review_start("review", "t1")
    assert started["reviewer_ref"] == "cursor:default"
    assert "只读验收" in started["brief"]
    assert not any(call[0] == "ensure" and call[3] == "codex" for call in backend.calls)


def _cancel_drained(gateway, *, drained=True, approvals=None, leave_request=False, native_status="cancelled"):
    import time
    root = native_failure(gateway)
    gateway.status("native")
    gateway.cancel("cancel-native", "native")
    state_path = root / "native-a1.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(status=native_status, drained=drained, native_tool_calls=76,
                 pending_approval_ids=approvals or [], pending_approvals=[{"id": approvals[0]}] if approvals else [])
    state["updated_at"] = time.time()
    if not leave_request:
        (root / "native-a1.request.json").replace(root / "native-a1.running.json")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return root, state_path.read_bytes()


def test_cancelled_drained_resume_keeps_budget_and_frozen_dsh_session(gateway):
    root, original = _cancel_drained(gateway)
    before = gateway.ledger.get_task("native")
    with pytest.raises(ConductorError) as retry_error:
        gateway.retry("not-a-failure", "native", "native-a1")
    assert retry_error.value.code == "retry_state"
    resumed = gateway.resume("resume-native", "native", "原生取消已排空", "继续这个任务", "native-a1")
    assert resumed["to_attempt_id"] == "native-a2" and resumed["status"] == "ready"
    assert resumed["infra_retry_count"] == before["infra_retry_count"] == 0
    assert resumed["rework_count"] == before["rework_count"] == 0
    assert resumed["frozen_execution_options"]["parent_session_id"] == "parent"
    assert resumed["frozen_execution_options"]["model"] == "busy-model"
    assert gateway.resume("resume-native", "native", "原生取消已排空", "继续这个任务", "native-a1")["resume_id"] == resumed["resume_id"]
    assert not (root / "native-a2.request.json").exists()
    assert (root / "native-a1.state.json").read_bytes() == original
    gateway.config.dsh_model = "replacement-model"
    gateway.config.dsh_session_id = "session-other"
    gateway.dispatch("dispatch-resumed", "native")
    request = json.loads((root / "native-a2.request.json").read_text(encoding="utf-8"))
    assert request["parent_session_id"] == "parent"
    assert request["model"] == "busy-model"
    assert "取消恢复" in gateway.audit_export()["markdown"]


@pytest.mark.parametrize("change,code", [("drained", "resume_not_drained"), ("approval", "resume_approval"),
    ("request", "resume_not_drained"), ("failed", "resume_state")])
def test_resume_rejects_incomplete_cancel_without_creating_attempt(gateway, change, code):
    root, original = _cancel_drained(gateway, drained=change != "drained", approvals=["ask"] if change == "approval" else None,
        leave_request=change == "request", native_status="failed" if change == "failed" else "cancelled")
    with pytest.raises(ConductorError) as error:
        gateway.resume("blocked-resume", "native", "条件不足", "继续这个任务", "native-a1")
    assert error.value.code == code
    assert gateway.ledger.latest_attempt("native")["attempt_id"] == "native-a1"
    assert not gateway.ledger.resume_records("native")
    assert (root / "native-a1.state.json").read_bytes() == original


def test_resume_busy_and_unstarted_cancel(gateway):
    gateway.plan_apply("open", "v1", [requirement()], [task("idle", "idle", ["req-1"])], [])
    gateway.cancel("stop-idle", "idle")
    restored = gateway.resume("restore-idle", "idle", "尚未派发就被取消", "恢复这个未开始的任务")
    assert restored["status"] == "ready" and restored["to_attempt_id"] is None
    assert gateway.ledger.latest_attempt("idle") is None
    root, _original = _cancel_drained(gateway)
    gateway.plan_apply("other-plan", "v2", [requirement("req-2")], [task("other", "other", ["req-2"], executor="dsh:desktop")], [])
    assert gateway.dispatch("other-run", "other")["status"] == "running"
    with pytest.raises(ConductorError) as error:
        gateway.resume("while-busy", "native", "另一个任务还在执行", "继续这个任务", "native-a1")
    assert error.value.code == "resume_busy"
    assert not (root / "native-a2.request.json").exists()


def test_cancel_and_resume_queued_rework_never_requires_a_native_session(gateway, backend):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("d", "t1"); gateway.status("t1"); gateway.review_start("r", "t1")
    gateway.review_submit("reject", "t1", "reject", [], [{"message": "repair"}])
    gateway.rework("prepare", "t1")
    assert gateway.cancel("cancel-before-dispatch", "t1")["status"] == "cancelled"
    before = gateway.ledger.get_task("t1")
    restored = gateway.resume("resume-prepared", "t1", "取消发生在派发前", "继续这个任务", "t1-a2")
    assert restored["to_attempt_id"] == "t1-a3" and restored["status"] == "ready"
    assert gateway.ledger.get_attempt("t1-a2")["status"] == "cancelled"
    after = gateway.ledger.get_task("t1")
    assert after["rework_count"] == before["rework_count"]
    assert after["infra_retry_count"] == before["infra_retry_count"]
    assert sum(len(worker["prompts"]) for worker in backend.workers.values()) == 1
