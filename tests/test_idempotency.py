import threading

from conductor.errors import ConductorError
from conductor.idempotency import IdempotencyStore
from conductor.models import payload_hash

from tests.conftest import chain_plan
import pytest


def test_same_request_replays_without_applying_again(gateway):
    body = chain_plan()
    first = gateway.plan_apply("plan-1", "rev-1", **body)
    gateway.ledger._conn.execute("UPDATE tasks SET title=? WHERE task_id=?", ("被改写", "t1"))
    gateway.ledger._conn.commit()
    second = gateway.plan_apply("plan-1", "rev-1", **body)
    assert second == first
    assert gateway.ledger.get_task("t1")["title"] == "被改写"


def test_same_request_different_payload_conflicts(gateway):
    body = chain_plan()
    gateway.plan_apply("plan-1", "rev-1", **body)
    changed = chain_plan()
    changed["tasks"][0]["title"] = "另一份计划"
    try:
        gateway.plan_apply("plan-1", "rev-1", **changed)
    except ConductorError as exc:
        assert exc.code == "idempotency_conflict"
    else:
        raise AssertionError("不同内容必须拒绝")
    assert gateway.ledger.get_task("t1")["title"] == "先做基础"


def test_pending_row_is_not_replayed(gateway):
    digest = payload_hash({"tool": "dispatch", "payload": {"task_id": "t1", "executor_override": None}})
    gateway.ledger.insert_pending_request_for_test(gateway.context.owner_scope, "disp-unknown", digest, "dispatch")
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    try:
        gateway.dispatch("disp-unknown", "t1")
    except ConductorError as exc:
        assert exc.code == "effect_unknown"
    else:
        raise AssertionError("未知结果不能自动重派")
    assert gateway.ledger.get_task("t1")["status"] == "ready"


def test_concurrent_same_request_runs_effect_once(project):
    from conductor.context import BrainContext
    from conductor.ledger import Ledger

    ctx = BrainContext.create(project, host="codex", owner="main", session_id="s1")
    ledger = Ledger(project)
    store = IdempotencyStore(ledger, ctx.owner_scope)
    counter = {"n": 0}

    def effect():
        counter["n"] += 1
        import time

        time.sleep(0.15)
        return {"n": counter["n"]}

    results = []
    errors = []

    def worker():
        try:
            results.append(store.run("demo", "same", {"value": 1}, effect))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert counter["n"] == 1
    assert results == [{"n": 1}, {"n": 1}]


def test_delivered_timeout_preserves_attempt_and_prevents_new_dispatch(gateway, backend):
    gateway.plan_apply("p", "v1", **chain_plan())
    backend.producer = None
    original = backend.prompt
    def ambiguous(name, prompt):
        original(name, prompt)
        raise ConductorError("runtime_failed", "response lost after delivery")
    backend.prompt = ambiguous
    with pytest.raises(ConductorError) as caught:
        gateway.dispatch("d", "t1")
    assert caught.value.code == "dispatch_unknown"
    assert len(gateway.ledger.list_attempts("t1")) == 1
    with pytest.raises(ConductorError):
        gateway.dispatch("different-request", "t1")
    assert sum(len(w["prompts"]) for w in backend.workers.values()) == 1


def test_single_slot_is_reserved_before_external_prompt(gateway, backend):
    from tests.conftest import requirement, task
    gateway.plan_apply("p", "v1", [requirement()], [task("a", "A", ["req-1"]), task("b", "B", ["req-1"])], [])
    entered, release = threading.Event(), threading.Event()
    original = backend.prompt
    def delayed(name, text):
        entered.set()
        assert release.wait(5)
        return original(name, text)
    backend.prompt = delayed
    errors = []
    def first():
        try: gateway.dispatch("d-a", "a")
        except Exception as exc: errors.append(exc)
    thread = threading.Thread(target=first)
    thread.start()
    try:
        assert entered.wait(5)
        with pytest.raises(ConductorError) as caught:
            gateway.dispatch("d-b", "b")
        assert caught.value.code == "worker_busy"
    finally:
        release.set(); thread.join(5)
    assert not errors


def test_crash_before_prompt_is_reconciled_without_replay(gateway):
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.ledger.try_claim("t1", "crashed-owner", True)
    assert gateway.reconcile("t1")["tasks"][0]["status"] == "failed"
    assert gateway.ledger.latest_attempt("t1")["status"] == "failed"
