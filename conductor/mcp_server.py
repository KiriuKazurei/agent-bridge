"""Stdio MCP server. Newline JSON-RPC, with Content-Length accepted on input."""

from __future__ import annotations

import argparse
import json
import sys
import traceback

from conductor.context import BrainContext
from conductor.errors import ConductorError
from conductor.gateway import build_gateway
from conductor.models import load_schema, validate_schema

PROTOCOL = "2024-11-05"

TOOLS = [
    ("conductor_connect", "绑定当前主控。不返回能力令牌。", {}, []),
    ("conductor_describe", "返回能力、策略、执行器和已注册主控。", {}, []),
    (
        "conductor_requirement_list",
        "列出需求，以及是否可以标为 done。",
        {},
        [],
    ),
    (
        "conductor_requirement_upsert",
        "创建或更新一条需求。",
        {
            "request_id": {"type": "string"},
            "requirement_id": {"type": "string"},
            "title": {"type": "string"},
            "description": {"type": "string"},
            "priority": {"type": "string"},
            "status": {"type": "string"},
            "parent_id": {"type": ["string", "null"]},
        },
        ["request_id", "requirement_id", "title", "description", "priority", "status"],
    ),
    (
        "conductor_requirement_link_task",
        "把已有任务额外关联到需求。",
        {
            "request_id": {"type": "string"},
            "requirement_id": {"type": "string"},
            "task_id": {"type": "string"},
        },
        ["request_id", "requirement_id", "task_id"],
    ),
    (
        "conductor_plan_apply",
        "幂等写入需求、细粒度任务和依赖 DAG。",
        {
            "request_id": {"type": "string"},
            "plan_revision": {"type": "string"},
            "requirements": {"type": "array"},
            "tasks": {"type": "array"},
            "edges": {"type": "array"},
        },
        ["request_id", "plan_revision", "requirements", "tasks", "edges"],
    ),
    ("conductor_graph_get", "导出 DAG、就绪队列和拓扑序。", {}, []),
    (
        "conductor_dispatch",
        "把就绪任务派给执行器。立即返回，不等待模型做完。",
        {
            "request_id": {"type": "string"},
            "task_id": {"type": "string"},
            "executor_override": {"type": ["string", "null"]},
        },
        ["request_id", "task_id"],
    ),
    (
        "conductor_status",
        "读取任务状态，并同步 Herdr/执行器运行态。",
        {"task_id": {"type": "string"}},
        [],
    ),
    (
        "conductor_delivery_get",
        "读取最新可解析交付。",
        {"task_id": {"type": "string"}},
        ["task_id"],
    ),
    (
        "conductor_review_start",
        "指定验收者并进入 in_review。completed 不会自动变成 accepted。",
        {
            "request_id": {"type": "string"},
            "task_id": {"type": "string"},
            "reviewer_ref": {"type": ["string", "null"]},
        },
        ["request_id", "task_id"],
    ),
    (
        "conductor_review_submit",
        "提交 accept 或 reject。accept 必须带可核验证据。",
        {
            "request_id": {"type": "string"},
            "task_id": {"type": "string"},
            "decision": {"type": "string"},
            "evidence": {"type": "array"},
            "findings": {"type": "array"},
        },
        ["request_id", "task_id", "decision", "evidence", "findings"],
    ),
    (
        "conductor_rework",
        "验收失败后开一次新的 attempt，并受整改次数限制。",
        {"request_id": {"type": "string"}, "task_id": {"type": "string"}},
        ["request_id", "task_id"],
    ),
    (
        "conductor_cancel",
        "取消尚未 accepted 的任务。",
        {"request_id": {"type": "string"}, "task_id": {"type": "string"}},
        ["request_id", "task_id"],
    ),
    (
        "conductor_handoff",
        "把任务或整个项目的写权限交给另一个主控。",
        {
            "request_id": {"type": "string"},
            "to_host": {"type": "string"},
            "to_owner": {"type": "string"},
            "to_session_id": {"type": "string"},
            "task_id": {"type": ["string", "null"]},
        },
        ["request_id", "to_host", "to_owner", "to_session_id"],
    ),
    ("conductor_audit_export", "导出需求到验收的 Markdown 审计。", {}, []),
    ("conductor_wait", "有界等待原任务；超时不取消、不重新派发。",
     {"task_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
      "timeout_seconds": {"type": "integer"}}, ["task_ids"]),
    ("conductor_reconcile", "恢复观察原尝试，处理派发前崩溃；不会重派。",
     {"task_id": {"type": "string"}}, ["task_id"]),
    ("conductor_approval_inbox", "读取发给当前主控父聊天的审批。收到请求后向用户展示完整 action 并等待明确决定，不得自行批准。", {}, []),
    ("conductor_approval_decide", "仅在用户明确回复本次动作的允许/拒绝后提交决定；不代表原生已执行。禁止根据任务授权推断提权授权。",
     {"approval_id": {"type": "string"}, "fingerprint": {"type": "string"},
      "outcome": {"type": "string", "enum": ["allowed-once", "rejected"]},
      "user_reply": {"type": "string"}}, ["approval_id", "fingerprint", "outcome", "user_reply"]),
]


