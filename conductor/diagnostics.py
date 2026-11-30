"""Read-only system health diagnostics for desktop and CLI troubleshooting."""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from conductor import __version__
from conductor.config import config_revision
from conductor.mcp_manager import mcp_status
from conductor.mcp_reload import host_homes
from conductor.plugin_manager import inventory as plugin_inventory


def _safe_descriptor(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"present": False, "path": str(path)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "present": True,
            "path": str(path),
            "pid": data.get("pid"),
            "url": data.get("url") or data.get("base_url"),
            "version": data.get("version") or data.get("api_version"),
        }
    except (OSError, ValueError) as exc:
        return {"present": True, "path": str(path), "error": str(exc)}


def collect_diagnostics(gateway) -> dict[str, Any]:
    project_path = Path(gateway.context.project_path)
    ledger_root = Path(gateway.ledger.root)
    db_path = ledger_root / "conductor.db"
    config_path = ledger_root / "config.toml"
    disk_rev = config_revision(config_path)
    config_stale = disk_rev != gateway.config.revision
    git_bin = shutil.which("git")
    is_git = (project_path / ".git").exists()

    try:
        mcp = mcp_status(homes=host_homes())
        mcp_error = None
    except OSError as exc:
        mcp = {"hosts": []}
        mcp_error = str(exc)
    try:
        plugins = plugin_inventory()
        plugin_error = None
    except OSError as exc:
        plugins = {"plugins": []}
        plugin_error = str(exc)
    availability = gateway.registry.availability()

    checks: list[dict[str, str]] = []
    checks.append({
        "id": "python",
        "label": "Python 运行时",
        "status": "ok" if sys.version_info >= (3, 11) else "error",
        "detail": f"Python {platform.python_version()} ({sys.executable})",
    })
    checks.append({
        "id": "ledger",
        "label": "SQLite 业务账本",
        "status": "ok" if db_path.is_file() else "warn",
        "detail": f"{db_path.name} ({db_path.stat().st_size if db_path.is_file() else 0} bytes)",
    })
    checks.append({
        "id": "config",
        "label": "项目配置一致性",
        "status": "warn" if config_stale else "ok",
        "detail": "磁盘配置已变更，建议重载" if config_stale else f"revision {gateway.config.revision[:12]}",
    })
    checks.append({
        "id": "git",
        "label": "Git 工作区隔离",
        "status": "ok" if (git_bin and is_git) else "warn",
        "detail": "Git 可用且当前目录为 Git 仓库（支持独立 worktree）"
        if (git_bin and is_git)
        else "未检测到 Git 仓库或 git 命令（将采用单写者共享模式）",
    })
    registered_hosts = [h["host"] for h in mcp.get("hosts", []) if h.get("status") == "registered"]
    checks.append({
        "id": "mcp",
        "label": "MCP 宿主注册",
        "status": "ok" if registered_hosts else "warn",
        "detail": f"无法读取宿主配置目录：{mcp_error}"
        if mcp_error
        else (f"已注册：{', '.join(registered_hosts)}" if registered_hosts else "尚未在任何宿主中注册 Conductor MCP"),
    })
    installed_plugins = [p.get("name") for p in plugins.get("plugins", []) if p.get("installed")]
    checks.append({
        "id": "dsh_plugin",
        "label": "DSH 桥接插件",
        "status": "ok" if installed_plugins else "warn",
        "detail": f"无法读取 DSH 插件目录：{plugin_error}"
        if plugin_error
        else (f"已安装：{', '.join(str(x) for x in installed_plugins)}" if installed_plugins else "未检测到已安装的 DSH 桥接插件"),
    })

    return {
        "checked_at": time.time(),
        "version": __version__,
        "service": {"pid": os.getpid()},
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "platform": platform.platform(),
        },
        "project": {
            "path": str(project_path),
            "exists": project_path.exists(),
            "is_git": is_git,
            "git_available": bool(git_bin),
            "ledger_path": str(db_path),
            "ledger_size_bytes": db_path.stat().st_size if db_path.is_file() else 0,
            "config_revision": gateway.config.revision,
            "disk_revision": disk_rev,
            "config_stale": config_stale,
        },
        "discovery": {
            "approval_bridge": _safe_descriptor(ledger_root / "approval-bridge.json"),
            "bridge_control": _safe_descriptor(ledger_root / "bridge-control.json"),
        },
        "mcp_hosts": [
            {"host": h.get("host"), "status": h.get("status"), "config_path": h.get("config_path")}
            for h in mcp.get("hosts", [])
        ],
        "plugins": [
            {
                "name": p.get("name"),
                "installed": bool(p.get("installed")),
                "version": p.get("version"),
                "recovery_pending": bool(p.get("recovery_pending")),
            }
            for p in plugins.get("plugins", [])
        ],
        "executors": availability,
        "checks": checks,
    }
