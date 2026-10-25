from conductor.errors import ConductorError
from conductor.planner import find_cycle, ready_ids, topo_sort
from conductor.state_machine import transition
import pytest

from tests.conftest import EVIDENCE, chain_plan, requirement, task, make_gateway


def test_cycle_and_topological_order():
    assert find_cycle(["t1", "t2"], [("t1", "t2")]) is None
    cycle = find_cycle(["t1", "t2"], [("t1", "t2"), ("t2", "t1")])
    assert cycle is not None
    assert cycle[0] == cycle[-1]

    tasks = [
        {"task_id": "t1", "status": "accepted"},
        {"task_id": "t2", "status": "pending"},
        {"task_id": "t3", "status": "pending"},
    ]
    edges = [
        {"from_task": "t1", "to_task": "t2", "edge_type": "blocks"},
        {"from_task": "t2", "to_task": "t3", "edge_type": "blocks"},
    ]
    assert ready_ids(tasks, edges) == ["t2"]
    assert topo_sort(tasks, edges) == ["t1", "t2", "t3"]


def test_soft_edge_does_not_block():
    tasks = [
        {"task_id": "t1", "status": "pending"},
        {"task_id": "t2", "status": "pending"},
    ]
    edges = [{"from_task": "t1", "to_task": "t2", "edge_type": "soft"}]
    assert ready_ids(tasks, edges) == ["t1", "t2"]


def test_illegal_transition():
    try:
        transition("completed", "accepted")
    except ConductorError as exc:
        assert exc.code == "illegal_transition"
    else:
        raise AssertionError("completed 不能直接进入 accepted")
    assert transition("completed", "in_review") == "in_review"


def test_cancelled_dependency_can_be_replaced_without_unlocking_before_acceptance(gateway):
    plan = chain_plan()
    plan["tasks"].append(task("replacement", "替代已作废任务", ["req-1"]))
    plan["edges"].append({"from_task": "t1", "to_task": "t2", "edge_type": "soft"})
    gateway.plan_apply("plan", "v1", **plan)
    gateway.dispatch("old-run", "t1")
    assert gateway.cancel("old-stop", "t1")["status"] == "cancelled"
    old_task, old_attempt = gateway.ledger.get_task("t1"), gateway.ledger.latest_attempt("t1")
    assert "t2" not in gateway.graph_get()["ready"]
    # An incremental plan is additive: omission alone never silently drops an edge.
    gateway.plan_apply("omitted-edges", "v2", [], [], [{"from_task": "t2", "to_task": "t3", "edge_type": "blocks"}])
    assert "t2" not in gateway.graph_get()["ready"]
    changed = gateway.dependencies_update("replace", "t2", ["t1"], ["replacement"], "旧任务已作废，改由替代任务提供交付")
    assert changed["status"] == "pending"
    assert gateway.dependencies_update("replace", "t2", ["t1"], ["replacement"], "旧任务已作废，改由替代任务提供交付") == changed
    assert len(gateway.ledger.dependency_changes()) == 1
    edges = gateway.graph_get()["edges"]
    assert {"from_task": "t1", "to_task": "t2", "edge_type": "soft"} in edges
    assert {"from_task": "t2", "to_task": "t3", "edge_type": "blocks"} in edges
    gateway.dispatch("replacement-run", "replacement")
    gateway.status("replacement")
    assert "t2" not in gateway.graph_get()["ready"]
    gateway.review_start("review-replacement", "replacement")
    gateway.review_submit("accept-replacement", "replacement", "accept", EVIDENCE, [])
    assert "t2" in gateway.graph_get()["ready"] and "t3" not in gateway.graph_get()["ready"]
    assert gateway.ledger.get_task("t1") == old_task
    assert gateway.ledger.latest_attempt("t1") == old_attempt
    assert "旧任务已作废，改由替代任务提供交付" in gateway.audit_export()["markdown"]
    assert gateway.dispatch("continue-t2", "t2")["status"] == "running"


def test_dependency_removal_is_explicit_and_does_not_remove_other_blockers(gateway):
    gateway.plan_apply("p", "v1", [requirement()],
        [task(name, name, ["req-1"]) for name in ("old", "required", "next")],
        [{"from_task": name, "to_task": "next", "edge_type": "blocks"} for name in ("old", "required")])
    gateway.cancel("stop", "old")
    result = gateway.dependencies_update("remove-old", "next", ["old", "required"], ["required"], "取消旧前置，保留真正依赖")
    assert result["status"] == "pending" and "next" not in gateway.graph_get()["ready"]
    assert gateway.dependencies_update("remove-all", "next", ["required"], [], "已确认该交付不再需要前置成果")["status"] == "ready"
    assert gateway.ledger.list_attempts("next") == []
    assert gateway.ledger.get_task("old")["status"] == "cancelled"


