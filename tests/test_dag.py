from conductor.errors import ConductorError
from conductor.planner import find_cycle, ready_ids, topo_sort
from conductor.state_machine import transition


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
