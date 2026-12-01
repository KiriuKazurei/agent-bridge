"""Structured HTTP route handlers and session-transfer helpers for conductor.panel."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from conductor.codex_models import discover_codex_models
from conductor.connections import connection_snapshot, probe_connection
from conductor.diagnostics import collect_diagnostics
from conductor.errors import ConductorError
from conductor.mcp_manager import install_mcp_host, mcp_status, probe_mcp_server, uninstall_mcp_host
from conductor.mcp_reload import host_homes, reload_registered_mcp
from conductor.native_sessions import discover_sessions, operation_status, queue_bridge, queue_import
from conductor.plugin_manager import inventory as plugin_inventory, manage as manage_plugin
from conductor.runtime import request_project_restart
from conductor.session_transfer import TransferError, export_transfer, inspect_transfer, read_session
from conductor.workbench import build_workbench


HUMAN_POST_ROUTES = frozenset({
    "/api/tasks/stop",
    "/api/approvals/decide",
    "/api/runtime/restart",
    "/api/runtime/reload",
    "/api/session-transfers/inspect",
    "/api/session-transfers/export",
    "/api/connections/probe",
    "/api/sessions/import",
    "/api/sessions/bridge",
    "/api/sessions/operation",
    "/api/plugins/manage",
    "/api/mcp/install",
    "/api/mcp/uninstall",
    "/api/mcp/reload",
    "/api/mcp/probe",
    "/api/codex/configure",
})


def session_transfer(gateway, operation: str, data: dict[str, Any]) -> dict[str, Any]:
    required = {"source_path", "target"}
    allowed = required | {"harness", "leaf_id"}
    if operation == "export":
        required |= {"expected_sha256", "request_id"}
        allowed |= required
    if not required <= set(data) or set(data) - allowed:
        raise ValueError("invalid session transfer fields")
    if not isinstance(data["source_path"], str) or not Path(data["source_path"]).is_absolute():
        raise ValueError("source_path must be an explicitly selected absolute file")
    if data.get("leaf_id") is not None and not isinstance(data["leaf_id"], str):
        raise ValueError("leaf_id must be a string")
    try:
        bundle = read_session(
            data["source_path"],
            harness=data.get("harness", "auto"),
            leaf_id=data.get("leaf_id") or None,
        )
        report = inspect_transfer(bundle, data["target"])
        if operation == "inspect":
            preview = [
                {**node, "text": node["text"][:4000], "preview_truncated": len(node["text"]) > 4000}
                for node in bundle["messages"][:40]
            ]
            return {
                "report": report,
                "messages": preview,
                "preview_limited": len(bundle["messages"]) > 40 or any(n["preview_truncated"] for n in preview),
            }
        if bundle["source"]["sha256"] != data["expected_sha256"]:
            raise ConductorError("source_changed", "源会话已变化，请重新检查预览后导出")
        request_id = data["request_id"]
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", request_id):
            raise ValueError("invalid transfer request_id")
        root = gateway.ledger.root / "session-transfers"
        output = root / request_id
        if root.is_symlink() or output.is_symlink() or not output.resolve().is_relative_to(gateway.ledger.root.resolve()):
            raise ConductorError("transfer_path_rejected", "交接包目录不能重定向到项目账本以外")
        if output.exists():
            saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
            if saved.get("source") != report["source"] or saved.get("target") != report["target"]:
                raise ConductorError("transfer_conflict", "同一操作 ID 不能导出不同源或目标")
            report = saved
        else:
            report = export_transfer(bundle, output, target=data["target"])
        return {"report": report, "output_path": str(output)}
    except (TransferError, OSError) as exc:
        raise ConductorError("session_transfer_invalid", str(exc)) from exc


def _bridge_status(gateway):
    executor = gateway.config.dsh_session_id
    marker = gateway.ledger.root / "session-bridge.json"
    try:
        saved = json.loads(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = {}
        status = "unbound"
    except (OSError, ValueError):
        saved = {}
        status = "unavailable"
    else:
        status = "mismatch"
        if (isinstance(saved, dict) and isinstance(saved.get("codex_session_id"), str)
                and saved["codex_session_id"] and executor and saved.get("native_session_id") == executor):
            status = "bound"
    return {
        "binding_status": status,
        "controller_session_id": saved["codex_session_id"] if status == "bound" else "",
        "executor_session_id": executor,
        "provider": gateway.config.dsh_provider,
        "model": gateway.config.dsh_model,
    }


def build_state_payload(gateway, *, use_connection_cache: bool = True) -> dict[str, Any]:
    graph = gateway.graph_get()
    approval_items = gateway.approvals.list()
    return {
        "graph": graph,
        "workbench": build_workbench(gateway, graph, approval_items),
        "capabilities": gateway.describe(),
        "approvals": approval_items,
        "project": str(gateway.context.project_path),
        "service": {"pid": os.getpid()},
        "connections": connection_snapshot(gateway, use_cache=use_connection_cache),
        "bridge": _bridge_status(gateway),
        "dsh": {
            "parent_session_id": gateway.config.dsh_session_id,
            "provider": gateway.config.dsh_provider,
            "model": gateway.config.dsh_model,
        },
        "codex": {
            "default_model": gateway.config.codex_default_model,
            "default_provider": gateway.config.codex_default_provider,
            "reasoning_effort": gateway.config.codex_reasoning_effort,
            "exec_mode": gateway.config.codex_exec_mode,
            "sandbox": gateway.config.codex_sandbox,
        },
    }


def _host_homes():
    import conductor.panel as _panel

    return _panel.host_homes()


def handle_unlocked_get(gateway, path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]] | None:
    """Read-only routes that perform external IO and do not require the global ledger lock."""
    if path == "/api/task/transcript":
        from conductor.attempt_transcript import attempt_transcript

        return 200, attempt_transcript(gateway, qs.get("id", [""])[0], qs.get("attempt", [""])[0])
    if path == "/api/plugins":
        return 200, plugin_inventory()
    if path == "/api/mcp/status":
        return 200, mcp_status(homes=_host_homes())
    if path == "/api/diagnostics":
        return 200, collect_diagnostics(gateway)
    if path == "/api/codex/models":
        from conductor.config import load_or_create_config
        config = load_or_create_config(gateway.ledger.root / "config.toml")
        include_hidden = qs.get("include_hidden", ["0"])[0].lower() in {"1", "true", "yes"}
        fetch_remote = qs.get("fetch_remote", ["0"])[0].lower() in {"1", "true", "yes"}
        provider_filter = qs.get("provider", [""])[0].strip()
        payload = discover_codex_models(
            include_hidden=include_hidden,
            fetch_remote=fetch_remote,
            provider_filter=provider_filter,
            config=config,
        )
        payload["config_revision"] = config.revision
        return 200, payload
    if path == "/api/sessions":
        result = discover_sessions(gateway.context.project_path, all_projects=qs.get("scope") == ["all"])
        result["config_revision"] = gateway.config.revision
        result["route"] = {
            "provider": gateway.config.dsh_provider,
            "model": gateway.config.dsh_model,
            "dsh_session_id": gateway.config.dsh_session_id,
        }
        result["route"]["codex_session_id"] = _bridge_status(gateway)["controller_session_id"]
        return 200, result
    return None


def handle_unlocked_post(gateway, route: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    if route == "/api/connections/probe":
        if set(data) - {"target", "session_id"} or data.get("target", "dsh:desktop") not in {
            "dsh:desktop",
            "codex",
            "cursor",
            "antigravity",
            "dsh",
            "pi",
            "workbuddy",
        }:
            raise ValueError("invalid connection probe target")
        if data.get("session_id") is not None and not isinstance(data["session_id"], str):
            raise ValueError("session_id must be a string")
        return 200, probe_connection(gateway, target=data.get("target", "dsh:desktop"), session_id=data.get("session_id"))
    if route == "/api/mcp/probe":
        return 200, probe_mcp_server()
    return None


def handle_locked_post(gateway, route: str, data: dict[str, Any]) -> dict[str, Any] | None:
    if route == "/api/tasks/stop":
        if set(data) != {"task_id", "attempt_id", "project"} or not all(isinstance(v, str) and v for v in data.values()):
            raise ValueError("expected project, task_id and attempt_id")
        if Path(data["project"]).resolve() != gateway.context.project_path:
            raise ConductorError("project_changed", "当前项目已切换")
        def current(task):
            attempt = gateway.ledger.latest_attempt(data["task_id"])
            if not task or not attempt or attempt["attempt_id"] != data["attempt_id"]:
                raise ConductorError("stale_attempt", "所选尝试已变化，请刷新任务")
            if task["status"] not in {"dispatched", "running", "blocked", "cancelling", "cancelled"}:
                raise ConductorError("task_finished", "该尝试已经结束")
        task = gateway.ledger.request_cancel(data["task_id"], current)
        if task["status"] == "cancelling":
            task = gateway._sync(task)
        return {"task_id": task["task_id"], "status": task["status"]}
    if route == "/api/plugins/manage":
        if set(data) != {"profile", "action"} or not isinstance(data["profile"], str):
            raise ValueError("expected profile and action")
        return manage_plugin(data["profile"], gateway.context.project_path, data["action"])
    if route == "/api/sessions/import":
        if set(data) != {"source_path", "expected_sha256", "request_id"}:
            raise ValueError("expected source_path, expected_sha256 and request_id")
        return queue_import(gateway, **data)
    if route == "/api/sessions/bridge":
        if set(data) != {"request_id", "codex_session_id", "dsh_session_id", "provider", "model", "expected_revision"}:
            raise ValueError("invalid bridge selection fields")
        return queue_bridge(gateway, **data)
    if route == "/api/sessions/operation":
        if set(data) != {"request_id"}:
            raise ValueError("expected request_id")
        return operation_status(gateway, data["request_id"], apply_bridge=True)
    if route == "/api/codex/configure":
        mapping = {
            "model": "codex_default_model",
            "provider": "codex_default_provider",
            "reasoning_effort": "codex_reasoning_effort",
            "exec_mode": "codex_exec_mode",
            "sandbox": "codex_sandbox",
        }
        if set(data) - set(mapping):
            raise ValueError("invalid codex configure fields")
        values: dict[str, Any] = {}
        for key, cfg_key in mapping.items():
            if key in data:
                if not isinstance(data[key], str):
                    raise ValueError(f"{key} must be a string")
                values[cfg_key] = data[key].strip()
        gateway.save_codex_route(values)
        return {
            "saved": True,
            "config_revision": gateway.config.revision,
            "codex": {
                "default_model": gateway.config.codex_default_model,
                "default_provider": gateway.config.codex_default_provider,
                "reasoning_effort": gateway.config.codex_reasoning_effort,
                "exec_mode": gateway.config.codex_exec_mode,
                "sandbox": gateway.config.codex_sandbox,
            },
            "availability": gateway.registry.codex.availability(),
        }
    if route in {"/api/session-transfers/inspect", "/api/session-transfers/export"}:
        return session_transfer(gateway, route.rsplit("/", 1)[-1], data)
    if route == "/api/mcp/install":
        if set(data) - {"host", "apply"} or "host" not in data:
            raise ValueError("expected host and optional apply")
        return install_mcp_host(data["host"], apply=bool(data.get("apply", True)), homes=_host_homes())
    if route == "/api/mcp/uninstall":
        if set(data) != {"host"}:
            raise ValueError("expected host")
        return uninstall_mcp_host(data["host"], homes=_host_homes())
    if route in {"/api/runtime/restart", "/api/runtime/reload", "/api/mcp/reload"}:
        if set(data) != {"request_id"}:
            raise ValueError("expected request_id")
        if route.endswith("/reload"):
            homes = _host_homes()
            if len(homes) == 3:
                cursor_home, codex_home, agy_home = homes
            else:
                cursor_home, codex_home = homes
                agy_home = None
            return reload_registered_mcp(
                gateway.context.project_path,
                data["request_id"],
                cursor_home,
                codex_home,
                antigravity_home=agy_home,
            )
        return request_project_restart(gateway.context.project_path, data["request_id"])
    if route == "/api/approvals/request":
        return gateway.approvals.submit(data)
    if route in {"/api/approvals/ack", "/api/approvals/decide"}:
        if set(data) != {"approval_id", "fingerprint", "outcome"}:
            raise ValueError("expected approval_id, fingerprint, outcome")
        if route.endswith("/decide"):
            return gateway.approvals.decide(**data, actor={"kind": "desktop-human"})
        return gateway.approvals.acknowledge(**data)
    return None
