import threading

from conductor.errors import ConductorError
from conductor.idempotency import IdempotencyStore
from conductor.models import payload_hash

from tests.conftest import chain_plan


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
