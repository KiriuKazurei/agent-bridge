from conductor.models import load_schema, validate_delivery, validate_envelope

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
