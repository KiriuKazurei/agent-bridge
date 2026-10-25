import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conductor.mcp_server import tool_specs
from conductor.models import load_schema, validate_delivery, validate_envelope, validate_schema

from tests.conftest import ok_delivery


def test_frozen_schemas_match_validators():
    envelope = {
        "task_id": "t1",
        "attempt_id": "t1-a1",
        "requirement_ids": ["req-1"],
        "goal": "目标",
        "scope": "src",
        "out_of_scope": "",
        "acceptance_criteria": ["有测试"],
        "executor": "dsh:profile=headless",
        "report_format": "CONDUCTOR_DELIVERY",
    }
    validate_envelope(envelope)
    validate_delivery(ok_delivery())
    for name in ("task_envelope.json", "delivery.json", "review_evidence.json"):
        schema = load_schema(name)
        assert schema["$schema"].startswith("https://json-schema.org/draft/2020-12")
        assert "title" in schema


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_BLOCK = re.compile(r"<!-- contract: ([A-Za-z_]+) -->\s*```json\s*(.*?)\s*```", re.S)
CONTRACTS = {tool["name"]: tool["inputSchema"] for tool in tool_specs()}
CONTRACTS.update(TaskEnvelope=load_schema("task_envelope.json"), Delivery=load_schema("delivery.json"))
EXAMPLES = CONTRACT_BLOCK.findall((ROOT / "docs/AGENT_PROTOCOL.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("contract,payload", EXAMPLES)
def test_agent_protocol_examples_match_runtime(contract, payload):
    validate_schema(CONTRACTS[contract], json.loads(payload), contract)


def test_portable_agent_skills_export_current_protocol():
    result = subprocess.run([sys.executable, str(ROOT / "scripts/sync-agent-skills.py"), "--check"],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(EXAMPLES) >= 1


def test_skill_protocol_plan_dispatch_delivery_review(tmp_path):
    """Run the documented shape through the real state machine in isolation."""
    from conductor.adapters.herdr import MemoryHerdrBackend
    from tests.conftest import make_gateway, make_project, write_delivery

    examples = [(name, json.loads(raw)) for name, raw in EXAMPLES]
    plan = next(body for name, body in examples if name == "conductor_plan_apply")
    backend = MemoryHerdrBackend()
    delivered = next(body for name, body in examples if name == "Delivery")
    backend.producer = lambda name, prompt: write_delivery(prompt, delivered)
    project = make_project(tmp_path)
    gateway = make_gateway(project, backend)
    # DSH mailbox is not invoked by this contract test; the shape is unchanged.
    for task in plan["tasks"]:
        task["executor"] = "dsh:profile=headless"
    gateway.plan_apply(**plan)
    gateway.dispatch("skill-dispatch-a", "task-a")
    assert gateway.status("task-a")["tasks"][0]["status"] == "completed"
    assert "task-b" not in gateway.graph_get()["ready"]
    gateway.review_start("skill-review-a", "task-a")
    evidence = [{"kind": "log", "path": str(project / "artifacts/pytest.txt")}]
    gateway.review_submit("skill-accept-a", "task-a", "accept", evidence, [])
    assert "task-b" in gateway.graph_get()["ready"]
