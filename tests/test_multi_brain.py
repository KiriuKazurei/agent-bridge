from conductor.errors import ConductorError

from tests.conftest import EVIDENCE, chain_plan, make_backend, make_gateway
import pytest


def test_read_only_and_handoff(project):
    owner = make_gateway(project, make_backend())
    owner.plan_apply("plan-1", "rev-1", **chain_plan())
    reader = make_gateway(
        project,
        make_backend(),
        host="dsh",
        owner="observer",
        session_id="read-1",
        access="project_read_only",
    )
    assert reader.graph_get()["ready"] == ["t1"]
    try:
        reader.dispatch("nope", "t1")
    except ConductorError as exc:
        assert exc.code == "access_denied"
    else:
        raise AssertionError("只读主控不能派发")

    other = make_gateway(
        project,
        make_backend(),
        host="dsh",
        owner="second",
        session_id="write-2",
        access="write",
    )
    try:
        other.dispatch("stolen", "t1")
    except ConductorError as exc:
        assert exc.code == "not_owner"
    else:
        raise AssertionError("没有 handoff 不能派发")

    owner.handoff("hand-1", "dsh", "second", "write-2", "t1")
    dispatched = other.dispatch("taken", "t1")
    assert dispatched["status"] == "running"
    other.status("t1")
    other.review_start("rev-start", "t1")
    accepted = other.review_submit("rev-ok", "t1", "accept", EVIDENCE, [])
    assert accepted["status"] == "accepted"
    markdown = reader.audit_export()["markdown"]
    assert "Handoff" in markdown
    assert "t1" in markdown


def test_requirement_cannot_close_early(gateway):
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    try:
        gateway.requirement_upsert(
            "too-early",
            {
                "requirement_id": "req-1",
                "title": "需求",
                "description": "需求",
                "priority": "p1",
                "status": "done",
            },
        )
    except ConductorError as exc:
        assert exc.code == "requirement_open_tasks"
    else:
        raise AssertionError("任务没验收完不能关闭需求")
    assert gateway.requirement_list()["requirements"][0]["closable"] is False


def test_cancel_running_task(gateway):
    gateway.plan_apply("plan-1", "rev-1", **chain_plan())
    gateway.dispatch("run-t1", "t1")
    cancelled = gateway.cancel("stop", "t1")
    assert cancelled["status"] == "cancelled"
    try:
        gateway.dispatch("again", "t1")
    except ConductorError as exc:
        assert exc.code == "not_ready"
    else:
        raise AssertionError("已取消任务不能再派发")


def test_other_brain_cannot_replan_and_handoff_revokes_previous_owner(project):
    owner = make_gateway(project)
    owner.plan_apply("p", "v1", **chain_plan())
    other = make_gateway(project, owner="other", session_id="other")
    body = chain_plan(); body["tasks"][1]["title"] = "stolen"
    with pytest.raises(ConductorError) as caught:
        other.plan_apply("steal", "v2", **body)
    assert caught.value.code == "not_owner"
    owner.handoff("h", "codex", "other", "other", "t1")
    with pytest.raises(ConductorError):
        owner.dispatch("old-owner", "t1")


def test_unstarted_ready_tasks_can_be_replanned(gateway):
    gateway.plan_apply("p", "v1", **chain_plan())
    body = chain_plan(); body["tasks"][0]["title"] = "revised before dispatch"
    gateway.plan_apply("p2", "v2", **body)
    assert gateway.ledger.get_task("t1")["title"] == "revised before dispatch"


def test_dependency_updates_require_downstream_and_upstream_ownership(project):
    owner = make_gateway(project)
    owner.plan_apply("p", "v1", **chain_plan())
    owner.cancel("stop", "t1")
    reader = make_gateway(project, session_id="reader", access="project_read_only")
    other = make_gateway(project, owner="other", session_id="other")
    for gateway, code in ((reader, "access_denied"), (other, "not_owner")):
        with pytest.raises(ConductorError) as error:
            gateway.dependencies_update("remove", "t2", ["t1"], [], "撤销旧依赖")
        assert error.value.code == code
    owner.handoff("h-target", "codex", "other", "other", "t2")
    with pytest.raises(ConductorError) as error:
        other.dependencies_update("remove-owned-target", "t2", ["t1"], [], "只有下游所有权仍不足")
    assert error.value.code == "not_owner"
    owner.handoff("h-source", "codex", "other", "other", "t1")
    assert other.dependencies_update("remove-after-handoff", "t2", ["t1"], [], "已获得双方交接")["status"] == "ready"
