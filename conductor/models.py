"""Shared constants, canonical JSON, and schema checks bound to schemas/."""

from __future__ import annotations

import hashlib
import json
import re
from importlib.resources import files
from datetime import datetime, timezone
from pathlib import Path

from conductor.errors import ConductorError

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = files("conductor").joinpath("schemas")

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
PRIORITIES = {"p0", "p1", "p2", "p3"}
REQUIREMENT_STATUSES = {"draft", "active", "done", "cancelled"}

ACTIVE_RUNTIME = {"dispatched", "running", "blocked", "cancelling"}
TERMINAL_TASK = {"accepted", "cancelled"}

DELIVERY_BEGIN = "CONDUCTOR_DELIVERY"
DELIVERY_END = "END_CONDUCTOR_DELIVERY"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_hash(obj) -> str:
    return hashlib.sha256(dumps(obj).encode("utf-8")).hexdigest()


def load_schema(name: str) -> dict:
    path = SCHEMA_DIR / name
    return json.loads(path.read_text(encoding="utf-8"))


def check_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ConductorError("invalid_args", f"{label} 必须是 1-64 位字母数字及 ._-")
    return value


def check_request_id(value: str) -> str:
    if not isinstance(value, str) or not REQUEST_RE.fullmatch(value):
        raise ConductorError("request_id_required", "request_id 必须是 1-80 位字母数字及 ._-:")
    return value


def _type_ok(schema: dict, data) -> bool:
    types = schema.get("type")
    if types is None:
        return True
    if isinstance(types, str):
        types = [types]
    checks = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    return any(checks[item](data) for item in types)


def validate_schema(schema: dict, data, label: str) -> None:
    if not _type_ok(schema, data):
        raise ConductorError("invalid_args", f"{label} 类型不符合 schema")
    if "enum" in schema and data not in schema["enum"]:
        raise ConductorError("invalid_args", f"{label} 不在允许枚举内")
    if data is None:
        return
    if isinstance(data, str) and "minLength" in schema and len(data) < schema["minLength"]:
        raise ConductorError("invalid_args", f"{label} 过短")
    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            raise ConductorError("invalid_args", f"{label} 不能小于 {schema['minimum']}")
        if "maximum" in schema and data > schema["maximum"]:
            raise ConductorError("invalid_args", f"{label} 不能大于 {schema['maximum']}")
    if isinstance(data, dict):
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(data) - set(props))
            if extra:
                raise ConductorError("unknown_field", f"{label} 含未知字段: {', '.join(extra)}")
        for key in schema.get("required", []):
            if key not in data:
                raise ConductorError("missing_field", f"{label}.{key}")
        for key, prop in props.items():
            if key in data:
                validate_schema(prop, data[key], f"{label}.{key}")
    if isinstance(data, list):
        if "minItems" in schema and len(data) < schema["minItems"]:
            raise ConductorError("invalid_args", f"{label} 至少需要 {schema['minItems']} 项")
        if "maxItems" in schema and len(data) > schema["maxItems"]:
            raise ConductorError("invalid_args", f"{label} 最多允许 {schema['maxItems']} 项")
        item_schema = schema.get("items")
        if item_schema:
            for index, item in enumerate(data):
                validate_schema(item_schema, item, f"{label}[{index}]")


def validate_delivery(data: dict) -> dict:
    validate_schema(load_schema("delivery.json"), data, "delivery")
    return data


def validate_envelope(data: dict) -> dict:
    validate_schema(load_schema("task_envelope.json"), data, "task_envelope")
    return data


def validate_evidence(data) -> list:
    validate_schema(load_schema("review_evidence.json"), data, "evidence")
    for index, item in enumerate(data):
        kind = item["kind"]
        if kind == "command":
            if not item.get("command"):
                raise ConductorError("evidence_invalid", f"evidence[{index}] 缺少 command")
            if "exit_code" in item and not isinstance(item["exit_code"], int):
                raise ConductorError("evidence_invalid", f"evidence[{index}].exit_code 必须是整数")
        if kind in {"log", "diff", "artifact"} and not item.get("path"):
            raise ConductorError("evidence_invalid", f"evidence[{index}] 缺少 path")
    return data


def evidence_is_verifiable(items: list) -> bool:
    for item in items:
        if item["kind"] == "command" and item.get("exit_code") == 0 and item.get("command"):
            return True
        if item["kind"] in {"log", "diff", "artifact"} and item.get("path"):
            return True
    return False
