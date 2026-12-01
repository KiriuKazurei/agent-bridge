"""One-click MCP deployment and live handshake probe for Antigravity, Cursor, Codex, and Claude Code."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from conductor import __version__
from conductor.errors import BridgeError
from conductor.executors import DEFAULT_CLI_BINS, SUPPORTED_HOSTS, resolve_cli_binary

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL = "2024-11-05"

HOST_META = {
    "antigravity": {"label": "Antigravity", "format": "json"},
    "cursor": {"label": "Cursor", "format": "json"},
    "codex": {"label": "Codex", "format": "toml"},
    "claude": {"label": "Claude Code", "format": "json"},
}

_TOML_SECTION = re.compile(r"(?m)^\[([^\r\n]+)\][ \t]*(?:#[^\r\n]*)?\r?$")


def resolve_host_paths(overrides: dict[str, str | Path] | None = None) -> dict[str, Path]:
    overrides = overrides or {}
    home = Path.home()
    ag_home = Path(os.environ.get("ANTIGRAVITY_CONFIG_HOME", home / ".gemini" / "config"))
    cursor_home = Path(os.environ.get("CURSOR_HOME", home / ".cursor"))
    codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    claude_file = Path(os.environ.get("CLAUDE_CONFIG_FILE", home / ".claude.json"))
    paths = {
        "antigravity": ag_home / "mcp_config.json",
        "cursor": cursor_home / "mcp.json",
        "codex": codex_home / "config.toml",
        "claude": claude_file,
    }
    for key, value in overrides.items():
        if key in paths and value:
            paths[key] = Path(value)
    return paths


def python_executable() -> str:
    for candidate in (ROOT / ".venv" / "Scripts" / "python.exe", ROOT / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return str(candidate.resolve())
    return str(Path(sys.executable).resolve())


def build_mcp_entry(host: str, *, executable: str | None = None) -> dict[str, Any]:
    if host not in HOST_META:
        raise BridgeError("invalid_args", f"不支持的 MCP 宿主: {host}")
    py = executable or python_executable()
    if host == "antigravity":
        return {
            "command": py,
            "args": ["-m", "conductor.mcp_server"],
            "env": {"PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"},
        }
    if host == "claude":
        return {
            "type": "stdio",
            "command": py,
            "args": ["-m", "conductor.mcp_server"],
            "env": {"PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"},
        }
    return {
        "command": py,
        "args": ["-m", "conductor.mcp_server"],
        "cwd": str(ROOT),
        "env": {"PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"},
    }


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _backup_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-{stamp}-{uuid.uuid4().hex[:6]}")
    shutil.copy2(path, backup)
    return str(backup)


def _inspect_json_host(host: str, path: Path) -> dict[str, Any]:
    cli_bin = resolve_cli_binary(host)
    base: dict[str, Any] = {
        "host": host,
        "label": HOST_META[host]["label"],
        "config_path": str(path),
        "config_exists": path.is_file(),
        "registered": False,
        "status": "not_registered",
        "command": "",
        "cli_available": bool(cli_bin),
        "cli_binary": cli_bin or DEFAULT_CLI_BINS[host][1],
        "detail": "尚未注册 conductor MCP，点击一键部署即可写入",
        "entry_preview": None,
    }
    if not path.is_file():
        return base
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(text) if text.strip() else {}
    except (OSError, UnicodeError, ValueError) as exc:
        base.update(status="invalid", detail=f"配置文件解析失败: {exc}")
        return base
    if not isinstance(data, dict):
        base.update(status="invalid", detail="配置文件顶层必须是 JSON 对象")
        return base
    servers = data.get("mcpServers")
    entry = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        base.update(detail="配置文件存在，但尚未注册 conductor MCP")
        return base
    base.update(
        registered=True,
        status="registered",
        command=str(entry.get("command") or entry.get("url") or ""),
        detail="已部署 Agent Bridge MCP 服务",
        entry_preview=entry,
    )
    return base


def _inspect_codex_host(path: Path) -> dict[str, Any]:
    cli_bin = resolve_cli_binary("codex")
    base: dict[str, Any] = {
        "host": "codex",
        "label": "Codex",
        "config_path": str(path),
        "config_exists": path.is_file(),
        "registered": False,
        "status": "not_registered",
        "command": "",
        "cli_available": bool(cli_bin),
        "cli_binary": cli_bin or DEFAULT_CLI_BINS["codex"][1],
        "detail": "尚未注册 [mcp_servers.conductor]，点击一键部署即可写入",
        "entry_preview": None,
    }
    if not path.is_file():
        return base
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = tomllib.loads(text) if text.strip() else {}
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        base.update(status="invalid", detail=f"config.toml 解析失败: {exc}")
        return base
    servers = data.get("mcp_servers")
    entry = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        base.update(detail="config.toml 存在，但尚未注册 [mcp_servers.conductor]")
        return base
    base.update(
        registered=True,
        status="registered",
        command=str(entry.get("command") or ""),
        detail="已部署 Agent Bridge MCP 服务",
        entry_preview=entry,
    )
    return base


def _strip_codex_sections(text: str) -> str:
    sections = list(_TOML_SECTION.finditer(text))
    if not sections:
        return text
    kept: list[str] = []
    pos = 0
    for idx, match in enumerate(sections):
        start = match.start()
        end = sections[idx + 1].start() if idx + 1 < len(sections) else len(text)
        name = match.group(1).strip()
        if name in {"mcp_servers.conductor", "mcp_servers.conductor.env"}:
            kept.append(text[pos:start])
            pos = end
    kept.append(text[pos:])
    result = "".join(kept).rstrip()
    return (result + "\n") if result else ""


def _format_codex_block(entry: dict[str, Any]) -> str:
    lines = [
        "[mcp_servers.conductor]",
        f'command = {json.dumps(entry["command"], ensure_ascii=False)}',
        f'args = {json.dumps(entry["args"], ensure_ascii=False)}',
        f'cwd = {json.dumps(entry["cwd"], ensure_ascii=False)}',
        "",
        "[mcp_servers.conductor.env]",
    ]
    for key, val in entry.get("env", {}).items():
        lines.append(f"{key} = {json.dumps(str(val), ensure_ascii=False)}")
    lines.append("")
    return "\n".join(lines)


def _install_json(host: str, path: Path, *, executable: str | None = None) -> dict[str, Any]:
    if path.is_file():
        text = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(text) if text.strip() else {}
        except ValueError as exc:
            raise BridgeError("config_invalid", f"{path.name} JSON 格式异常: {exc}") from exc
    else:
        data = {}
    if not isinstance(data, dict):
        raise BridgeError("config_invalid", f"{path.name} 顶层必须是 JSON 对象")
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    if not isinstance(servers, dict):
        raise BridgeError("config_invalid", "mcpServers 字段必须是对象")
    entry = build_mcp_entry(host, executable=executable)
    changed = servers.get("conductor") != entry
    backup = _backup_file(path) if changed else None
    if changed or not path.is_file():
        servers["conductor"] = entry
        _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {
        "host": host,
        "label": HOST_META[host]["label"],
        "config_path": str(path),
        "changed": changed,
        "backup": backup,
        "status": "registered",
        "entry": entry,
    }


def _uninstall_json(host: str, path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"host": host, "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise BridgeError("config_invalid", f"{path.name} JSON 格式异常: {exc}") from exc
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict) or "conductor" not in servers:
        return {"host": host, "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    backup = _backup_file(path)
    del servers["conductor"]
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"host": host, "config_path": str(path), "removed": True, "backup": backup, "status": "removed"}


def _install_codex(path: Path, *, executable: str | None = None) -> dict[str, Any]:
    original = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    try:
        parsed = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise BridgeError("config_invalid", f"Codex config.toml 解析失败: {exc}") from exc
    entry = build_mcp_entry("codex", executable=executable)
    servers = parsed.get("mcp_servers") if isinstance(parsed.get("mcp_servers"), dict) else {}
    existing = servers.get("conductor") if isinstance(servers, dict) else None
    changed = existing != entry or not path.is_file()
    backup = None
    if changed:
        stripped = _strip_codex_sections(original)
        updated = (stripped.rstrip() + "\n\n" if stripped.strip() else "") + _format_codex_block(entry)
        tomllib.loads(updated)
        backup = _backup_file(path)
        _atomic_write(path, updated)
    return {
        "host": "codex",
        "label": "Codex",
        "config_path": str(path),
        "changed": changed,
        "backup": backup,
        "status": "registered",
        "entry": entry,
    }


def _uninstall_codex(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"host": "codex", "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    original = path.read_text(encoding="utf-8-sig")
    try:
        parsed = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise BridgeError("config_invalid", f"Codex config.toml 解析失败: {exc}") from exc
    servers = parsed.get("mcp_servers")
    if not isinstance(servers, dict) or "conductor" not in servers:
        return {"host": "codex", "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    updated = _strip_codex_sections(original)
    if updated.strip():
        tomllib.loads(updated)
    backup = _backup_file(path)
    _atomic_write(path, updated)
    return {"host": "codex", "config_path": str(path), "removed": True, "backup": backup, "status": "removed"}


def mcp_status(overrides: dict[str, str | Path] | None = None) -> dict[str, Any]:
    from conductor.mcp_server import tool_specs

    paths = resolve_host_paths(overrides)
    specs = tool_specs()
    hosts = [
        _inspect_json_host("antigravity", paths["antigravity"]),
        _inspect_json_host("cursor", paths["cursor"]),
        _inspect_codex_host(paths["codex"]),
        _inspect_json_host("claude", paths["claude"]),
    ]
    return {
        "checked_at": time.time(),
        "server": {
            "name": "conductor",
            "version": __version__,
            "protocol": PROTOCOL,
            "tool_count": len(specs),
            "tool_names": [s["name"] for s in specs],
        },
        "hosts": hosts,
    }


def install_mcp_host(
    host: str,
    *,
    overrides: dict[str, str | Path] | None = None,
    executable: str | None = None,
) -> dict[str, Any]:
    host = (host or "").strip().lower()
    if host == "all":
        results = [install_mcp_host(h, overrides=overrides, executable=executable) for h in SUPPORTED_HOSTS]
        return {"host": "all", "results": results, "status": "registered"}
    if host not in HOST_META:
        raise BridgeError("invalid_args", f"未知宿主: {host}")
    paths = resolve_host_paths(overrides)
    if host == "codex":
        return _install_codex(paths["codex"], executable=executable)
    return _install_json(host, paths[host], executable=executable)


def uninstall_mcp_host(host: str, *, overrides: dict[str, str | Path] | None = None) -> dict[str, Any]:
    host = (host or "").strip().lower()
    if host not in HOST_META:
        raise BridgeError("invalid_args", f"未知宿主: {host}")
    paths = resolve_host_paths(overrides)
    if host == "codex":
        return _uninstall_codex(paths["codex"])
    return _uninstall_json(host, paths[host])


def probe_mcp_server(*, timeout: float = 10.0) -> dict[str, Any]:
    """Run a live stdio JSON-RPC initialize + tools/list handshake against conductor.mcp_server."""
    started = time.perf_counter()
    py = python_executable()
    requests = (
        json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "bridge-probe", "version": __version__},
            },
        })
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + "\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    try:
        completed = subprocess.run(
            [py, "-m", "conductor.mcp_server"],
            input=requests,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(ROOT),
            env=env,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": str(exc),
        }

    responses: dict[int, dict[str, Any]] = {}
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if isinstance(msg, dict) and isinstance(msg.get("id"), int):
                responses[msg["id"]] = msg
        except ValueError:
            continue
    init_res = (responses.get(1) or {}).get("result") or {}
    tools_res = (responses.get(2) or {}).get("result") or {}
    tools = tools_res.get("tools") if isinstance(tools_res.get("tools"), list) else []
    ok = bool(init_res.get("protocolVersion") and tools)
    return {
        "ok": ok,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "protocol_version": init_res.get("protocolVersion"),
        "server_info": init_res.get("serverInfo"),
        "tool_count": len(tools),
        "tool_names": [t.get("name") for t in tools if isinstance(t, dict)],
        "stderr": completed.stderr.strip()[:1000] if not ok else "",
    }