def test_dependency_conflicts_cycles_and_cancelled_new_sources_roll_back(gateway):
    gateway.plan_apply("p", "v1", **chain_plan())
    before = gateway.ledger.list_edges()
    for request, target, expected, desired, code in [
        ("stale", "t2", [], [], "dependency_conflict"),
        ("cycle", "t2", ["t1"], ["t3"], "cycle_detected"),
        ("missing", "t2", ["t1"], ["missing"], "not_found"),
        ("self", "t2", ["t1"], ["t2"], "invalid_args"),
    ]:
        with pytest.raises(ConductorError) as error:
            gateway.dependencies_update(request, target, expected, desired, "调整前核对")
        assert error.value.code == code
        assert gateway.ledger.list_edges() == before and gateway.ledger.dependency_changes() == []
    gateway.cancel("stop", "t1")
    with pytest.raises(ConductorError) as error:
        gateway.dependencies_update("new-cancelled", "t3", ["t2"], ["t1"], "不能把旧取消任务变成新前置")
    assert error.value.code == "dependency_cancelled"


def test_dependency_update_freezes_after_any_attempt_and_rechecks_readiness_before_dispatch(gateway, monkeypatch):
    gateway.plan_apply("p", "v1", **chain_plan())
    # Add a blocker after dispatch's initial read but before the transactional claim.
    gateway.plan_apply("independent", "v2", [], [task("other", "other", ["req-1"])], [])
    monkeypatch.setattr(gateway.workspaces, "preflight", lambda: gateway.dependencies_update(
        "before-claim-valid", "t1", [], ["other"], "增加真实前置，派发必须重新检查"))
    with pytest.raises(ConductorError) as error:
        gateway.dispatch("dependency-race", "t1")
    assert error.value.code == "not_ready" and not gateway.ledger.latest_attempt("t1")
    monkeypatch.setattr(gateway.workspaces, "preflight", lambda: None)
    gateway.dispatch("run-other", "other")
    with pytest.raises(ConductorError) as error:
        gateway.dependencies_update("frozen", "other", [], [], "不能改已执行任务")
    assert error.value.code == "dependency_frozen"


@pytest.mark.parametrize("reserved", ["claim", "attempt"])
def test_ready_task_with_reservation_or_prior_attempt_cannot_rewrite_dependencies(gateway, reserved):
    gateway.plan_apply("p", "v1", **chain_plan())
    if reserved == "claim":
        gateway.ledger._conn.execute("UPDATE tasks SET dispatch_claim='reserved' WHERE task_id='t1'")
        gateway.ledger._conn.commit()
    else:
        gateway.ledger.insert_attempt({"attempt_id": "t1-a1", "task_id": "t1", "seq": 1,
                                      "executor_ref": "dsh:profile=headless", "status": "queued"})
    with pytest.raises(ConductorError) as error:
        gateway.dependencies_update("remove", "t1", [], [], "即使 ready 也不改已有尝试或派发占位")
    assert error.value.code == "dependency_frozen" and gateway.ledger.dependency_changes() == []


def test_cancelling_source_keeps_dependency_until_worker_settles(gateway, backend):
    backend.producer = None
    gateway.plan_apply("p", "v1", **chain_plan())
    gateway.dispatch("run", "t1")
    backend.cancel = lambda _: None
    assert gateway.cancel("stop", "t1")["status"] == "cancelling"
    with pytest.raises(ConductorError) as error:
        gateway.dependencies_update("too-early", "t2", ["t1"], [], "旧任务作废但仍在排空")
    assert error.value.code == "dependency_source_busy"
    next(iter(backend.workers.values()))["status"] = "idle"
    assert gateway.status("t1")["tasks"][0]["status"] == "cancelled"
    assert gateway.dependencies_update("after-drain", "t2", ["t1"], [], "原执行排空后撤销")["status"] == "ready"


def test_dependency_updates_compare_and_swap_across_connections(project):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    first = make_gateway(project)
    second = make_gateway(project)
    first.plan_apply("p", "v1", **chain_plan())
    first.cancel("stop", "t1")
    barrier = threading.Barrier(2)

    def update(gateway, request):
        barrier.wait()
        try:
            return gateway.dependencies_update(request, "t2", ["t1"], [], "显式撤销已作废依赖")["status"]
        except ConductorError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda args: update(*args), [(first, "change-a"), (second, "change-b")]))
    assert sorted(results) == ["dependency_conflict", "ready"]
    assert len(first.ledger.dependency_changes()) == 1