def tool_specs() -> list[dict]:
    specs = []
    for name, description, properties, required in TOOLS:
        properties = dict(properties)
        for key in ("requirements", "tasks", "edges", "evidence", "findings"):
            if key in properties:
                properties[key] = {"type": "array", "items": load_schema(key + ".json")}
        specs.append(
            {
                "name": name,
                "description": description,
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": properties,
                    "required": required,
                },
            }
        )
    return specs


class ConductorMcp:
    def __init__(self, gateway):
        self.gateway = gateway
        self._handlers = {
            "conductor_connect": self._connect,
            "conductor_describe": self._describe,
            "conductor_requirement_list": self._requirement_list,
            "conductor_requirement_upsert": self._requirement_upsert,
            "conductor_requirement_link_task": self._requirement_link,
            "conductor_plan_apply": self._plan_apply,
            "conductor_graph_get": self._graph,
            "conductor_dispatch": self._dispatch,
            "conductor_status": self._status,
            "conductor_delivery_get": self._delivery,
            "conductor_review_start": self._review_start,
            "conductor_review_submit": self._review_submit,
            "conductor_rework": self._rework,
            "conductor_cancel": self._cancel,
            "conductor_handoff": self._handoff,
            "conductor_audit_export": self._audit,
            "conductor_wait": lambda a: self.gateway.wait(a["task_ids"], a.get("timeout_seconds", 30)),
            "conductor_reconcile": lambda a: self.gateway.reconcile(a["task_id"]),
            "conductor_approval_inbox": self._approval_inbox,
            "conductor_approval_decide": self._approval_decide,
        }

    def _approval_inbox(self, _arguments):
        self.gateway._need_connect()
        return {"approvals": self.gateway.approvals.list(parent_brain_id=self.gateway.context.brain_id)}

    def _approval_decide(self, arguments):
        self.gateway._need_write()
        reply = arguments["user_reply"].strip()
        if not reply or len(reply) > 8192:
            raise ConductorError("invalid_args", "必须记录用户对本次动作的明确回复")
        return self.gateway.approvals.decide(arguments["approval_id"], arguments["fingerprint"], arguments["outcome"],
            actor={"kind": "parent-chat", "brain_id": self.gateway.context.brain_id, "user_reply": reply},
            parent_brain_id=self.gateway.context.brain_id)

    def handle(self, message: dict) -> dict | None:
        if not isinstance(message, dict):
            return _rpc_error(None, -32600, "invalid request")
        method = message.get("method")
        msg_id = message.get("id")
        if isinstance(method, str) and method.startswith("notifications/"):
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "conductor", "version": "0.2.0"},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tool_specs()}}
        if method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name")
            arguments = params.get("arguments") or {}
            return {"jsonrpc": "2.0", "id": msg_id, "result": self.call(name, arguments)}
        if msg_id is None:
            return None
        return _rpc_error(msg_id, -32601, f"unknown method: {method}")

    def call(self, name: str, arguments: dict) -> dict:
        handler = self._handlers.get(name)
        if handler is None:
            return _tool_error(ConductorError("invalid_args", f"未知工具: {name}"))
        try:
            _check_arguments(name, arguments)
            payload = handler(arguments)
            return {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": False,
            }
        except ConductorError as exc:
            return _tool_error(exc)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            return _tool_error(ConductorError("internal", str(exc)))

    def _connect(self, _arguments):
        return self.gateway.connect()

    def _describe(self, _arguments):
        return self.gateway.describe()

    def _requirement_list(self, _arguments):
        return self.gateway.requirement_list()

    def _requirement_upsert(self, arguments):
        fields = {key: arguments[key] for key in arguments if key != "request_id"}
        return self.gateway.requirement_upsert(arguments["request_id"], fields)

    def _requirement_link(self, arguments):
        return self.gateway.requirement_link_task(
            arguments["request_id"],
            arguments["requirement_id"],
            arguments["task_id"],
        )

    def _plan_apply(self, arguments):
        return self.gateway.plan_apply(
            arguments["request_id"],
            arguments["plan_revision"],
            arguments["requirements"],
            arguments["tasks"],
            arguments["edges"],
        )

    def _graph(self, _arguments):
        return self.gateway.graph_get()

    def _dispatch(self, arguments):
        return self.gateway.dispatch(
            arguments["request_id"],
            arguments["task_id"],
            arguments.get("executor_override"),
        )

    def _status(self, arguments):
        return self.gateway.status(arguments.get("task_id"))

    def _delivery(self, arguments):
        return self.gateway.delivery_get(arguments["task_id"])

    def _review_start(self, arguments):
        return self.gateway.review_start(
            arguments["request_id"],
            arguments["task_id"],
            arguments.get("reviewer_ref"),
        )

    def _review_submit(self, arguments):
        return self.gateway.review_submit(
            arguments["request_id"],
            arguments["task_id"],
            arguments["decision"],
            arguments["evidence"],
            arguments["findings"],
        )

    def _rework(self, arguments):
        return self.gateway.rework(arguments["request_id"], arguments["task_id"])

    def _cancel(self, arguments):
        return self.gateway.cancel(arguments["request_id"], arguments["task_id"])

    def _handoff(self, arguments):
        return self.gateway.handoff(
            arguments["request_id"],
            arguments["to_host"],
            arguments["to_owner"],
            arguments["to_session_id"],
            arguments.get("task_id"),
        )

    def _audit(self, _arguments):
        return self.gateway.audit_export()


