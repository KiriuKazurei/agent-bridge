"""Thin one-shot CLI entrypoint for Agent Bridge v2 (reuses BridgeMcpServer handlers)."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, NoReturn

from conductor.errors import BridgeError
from conductor.executors import SUPPORTED_HOSTS
from conductor.mcp_server import BridgeMcpServer

EXIT_OK = 0
EXIT_TASK_FAILED = 1
EXIT_INVALID_ARGS = 2
EXIT_TIMEOUT = 3
_WAIT_SLICE_SECONDS = 300


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        _emit_json({"error": "invalid_args", "message": message}, stream=sys.stderr)
        raise SystemExit(EXIT_INVALID_ARGS)


def _emit_json(payload: dict[str, Any], *, stream=None) -> None:
    target = stream or sys.stdout
    target.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    target.flush()


def _resolve_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        path = Path(args.prompt_file).expanduser()
        if not path.is_file():
            raise BridgeError("invalid_args", f"未找到 prompt 文件: {path}")
        return path.read_text(encoding="utf-8")
    if args.prompt == "-":
        return sys.stdin.read()
    if args.prompt is not None:
        return args.prompt
    raise BridgeError("invalid_args", "请通过 --prompt、--prompt - 或 --prompt-file 提供任务内容")


def _build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="agent-bridge",
        description="Agent Bridge v2 轻量一次性 CLI（复用 MCP 核心，无常驻守护进程）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_dispatch = sub.add_parser("dispatch", help="派发任务给指定执行端")
    p_dispatch.add_argument("--executor", required=True, choices=list(SUPPORTED_HOSTS), help="目标执行端宿主")
    p_dispatch.add_argument("--prompt", default=None, help="任务指令文本；传 '-' 表示从 stdin 读取")
    p_dispatch.add_argument("--prompt-file", default="", help="从文件读取任务指令（UTF-8）")
    p_dispatch.add_argument("--title", default="", help="可选任务标题")
    p_dispatch.add_argument("--mode", default="auto", choices=["auto", "cli", "mcp"], help="执行方式")
    p_dispatch.add_argument("--model", default="", help="目标执行端模型名")
    p_dispatch.add_argument("--provider", default="", help="可选执行端 provider")
    p_dispatch.add_argument("--effort", "--reasoning-effort", dest="reasoning_effort", default="", help="可选推理强度")
    p_dispatch.add_argument("--sandbox", default="", help="可选 Codex sandbox 模式")
    p_dispatch.add_argument("--cwd", default="", help="可选执行目录")
    p_dispatch.add_argument("--project", dest="project_path", default="", help="项目根目录路径")
    p_dispatch.add_argument("--caller-host", default="unknown", help="发派端宿主名称")
    p_dispatch.add_argument("--caller-model", default="", help="发派端当前模型名")
    p_dispatch.add_argument("--caller-session-id", default="", help="发派端会话 ID")
    p_dispatch.add_argument("--wait", type=int, default=0, help="同步等待完成的超时秒数（>0 启用等待）")
    p_dispatch.add_argument(
        "--lifecycle",
        choices=["attached", "detached"],
        default="",
        help="生命周期策略：带 --wait 默认 attached，不带 --wait 默认 detached",
    )

    p_status = sub.add_parser("status", help="查询任务列表或单个任务状态")
    p_status.add_argument("task_id", nargs="?", default="", help="可选任务 ID")
    p_status.add_argument("--status", dest="filter_status", default="", help="按状态过滤任务列表")
    p_status.add_argument("--limit", type=int, default=50, help="任务列表返回数量上限")
    p_status.add_argument("--tail-lines", type=int, default=80, help="单任务日志尾部行数")
    p_status.add_argument("--project", dest="project_path", default="", help="项目根目录路径")

    p_wait = sub.add_parser("wait", help="有界等待一个或多个任务完成")
    p_wait.add_argument("task_ids", nargs="+", help="要等待的任务 ID 列表")
    p_wait.add_argument("--timeout", type=int, default=30, help="等待超时秒数（支持 >300s，内部自动分段等待）")
    p_wait.add_argument("--project", dest="project_path", default="", help="项目根目录路径")

    p_cancel = sub.add_parser("cancel", help="中止指定任务")
    p_cancel.add_argument("task_id", help="要中止的任务 ID")
    p_cancel.add_argument("--project", dest="project_path", default="", help="项目根目录路径")

    p_models = sub.add_parser("models", help="查看四端可用性与模型目录")
    p_models.add_argument("--provider", default="", help="按 provider 过滤")
    p_models.add_argument("--include-hidden", action="store_true", help="包含隐藏模型")
    p_models.add_argument("--fetch-remote", action="store_true", help="远程拉取最新模型列表")
    p_models.add_argument("--project", dest="project_path", default="", help="项目根目录路径")

    p_probe = sub.add_parser("probe", help="主动采样并返回探针快照与路由概览")
    p_probe.add_argument("--cached", action="store_true", help="读取缓存快照而非重新采样")
    p_probe.add_argument("--project", dest="project_path", default="", help="项目根目录路径")

    return parser


def _wait_bounded(
    server: BridgeMcpServer,
    task_ids: list[str],
    total_seconds: int,
    *,
    project_path: str | None = None,
    slice_seconds: int = _WAIT_SLICE_SECONDS,
) -> dict[str, Any]:
    """Wait up to total_seconds by slicing into bridge_wait calls (which cap at 300s each)."""
    if total_seconds <= 0:
        raise BridgeError("invalid_args", "等待超时秒数必须大于 0")
    deadline = time.monotonic() + total_seconds
    base_args: dict[str, Any] = {"task_ids": task_ids}
    if project_path:
        base_args["project_path"] = project_path
    while True:
        remaining = deadline - time.monotonic()
        chunk = max(1, min(slice_seconds, int(math.ceil(remaining))))
        waited = server.call_tool("bridge_wait", {**base_args, "timeout_seconds": chunk})
        if not waited.get("timed_out") or time.monotonic() >= deadline:
            return waited


def _terminal_exit_code(tasks: list[dict[str, Any]]) -> int:
    for task in tasks:
        if task.get("status") in {"failed", "cancelled"}:
            return EXIT_TASK_FAILED
    return EXIT_OK


def run_cli(argv: list[str] | None = None, *, cli_runner=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    owner_instance = f"cli:{os.getpid()}:{uuid.uuid4().hex[:6]}"
    project_path = getattr(args, "project_path", "") or None

    try:
        if args.command == "dispatch":
            wait_seconds = int(args.wait or 0)
            if wait_seconds < 0:
                raise BridgeError("invalid_args", "--wait 不能为负数")
            if wait_seconds == 0:
                if args.lifecycle == "attached":
                    raise BridgeError(
                        "invalid_args",
                        "不带 --wait 时 CLI 会立即退出，不能使用 --lifecycle attached（请加 --wait 或改用 detached）",
                    )
                effective_lifecycle = "detached"
            else:
                effective_lifecycle = args.lifecycle or "attached"

            prompt = _resolve_prompt(args)
            server = BridgeMcpServer(
                default_project=project_path,
                cli_runner=cli_runner,
                default_lifecycle=effective_lifecycle,
                owner_instance=owner_instance,
            )
            dispatch_args: dict[str, Any] = {
                "prompt": prompt,
                "executor": args.executor,
                "title": args.title,
                "mode": args.mode,
                "model": args.model,
                "provider": args.provider,
                "reasoning_effort": args.reasoning_effort,
                "sandbox": args.sandbox,
                "cwd": args.cwd,
                "caller_host": args.caller_host,
                "caller_model": args.caller_model,
                "caller_session_id": args.caller_session_id,
                "lifecycle": effective_lifecycle,
            }
            if project_path:
                dispatch_args["project_path"] = project_path

            dispatched = server.call_tool("bridge_dispatch", dispatch_args)
            if wait_seconds == 0:
                _emit_json(dispatched)
                return EXIT_OK

            task_id = dispatched["task"]["task_id"]
            try:
                waited = _wait_bounded(server, [task_id], wait_seconds, project_path=project_path)
            except KeyboardInterrupt:
                server.shutdown(reason="CLI 被中断 (Ctrl+C)，任务已中止")
                _emit_json({"error": "interrupted", "task_id": task_id, "message": "已中断并中止 attached 任务"}, stream=sys.stderr)
                return EXIT_TASK_FAILED

            if waited.get("timed_out"):
                if effective_lifecycle == "attached":
                    cancelled = server.shutdown(reason="CLI 等待超时退出，attached 任务已中止")
                    if cancelled:
                        by_id = {t["task_id"]: t for t in cancelled}
                        waited["tasks"] = [by_id.get(t["task_id"], t) for t in (waited.get("tasks") or [])]
                _emit_json(waited)
                return EXIT_TIMEOUT

            _emit_json(waited)
            return _terminal_exit_code(waited.get("tasks") or [])

        server = BridgeMcpServer(
            default_project=project_path,
            cli_runner=cli_runner,
            default_lifecycle="detached",
            owner_instance=owner_instance,
        )

        if args.command == "status":
            tool_args: dict[str, Any] = {"limit": args.limit, "tail_lines": args.tail_lines}
            if args.task_id:
                tool_args["task_id"] = args.task_id
            if args.filter_status:
                tool_args["status"] = args.filter_status
            if project_path:
                tool_args["project_path"] = project_path
            _emit_json(server.call_tool("bridge_status", tool_args))
            return EXIT_OK

        if args.command == "wait":
            waited = _wait_bounded(server, args.task_ids, int(args.timeout), project_path=project_path)
            _emit_json(waited)
            if waited.get("timed_out"):
                return EXIT_TIMEOUT
            return _terminal_exit_code(waited.get("tasks") or [])

        if args.command == "cancel":
            tool_args = {"task_id": args.task_id}
            if project_path:
                tool_args["project_path"] = project_path
            _emit_json(server.call_tool("bridge_cancel", tool_args))
            return EXIT_OK

        if args.command == "models":
            tool_args = {
                "provider": args.provider,
                "include_hidden": args.include_hidden,
                "fetch_remote": args.fetch_remote,
            }
            if project_path:
                tool_args["project_path"] = project_path
            _emit_json(server.call_tool("bridge_models", tool_args))
            return EXIT_OK

        if args.command == "probe":
            tool_args = {"fresh": not args.cached}
            if project_path:
                tool_args["project_path"] = project_path
            _emit_json(server.call_tool("bridge_probe", tool_args))
            return EXIT_OK

        raise BridgeError("invalid_args", f"未知子命令: {args.command}")

    except BridgeError as exc:
        _emit_json({"error": exc.code, "message": exc.message}, stream=sys.stderr)
        return EXIT_INVALID_ARGS


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    raise SystemExit(run_cli(argv))


if __name__ == "__main__":
    main()
