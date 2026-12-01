"""Stdio MCP server. Newline JSON-RPC, with Content-Length accepted on input."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

from conductor import __version__
from conductor.codex_models import discover_codex_models
from conductor.context import PARENT_HOSTS, BrainContext
from conductor.errors import ConductorError
from conductor.gateway import build_gateway
from conductor.mailbox_worker import worker_claim, worker_complete, worker_inbox
from conductor.models import load_schema, validate_schema
from conductor.runtime import RUNTIME_TOOLS, RUNTIME_NAMES

PROTOCOL = "2024-11-05"

TOOLS = [*RUNTIME_TOOLS,
    ("conductor_connect", "全局入口首次调用必须提供当前项目绝对路径 project_path 和真实父聊天 session_id。host 省略时为 codex；Cursor 主控传 host=cursor；Antigravity 主控传 host=antigravity。绑定后不可切换项目、host 或会话。固定项目入口可用空参数。Cursor/Antigravity 聊天 ID 与 DSH 父会话 ID 不是同一个身份。", {
        "project_path": {"type": "string"}, "session_id": {"type": "string"},
        "owner": {"type": "string"}, "host": {"type": "string", "enum": ["codex", "cursor", "antigravity", "dsh", "pi", "workbuddy"]}}, []),
    ("conductor_describe", "返回能力、策略、执行器和已注册主控。", {}, []),
    ("conductor_agent_probe", "读取项目后台定期采样的主控原生会话、执行器进程和输出进展。包含采样时间与过期状态。", {}, []),
    ("conductor_dsh_configure", "保存当前项目的 DSH 原生父会话和明确选定的 provider/model；不派发任务，不修改其他项目。", {
        "session_id": {"type": "string", "minLength": 1},
        "provider": {"type": "string", "minLength": 1},
        "model": {"type": "string", "minLength": 1},
        "reasoning_effort": {"type": ["string", "null"]}}, ["session_id", "provider", "model"]),
    ("conductor_codex_models", "列出当前本机 Codex 可用模型、第三方注入目录（model_catalog_json / models_cache.json）与已配置的 model_providers / profiles，方便主控（如 Antigravity）在派发给 Codex 执行器时手动选择模型。", {
        "include_hidden": {"type": "boolean"},
        "fetch_remote": {"type": "boolean"},
        "provider": {"type": "string"}}, []),
    ("conductor_codex_configure", "保存当前项目的 Codex 执行器默认路由（model / provider / reasoning_effort / exec_mode / sandbox）；不派发任务，不修改 Codex 全局配置。", {
        "model": {"type": "string"},
        "provider": {"type": "string"},
        "reasoning_effort": {"type": "string"},
        "exec_mode": {"type": "string", "enum": ["auto", "cli", "mailbox"]},
        "sandbox": {"type": "string", "enum": ["", "read-only", "workspace-write", "danger-full-access"]}}, []),
    ("conductor_config_reload", "热重载 Codex 模型、Provider、推理强度、执行模式和沙箱配置。其他执行策略变更需等待项目空闲。返回生效和磁盘 revision。", {}, []),
    ("conductor_configure", "显式设置未来执行策略并安全刷新；不修改已有任务预算，不启动任务。", {
        "workspace_mode": {"type": "string", "enum": ["worktree", "shared"]},
        "single_active_worker": {"type": "boolean"}, "max_active_workers": {"type": "integer", "minimum": 1, "maximum": 32},
        "infra_retry_limit": {"type": "integer", "minimum": 0, "maximum": 20}}, []),
    ("conductor_retry", "为已排空的基础设施失败准备一次有界重试；遵守退避、独立预算和任务所有权，不自动派发，不消耗代码整改次数。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"},
        "expected_attempt_id": {"type": "string"}}, ["request_id", "task_id", "expected_attempt_id"]),
    ("conductor_failure_reassess", "对当前已排空、零工具调用且无审批的失败保存可审计重评估；保留原始状态/分类，绑定当前证据和配置。不创建尝试、不派发、不增加预算，普通 403 不直接放行。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"}, "expected_attempt_id": {"type": "string"},
        "reason": {"type": "string", "minLength": 1}}, ["request_id", "task_id", "expected_attempt_id", "reason"]),
    ("conductor_resume", "把已明确取消且排空、无待审批的任务准备为新的 ready 尝试。保留旧尝试和两类预算，不自动派发，不把取消伪装成失败或零工具调用。必须记录用户明确授权原文；共享或单写入时拒绝其他活跃执行。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"},
        "expected_attempt_id": {"type": ["string", "null"]},
        "reason": {"type": "string", "minLength": 1, "maxLength": 8192},
        "user_reply": {"type": "string", "minLength": 1, "maxLength": 8192}},
        ["request_id", "task_id", "reason", "user_reply"]),
    ("conductor_retry_authorize", "仅在用户明确追加基础设施重试预算后调用，记录本次授权原文；禁止根据普通修复授权自行追加，不启动模型。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"},
        "additional_attempts": {"type": "integer", "minimum": 1, "maximum": 10},
        "user_reply": {"type": "string", "minLength": 1}}, ["request_id", "task_id", "additional_attempts", "user_reply"]),
    ("conductor_rework_authorize", "仅在用户明确授权更多质量整改或持续重试后，记录原文为当前任务追加1-10次额度。保留已有次数、基础设施额度和尝试，不自动执行。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"},
        "additional_attempts": {"type": "integer", "minimum": 1, "maximum": 10},
        "user_reply": {"type": "string", "minLength": 1}}, ["request_id", "task_id", "additional_attempts", "user_reply"]),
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
    ("conductor_dependencies_update", "显式替换一个从未派发任务的全部硬依赖；expected_blockers 必须匹配现有集合，空 blockers 表示明确撤销。保留软边与取消历史，验证所有权、排空及无环并记审计；不复活旧任务、不创建尝试或增加预算。", {
        "request_id": {"type": "string"}, "task_id": {"type": "string"},
        "expected_blockers": {"type": "array", "items": {"type": "string"}, "maxItems": 1024},
        "blockers": {"type": "array", "items": {"type": "string"}, "maxItems": 1024},
        "reason": {"type": "string", "minLength": 1, "maxLength": 8192}},
        ["request_id", "task_id", "expected_blockers", "blockers", "reason"]),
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
    ("conductor_worker_inbox", "桌面端执行器（Cursor / Antigravity / Codex）拉取待执行邮箱任务队列，并刷新本地在线心跳。",
     {"harness": {"type": "string", "enum": ["cursor", "antigravity", "codex"]},
      "include_claimed": {"type": "boolean"}}, ["harness"]),
    ("conductor_worker_claim", "桌面端执行器认领指定邮箱尝试，返回完整任务 prompt、cwd 与期望模型。",
     {"harness": {"type": "string", "enum": ["cursor", "antigravity", "codex"]},
      "attempt_id": {"type": "string"}}, ["harness", "attempt_id"]),
    ("conductor_worker_complete", "桌面端执行器在写完 delivery.json（及图片/视频产物）后回报完成或失败，供主控收取交付。",
     {"harness": {"type": "string", "enum": ["cursor", "antigravity", "codex"]},
      "attempt_id": {"type": "string"},
      "status": {"type": "string", "enum": ["completed", "failed", "cancelled"]},
      "error": {"type": "string"}}, ["harness", "attempt_id", "status"]),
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
    def __init__(self, gateway=None):
        self.gateway = gateway
        self._handlers = {
            "conductor_connect": self._connect,
            "conductor_describe": self._describe,
            "conductor_agent_probe": self._agent_probe,
            "conductor_dsh_configure": self._dsh_configure,
            "conductor_codex_models": self._codex_models,
            "conductor_codex_configure": self._codex_configure,
            "conductor_config_reload": lambda _: self.gateway.configure(),
            "conductor_configure": lambda arguments: self.gateway.configure(arguments),
            "conductor_retry": lambda arguments: self.gateway.retry(**arguments),
            "conductor_resume": lambda arguments: self.gateway.resume(**arguments),
            "conductor_failure_reassess": lambda arguments: self.gateway.failure_reassess(**arguments),
            "conductor_retry_authorize": lambda arguments: self.gateway.retry_authorize(**arguments),
            "conductor_rework_authorize": lambda arguments: self.gateway.rework_authorize(**arguments),
            "conductor_requirement_list": self._requirement_list,
            "conductor_requirement_upsert": self._requirement_upsert,
            "conductor_requirement_link_task": self._requirement_link,
            "conductor_plan_apply": self._plan_apply,
            "conductor_graph_get": self._graph,
            "conductor_dependencies_update": lambda arguments: self.gateway.dependencies_update(**arguments),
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
            "conductor_worker_inbox": self._worker_inbox,
            "conductor_worker_claim": self._worker_claim,
            "conductor_worker_complete": self._worker_complete,
        }

    def _worker_inbox(self, arguments):
        self.gateway._need_connect()
        return worker_inbox(self.gateway, arguments["harness"], include_claimed=bool(arguments.get("include_claimed", False)))

    def _worker_claim(self, arguments):
        self.gateway._need_connect()
        return worker_claim(self.gateway, arguments["harness"], arguments["attempt_id"])

    def _worker_complete(self, arguments):
        self.gateway._need_connect()
        return worker_complete(
            self.gateway,
            arguments["harness"],
            arguments["attempt_id"],
            arguments["status"],
            error=arguments.get("error", ""),
        )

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
                    "serverInfo": {"name": "conductor", "version": __version__},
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
        if name in RUNTIME_NAMES:
            return _tool_error(ConductorError("supervisor_required", "重启控制由 Conductor stdio supervisor 承载"))
        handler = self._handlers.get(name)
        if handler is None:
            return _tool_error(ConductorError("invalid_args", f"未知工具: {name}"))
        try:
            _check_arguments(name, arguments)
            if self.gateway is None and name not in {"conductor_connect", "conductor_describe", "conductor_codex_models"}:
                raise ConductorError("session_unbound", "先用 conductor_connect 绑定当前项目绝对路径和真实父聊天 session_id")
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

    def _connect(self, arguments):
        if self.gateway is None:
            project = arguments.get("project_path", "")
            session = arguments.get("session_id", "").strip()
            if not project or not Path(project).is_absolute() or not session:
                raise ConductorError("session_unbound", "全局入口需要 project_path 绝对路径及当前真实父聊天 session_id")
            host = arguments.get("host") or "codex"
            if host not in PARENT_HOSTS:
                raise ConductorError("invalid_args", f"未知 host: {host}")
            context = BrainContext.create(project, host=host, owner=arguments.get("owner", session), session_id=session)
            gateway = build_gateway(context)
            result = gateway.connect()
            self.gateway = gateway
            return result
        context = self.gateway.context
        if (("project_path" in arguments and Path(arguments["project_path"]).resolve() != context.project_path)
                or ("session_id" in arguments and arguments["session_id"] != context.session_id)
                or ("owner" in arguments and arguments["owner"] != context.owner)
                or ("host" in arguments and arguments["host"] != context.host)):
            raise ConductorError("binding_mismatch", "本 MCP 进程已绑定其他项目或父聊天；不能切换身份")
        return self.gateway.connect()

    def _describe(self, _arguments):
        if self.gateway is None:
            return {"server": "conductor", "version": __version__, "mode": "global", "connected": False,
                    "brain": None, "next": "conductor_connect(project_path=当前项目绝对路径, session_id=当前真实父聊天 ID)；Cursor 传 host=cursor，Antigravity 传 host=antigravity，省略 host 时为 codex。不要把 DSH 父会话 ID 当作父聊天 ID"}
        return self.gateway.describe()

    def _dsh_configure(self, arguments):
        values = {"dsh_session_id": arguments["session_id"], "dsh_provider": arguments["provider"], "dsh_model": arguments["model"]}
        if "reasoning_effort" in arguments:
            values["dsh_reasoning_effort"] = arguments["reasoning_effort"]
        result = self.gateway.configure(values)
        return {"project_path": str(self.gateway.context.project_path), **arguments,
                "configuration": result["configuration"], "availability": self.gateway.registry.desktop.availability()}

    def _agent_probe(self, _arguments):
        self.gateway._need_connect()
        return self.gateway.agent_probe.latest()

    def _codex_models(self, arguments):
        from conductor.config import load_or_create_config
        cfg = load_or_create_config(self.gateway.ledger.root / "config.toml") if self.gateway is not None else None
        return discover_codex_models(
            include_hidden=bool(arguments.get("include_hidden", False)),
            fetch_remote=bool(arguments.get("fetch_remote", False)),
            provider_filter=str(arguments.get("provider") or "").strip(),
            config=cfg,
        )

    def _codex_configure(self, arguments):
        mapping = {
            "model": "codex_default_model",
            "provider": "codex_default_provider",
            "reasoning_effort": "codex_reasoning_effort",
            "exec_mode": "codex_exec_mode",
            "sandbox": "codex_sandbox",
        }
        values = {mapping[k]: arguments[k] for k in mapping if k in arguments}
        result = self.gateway.configure(values)
        return {
            "project_path": str(self.gateway.context.project_path),
            "codex_route": result["codex_route"],
            "configuration": result["configuration"],
            "availability": self.gateway.registry.codex.availability(),
        }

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
    from conductor.controller_presence import ControllerPresence
    server = ConductorMcp(gateway)
    presence = ControllerPresence()
    probe = None
    try:
        while True:
            try:
                message = read_message(sys.stdin)
            except json.JSONDecodeError:
                write_message(sys.stdout, _rpc_error(None, -32700, "parse error"))
                continue
            if message is None:
                return
            params = message.get('params', {}) if isinstance(message, dict) else {}
            tool = params.get('name', '') if isinstance(message, dict) and isinstance(params, dict) and message.get('method') == 'tools/call' else ''
            if tool:
                presence.begin(tool if tool in server._handlers else 'unknown_tool')
            try:
                response = server.handle(message)
                if server.gateway is not None and server.gateway.connected:
                    presence.bind(server.gateway.context.public())
                    if probe is None:
                        probe = server.gateway.agent_probe
                        probe.start()
                    if tool and os.environ.get("CONDUCTOR_DESKTOP_AUTOSTART", "1") != "0":
                        from conductor.desktop_launcher import ensure_desktop
                        try:
                            ensure_desktop(server.gateway)
                        except (OSError, ValueError) as exc:
                            print(f"Conductor desktop: {exc}", file=sys.stderr)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                msg_id = message.get("id") if isinstance(message, dict) else None
                response = _rpc_error(msg_id, -32603, "internal error")
            if response is not None:
                write_message(sys.stdout, response)
            if tool:
                presence.end()
    finally:
        if probe is not None:
            probe.close()
        presence.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="conductor-mcp")
    parser.add_argument("--project")
    parser.add_argument("--host", default="codex")
    parser.add_argument("--owner")
    parser.add_argument("--role", default="brain")
    parser.add_argument("--session-binding", default="user_bound")
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--access", default="write", choices=["write", "project_read_only"])
    parser.add_argument("--herdr-bin", default=None)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.project is None:
        if (args.owner or args.session_id or args.herdr_bin or args.host != "codex"
                or args.role != "brain" or args.session_binding != "user_bound" or args.access != "write"):
            parser.error("固定身份参数需要 --project；全局模式由 conductor_connect 首次绑定")
        if args.worker:
            serve(None)
        else:
            from conductor.mcp_supervisor import serve_supervised
            serve_supervised(sys.argv[1:] if argv is None else argv)
        return
    if not args.owner:
        parser.error("--project 模式需要 --owner")
    if not args.worker:
        from conductor.mcp_supervisor import serve_supervised
        serve_supervised(sys.argv[1:] if argv is None else argv)
        return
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
