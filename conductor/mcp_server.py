"""Lean Stdio MCP Server for Agent Bridge v2 (9 focused tools, zero defensive bloat)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from conductor import __version__
from conductor.errors import BridgeError
from conductor.executors import ExecutorManager, SUPPORTED_HOSTS
from conductor.lifecycle import normalize_lifecycle, reconcile_active
from conductor.probe import ActiveProbe
from conductor.projects import record_project
from conductor.store import ACTIVE_TASK_STATUSES, BridgeStore

PROTOCOL = "2024-11-05"

TOOLS: list[tuple[str, str, dict[str, Any], list[str]]] = [
    (
        "bridge_dispatch",
        "派发任务给指定执行端（Codex / Cursor / Claude Code / Antigravity），支持 CLI 直拉或 MCP 托管，直接返回 task_id 与路由信息。",
        {
            "prompt": {"type": "string", "description": "要交给执行端完成的任务指令"},
            "executor": {
                "type": "string",
                "enum": list(SUPPORTED_HOSTS),
                "description": "目标执行端宿主",
            },
            "title": {"type": "string", "description": "可选任务标题"},
            "mode": {
                "type": "string",
                "enum": ["auto", "cli", "mcp"],
                "description": "执行方式：auto（有 CLI 优先直拉，否则走 MCP）、cli 或 mcp",
            },
            "model": {"type": "string", "description": "目标执行端模型名（如 gpt-5.4、claude-sonnet-4-5、grok-4）"},
            "provider": {"type": "string", "description": "可选执行端 provider（如 Codex 的第三方中转 provider）"},
            "reasoning_effort": {"type": "string", "description": "可选推理强度（如 low / medium / high / xhigh）"},
            "sandbox": {"type": "string", "description": "可选 Codex sandbox 模式（留空沿用本机默认配置）"},
            "cwd": {"type": "string", "description": "可选执行目录（默认直接使用项目根目录）"},
            "project_path": {"type": "string", "description": "项目目录绝对路径（省略则沿用当前项目）"},
            "caller_host": {
                "type": "string",
                "enum": list(SUPPORTED_HOSTS),
                "description": "发派端宿主（用于路由展示）",
            },
            "caller_model": {"type": "string", "description": "发派端当前使用的模型名（用于在路由页展示谁指挥谁）"},
            "caller_session_id": {"type": "string", "description": "可选发派端会话 ID（用于探针检测发派端活跃态）"},
            "lifecycle": {
                "type": "string",
                "enum": ["attached", "detached"],
                "description": "任务生命周期：attached（默认，跟随当前 MCP 实例，关闭即停止）或 detached（长任务，宿主重载后继续运行）",
            },
        },
        ["prompt", "executor"],
    ),
    (
        "bridge_status",
        "查询任务列表，或查看指定 task_id 的实时状态、结果、探针活跃度与最新日志尾部。",
        {
            "task_id": {"type": "string", "description": "可选任务 ID；不传则列出最近任务"},
            "status": {
                "type": "string",
                "enum": ["queued", "running", "completed", "failed", "cancelled"],
                "description": "可选按状态筛选任务列表",
            },
            "tail_lines": {"type": "integer", "minimum": 1, "maximum": 2000, "description": "单任务查询时返回的日志尾部行数"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "列表模式最多返回条数"},
            "project_path": {"type": "string"},
        },
        [],
    ),
    (
        "bridge_wait",
        "有界等待一个或多个任务结束；超时不取消任务，直接返回最新状态、结果与探针活跃信息。",
        {
            "task_ids": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string"},
                "description": "要等待的任务 ID 列表",
            },
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300, "description": "最长等待秒数（默认 30）"},
            "project_path": {"type": "string"},
        },
        ["task_ids"],
    ),
    (
        "bridge_cancel",
        "立即中止指定任务：CLI 模式直接终止整个子进程树，MCP 模式立即标记取消。",
        {
            "task_id": {"type": "string"},
            "project_path": {"type": "string"},
        },
        ["task_id"],
    ),
    (
        "bridge_probe",
        "通过探针主动获取发派端和执行端的进度、进程存活、输出活跃情况及模型路由概览。",
        {
            "fresh": {"type": "boolean", "description": "是否立即执行一次全新采样（默认 true）"},
            "project_path": {"type": "string"},
        },
        [],
    ),
    (
        "bridge_models",
        "查看各执行端 CLI/MCP 可用状态，以及本机 Codex 可用模型、第三方注入模型与 Provider 列表。",
        {
            "provider": {"type": "string", "description": "可选按 provider 过滤 Codex 模型"},
            "include_hidden": {"type": "boolean"},
            "fetch_remote": {"type": "boolean"},
            "project_path": {"type": "string"},
        },
        [],
    ),
    (
        "worker_poll",
        "【MCP 执行端】刷新执行端在线心跳并拉取待执行任务（默认自动认领队列首条任务）。",
        {
            "host": {"type": "string", "enum": list(SUPPORTED_HOSTS), "description": "当前执行端宿主"},
            "model": {"type": "string", "description": "当前执行端使用的模型名"},
            "session_id": {"type": "string", "description": "当前执行端会话 ID"},
            "claim": {"type": "boolean", "description": "是否直接认领下一条 queued 任务（默认 true）"},
            "project_path": {"type": "string"},
        },
        ["host"],
    ),
    (
        "worker_progress",
        "【MCP 执行端】汇报正在执行的任务进度摘要并刷新在线心跳。",
        {
            "task_id": {"type": "string"},
            "progress": {"type": "string", "description": "当前进度或阶段描述"},
            "host": {"type": "string", "enum": list(SUPPORTED_HOSTS)},
            "model": {"type": "string"},
            "session_id": {"type": "string"},
            "project_path": {"type": "string"},
        },
        ["task_id", "progress"],
    ),
    (
        "worker_complete",
        "【MCP 执行端】提交任务最终结果（completed 或 failed），直接传文本结果即可。",
        {
            "task_id": {"type": "string"},
            "status": {"type": "string", "enum": ["completed", "failed"]},
            "result": {"type": "string", "description": "完成结果摘要或输出内容"},
            "error": {"type": "string", "description": "失败时的错误信息"},
            "project_path": {"type": "string"},
        },
        ["task_id", "status"],
    ),
]


def tool_specs() -> list[dict[str, Any]]:
    return [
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
        for name, description, properties, required in TOOLS
    ]


class _ProjectBundle:
    def __init__(
        self,
        project_path: Path,
        *,
        cli_runner=None,
        owner_instance: str = "",
        default_lifecycle: str = "attached",
    ):
        self.project_path = project_path
        self.store = BridgeStore(project_path)
        self.executors = ExecutorManager(
            self.store,
            cli_runner=cli_runner,
            owner_instance=owner_instance,
            default_lifecycle=default_lifecycle,
        )
        self.probe = ActiveProbe(self.store)


class BridgeMcpServer:
    """Stateless-friendly MCP dispatcher supporting seamless project switching."""

    def __init__(
        self,
        default_project: str | Path | None = None,
        *,
        cli_runner=None,
        default_lifecycle: str = "attached",
        owner_instance: str = "",
    ):
        self._default_project = Path(default_project).resolve() if default_project else Path.cwd().resolve()
        self._cli_runner = cli_runner
        self._default_lifecycle = normalize_lifecycle(default_lifecycle, default="attached")
        self._owner_instance = (owner_instance or "").strip() or f"mcp:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._bundles: dict[str, _ProjectBundle] = {}
        self._handlers = {
            "bridge_dispatch": self._dispatch,
            "bridge_status": self._status,
            "bridge_wait": self._wait,
            "bridge_cancel": self._cancel,
            "bridge_probe": self._probe,
            "bridge_models": self._models,
            "worker_poll": self._worker_poll,
            "worker_progress": self._worker_progress,
            "worker_complete": self._worker_complete,
        }

    def _bundle(self, project_path: str | None = None) -> _ProjectBundle:
        target = Path(project_path).expanduser().resolve() if project_path else self._default_project
        if project_path:
            self._default_project = target
        key = os.path.normcase(str(target))
        bundle = self._bundles.get(key)
        if bundle is None:
            bundle = _ProjectBundle(
                target,
                cli_runner=self._cli_runner,
                owner_instance=self._owner_instance,
                default_lifecycle=self._default_lifecycle,
            )
            self._bundles[key] = bundle
        return bundle

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        handler = self._handlers.get(name)
        if handler is None:
            raise BridgeError("unknown_tool", f"未知工具: {name}")
        return handler(arguments or {})

    def shutdown(self, *, reason: str = "所属 MCP 实例已退出，任务已中止") -> list[dict[str, Any]]:
        cancelled: list[dict[str, Any]] = []
        for bundle in list(self._bundles.values()):
            cancelled.extend(bundle.executors.shutdown_owned(reason=reason))
        return cancelled

    def _dispatch(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        record_project(bundle.project_path, source="mcp_dispatch")
        task = bundle.executors.dispatch(
            prompt=args["prompt"],
            executor_host=args["executor"],
            title=args.get("title", ""),
            mode=args.get("mode", "auto"),
            model=args.get("model", ""),
            provider=args.get("provider", ""),
            reasoning_effort=args.get("reasoning_effort", ""),
            sandbox=args.get("sandbox", ""),
            cwd=args.get("cwd", ""),
            caller_host=args.get("caller_host", "unknown"),
            caller_model=args.get("caller_model", ""),
            caller_session_id=args.get("caller_session_id", ""),
            lifecycle=args.get("lifecycle", ""),
        )
        return {
            "project": str(bundle.project_path),
            "task": task,
            "route": f"{task['caller_label']} -> {task['executor_label']} ({task['executor_mode']})",
        }

    def _status(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        reconcile_active(bundle.store)
        probe = bundle.probe.sample()
        task_id = args.get("task_id")
        if task_id:
            logs = bundle.executors.read_logs(task_id, tail_lines=int(args.get("tail_lines", 80)))
            return {
                "project": str(bundle.project_path),
                "task": logs["task"],
                "probe": probe["executors"].get(task_id),
                "stdout_tail": logs["stdout"],
                "stderr_tail": logs["stderr"],
                "stdout_bytes": logs["stdout_bytes"],
                "stderr_bytes": logs["stderr_bytes"],
            }
        tasks = bundle.store.list_tasks(status=args.get("status"), limit=int(args.get("limit", 50)))
        return {
            "project": str(bundle.project_path),
            "tasks": tasks,
            "probe_summary": probe["summary"],
        }

    def _wait(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        task_ids = [str(tid) for tid in args["task_ids"]]
        timeout = max(1, min(int(args.get("timeout_seconds", 30)), 300))
        deadline = time.monotonic() + timeout

        while True:
            reconcile_active(bundle.store)
            probe = bundle.probe.sample()
            tasks = [bundle.store.get_task(tid) for tid in task_ids]
            missing = [tid for tid, t in zip(task_ids, tasks) if t is None]
            if missing:
                raise BridgeError("not_found", f"未找到任务: {', '.join(missing)}")
            resolved = [t for t in tasks if t is not None]
            all_done = all(t["status"] not in ACTIVE_TASK_STATUSES for t in resolved)
            if all_done or time.monotonic() >= deadline:
                return {
                    "project": str(bundle.project_path),
                    "completed": all_done,
                    "timed_out": not all_done,
                    "tasks": resolved,
                    "probe": {tid: probe["executors"].get(tid) for tid in task_ids if tid in probe["executors"]},
                }
            time.sleep(min(0.5, max(0.05, deadline - time.monotonic())))

    def _cancel(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        task = bundle.executors.cancel(args["task_id"])
        return {"project": str(bundle.project_path), "task": task}

    def _probe(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        fresh = args.get("fresh", True)
        report = bundle.probe.sample() if fresh else bundle.probe.latest()
        return {
            "project": str(bundle.project_path),
            "probe": report,
            "routes": bundle.store.build_routes(limit=30),
        }

    def _models(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        return {
            "project": str(bundle.project_path),
            **bundle.executors.list_models(
                provider=args.get("provider", ""),
                include_hidden=bool(args.get("include_hidden", False)),
                fetch_remote=bool(args.get("fetch_remote", False)),
            ),
        }

    def _worker_poll(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        host = args["host"].strip().lower()
        session_id = (args.get("session_id") or "default").strip()
        model = (args.get("model") or "").strip()
        worker_id = f"worker:{host}:{session_id}"
        should_claim = args.get("claim", True)

        claimed = bundle.store.claim_next_mcp_task(host, worker_id, executor_model=model) if should_claim else None
        bundle.store.upsert_agent(
            worker_id,
            role="worker",
            host=host,
            model=model,
            session_id=session_id,
            pid=os.getpid(),
            status="busy" if claimed else "online",
            current_task_id=claimed["task_id"] if claimed else "",
        )
        pending = bundle.store.list_mcp_queue(host, include_running=False)
        return {
            "project": str(bundle.project_path),
            "worker_id": worker_id,
            "claimed_task": claimed,
            "queued_count": len(pending),
            "queued": pending if not should_claim else [],
        }

    def _worker_progress(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        task_id = args["task_id"]
        task = bundle.store.get_task(task_id)
        if not task:
            raise BridgeError("not_found", f"未找到任务: {task_id}")
        if task["status"] == "cancelled":
            return {"project": str(bundle.project_path), "task": task, "cancelled": True}
        updated = bundle.store.update_task(task_id, progress_text=args["progress"])
        host = (args.get("host") or task["executor_host"]).strip().lower()
        session_id = (args.get("session_id") or "default").strip()
        worker_id = task["worker_id"] or f"worker:{host}:{session_id}"
        bundle.store.upsert_agent(
            worker_id,
            role="worker",
            host=host,
            model=args.get("model", "") or task["executor_model"],
            session_id=session_id,
            status="busy",
            current_task_id=task_id,
        )
        return {"project": str(bundle.project_path), "task": updated, "cancelled": False}

    def _worker_complete(self, args: dict[str, Any]) -> dict[str, Any]:
        bundle = self._bundle(args.get("project_path"))
        task_id = args["task_id"]
        task = bundle.store.get_task(task_id)
        if not task:
            raise BridgeError("not_found", f"未找到任务: {task_id}")
        status = args["status"]
        result_text = (args.get("result") or "").strip()
        error_text = (args.get("error") or "").strip()
        updated = bundle.store.update_task(
            task_id,
            status=status,
            result_text=result_text,
            error_text=error_text,
            progress_text="MCP 执行完成" if status == "completed" else f"MCP 执行失败: {error_text[:120]}",
            finished_at=time.time(),
        )
        if task["worker_id"]:
            bundle.store.upsert_agent(
                task["worker_id"],
                role="worker",
                host=task["executor_host"],
                model=task["executor_model"],
                status="online",
                current_task_id="",
            )
        return {"project": str(bundle.project_path), "task": updated}

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        if method == "notifications/initialized" or msg_id is None:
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
            name = params.get("name", "")
            arguments = params.get("arguments") or {}
            if name not in self._handlers:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"未知工具: {name}"},
                }
            try:
                data = self.call_tool(name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                }
            except BridgeError as exc:
                payload = {"error": exc.code, "message": exc.message}
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        "isError": True,
                    },
                }
            except Exception as exc:
                traceback.print_exc(file=sys.stderr)
                payload = {"error": "internal_error", "message": str(exc)}
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"不支持的方法: {method}"},
        }


def _read_message(stream) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message supporting both newline JSON and Content-Length framing."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, False
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                header = stream.readline()
                if not header or header in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return json.loads(body.decode("utf-8")), True
        return json.loads(stripped.decode("utf-8")), False


def _write_message(stream, payload: dict[str, Any], framed: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framed:
        stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Agent Bridge v2 Stdio MCP Server")
    parser.add_argument("--project", default="", help="Default project path")
    args = parser.parse_args(argv)

    server = BridgeMcpServer(default_project=args.project or None)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    try:
        while True:
            try:
                message, framed = _read_message(stdin)
            except (ValueError, UnicodeError) as exc:
                _write_message(
                    stdout,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"JSON 解析失败: {exc}"}},
                    False,
                )
                continue
            if message is None:
                break
            response = server.handle_message(message)
            if response is not None:
                _write_message(stdout, response, framed)
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