def _check_arguments(name: str, arguments: dict) -> None:
    if not isinstance(arguments, dict):
        raise ConductorError("invalid_args", "arguments 必须是对象")
    spec = next(item for item in tool_specs() if item["name"] == name)
    schema = spec["inputSchema"]
    validate_schema(schema, arguments, name)
    extra = sorted(set(arguments) - set(schema["properties"]))
    if extra:
        raise ConductorError("unknown_field", "未知字段: " + ", ".join(extra))
    missing = [key for key in schema["required"] if key not in arguments]
    if missing:
        raise ConductorError("missing_field", "缺少字段: " + ", ".join(missing))


def _tool_error(exc: ConductorError) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(exc.to_dict(), ensure_ascii=False)}],
        "isError": True,
    }


def _rpc_error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def read_message(stdin) -> dict | None:
    while True:
        line = stdin.buffer.readline()
        if not line:
            return None
        if not line.strip():
            continue
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
            while True:
                header = stdin.buffer.readline()
                if header in (b"\r\n", b"\n"):
                    break
                if not header:
                    return None
            body = stdin.buffer.read(length)
            if not body:
                return None
            return json.loads(body.decode("utf-8"))
        return json.loads(line.decode("utf-8"))


def write_message(stdout, message: dict) -> None:
    data = json.dumps(message, ensure_ascii=False).encode("utf-8")
    stdout.buffer.write(data + b"\n")
    stdout.buffer.flush()


def serve(gateway) -> None:
    server = ConductorMcp(gateway)
    while True:
        try:
            message = read_message(sys.stdin)
        except json.JSONDecodeError:
            write_message(sys.stdout, _rpc_error(None, -32700, "parse error"))
            continue
        if message is None:
            return
        try:
            response = server.handle(message)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            msg_id = message.get("id") if isinstance(message, dict) else None
            response = _rpc_error(msg_id, -32603, "internal error")
        if response is not None:
            write_message(sys.stdout, response)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="conductor-mcp")
    parser.add_argument("--project", required=True)
    parser.add_argument("--host", default="codex")
    parser.add_argument("--owner", required=True)
    parser.add_argument("--role", default="brain")
    parser.add_argument("--session-binding", default="user_bound")
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--access", default="write", choices=["write", "project_read_only"])
    parser.add_argument("--herdr-bin", default=None)
    args = parser.parse_args(argv)
    context = BrainContext.create(
        args.project,
        host=args.host,
        owner=args.owner,
        role=args.role,
        session_binding=args.session_binding,
        session_id=args.session_id,
        access=args.access,
    )
    gateway = build_gateway(context)
    if args.herdr_bin:
        gateway.config.herdr_bin = args.herdr_bin
        herdr = gateway.registry.herdr
        if hasattr(herdr, "command"):
            herdr.command = [args.herdr_bin]
    serve(gateway)


if __name__ == "__main__":
    main()
