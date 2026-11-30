"""Unified MCP host configuration manager and health probe for Antigravity, Cursor, and Codex."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib
import uuid

from conductor import __version__
from conductor.errors import ConductorError
from conductor.mcp_reload import RELOAD_ENV, _atomic_write, _read_config, host_homes
from conductor.mcp_server import PROTOCOL, tool_specs
from conductor.models import ROOT

MULTIMODAL_SCHEMA_VERSION = "v2"
SUPPORTED_MCP_HOSTS = ("antigravity", "cursor", "codex")


def _resolve_homes(homes=None) -> tuple[Path, Path, Path]:
    if homes is None:
        raw = host_homes()
    else:
        raw = homes
    if len(raw) == 3:
        return Path(raw[0]), Path(raw[1]), Path(raw[2])
    cursor_home, codex_home = raw
    return Path(cursor_home), Path(codex_home), Path(os.environ.get("ANTIGRAVITY_CONFIG_HOME", Path.home() / ".gemini" / "config"))


def _python_executable() -> str:
    venv_py = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return str(venv_py.resolve())
    venv_posix = ROOT / ".venv" / "bin" / "python"
    if venv_posix.is_file():
        return str(venv_posix.resolve())
    return str(Path(sys.executable).resolve())


def build_host_entry(host: str, executable: str | None = None) -> dict:
    py = executable or _python_executable()
    if host == "antigravity":
        return {
            "command": py,
            "args": ["-m", "conductor.mcp_server"],
            "env": {
                "PYTHONPATH": str(ROOT),
                RELOAD_ENV: "0",
            },
        }
    if host == "cursor":
        return {
            "command": py,
            "args": ["-m", "conductor.mcp_server"],
            "cwd": str(ROOT),
            "env": {
                RELOAD_ENV: "0",
            },
        }
    if host == "codex":
        return {
            "command": py,
            "args": ["-m", "conductor.mcp_server"],
            "cwd": str(ROOT),
            "env": {
                RELOAD_ENV: "0",
            },
        }
    raise ConductorError("invalid_args", f"不支持的 MCP 宿主: {host}")


def _sanitize_entry(entry: dict | None) -> dict | None:
    if not isinstance(entry, dict):
        return None
    result = {}
    for key in ("command", "args", "cwd", "url", "serverUrl"):
        if key in entry:
            result[key] = entry[key]
    env = entry.get("env")
    if isinstance(env, dict):
        safe_env = {}
        for key, value in env.items():
            if key in {"PYTHONPATH", RELOAD_ENV}:
                safe_env[key] = value
            else:
                safe_env[key] = "<redacted>"
        result["env"] = safe_env
    return result


def _inspect_json_host(host: str, label: str, path: Path) -> dict:
    base = {
        "host": host,
        "label": label,
        "config_path": str(path),
        "config_exists": path.exists(),
        "registered": False,
        "status": "not_registered",
        "reload_generation": None,
        "command": None,
        "detail": "尚未创建配置文件，点击一键注册将自动初始化并仅写入 conductor 条目",
        "entry_preview": None,
        "transport": "stdio",
    }
    if not path.exists():
        return base
    try:
        raw = _read_config(path)
        text = raw.decode("utf-8-sig")
        data = json.loads(text) if text.strip() else {}
    except (OSError, UnicodeError, ValueError, ConductorError) as exc:
        base.update(status="invalid", detail=f"配置文件无法解析或受保护：{exc}")
        return base
    if not isinstance(data, dict):
        base.update(status="invalid", detail="配置文件顶层必须是 JSON 对象")
        return base
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        base.update(status="invalid", detail="mcpServers 必须是 JSON 对象")
        return base
    entry = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        base.update(detail="配置文件已存在，但尚未注册 conductor MCP 条目")
        return base
    env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    base.update(
        registered=True,
        status="registered",
        reload_generation=str(env.get(RELOAD_ENV, "")) if RELOAD_ENV in env else None,
        command=entry.get("command") or entry.get("url") or entry.get("serverUrl"),
        transport="streamable_http" if ("url" in entry or "serverUrl" in entry) else "stdio",
        detail="已注册 Conductor MCP 服务",
        entry_preview=_sanitize_entry(entry),
    )
    return base


def _inspect_codex_host(path: Path) -> dict:
    base = {
        "host": "codex",
        "label": "Codex",
        "config_path": str(path),
        "config_exists": path.exists(),
        "registered": False,
        "status": "not_registered",
        "reload_generation": None,
        "command": None,
        "detail": "尚未创建 config.toml，点击一键注册将初始化并写入 [mcp_servers.conductor]",
        "entry_preview": None,
        "transport": "stdio",
    }
    if not path.exists():
        return base
    try:
        raw = _read_config(path)
        text = raw.decode("utf-8-sig")
        data = tomllib.loads(text) if text.strip() else {}
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, ConductorError) as exc:
        base.update(status="invalid", detail=f"Codex config.toml 无法解析或受保护：{exc}")
        return base
    servers = data.get("mcp_servers")
    entry = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        base.update(detail="config.toml 已存在，但尚未注册 [mcp_servers.conductor]")
        return base
    env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    base.update(
        registered=True,
        status="registered",
        reload_generation=str(env.get(RELOAD_ENV, "")) if RELOAD_ENV in env else None,
        command=entry.get("command"),
        detail="已注册 Conductor Stdio MCP 服务",
        entry_preview=_sanitize_entry(entry),
    )
    return base


def mcp_status(homes=None) -> dict:
    cursor_home, codex_home, antigravity_home = _resolve_homes(homes)
    specs = tool_specs()
    return {
        "checked_at": time.time(),
        "server": {
            "name": "conductor",
            "version": __version__,
            "protocol": PROTOCOL,
            "tool_count": len(specs),
            "multimodal_schema": MULTIMODAL_SCHEMA_VERSION,
        },
        "hosts": [
            _inspect_json_host("antigravity", "Antigravity (Agy)", antigravity_home / "mcp_config.json"),
            _inspect_json_host("cursor", "Cursor", cursor_home / "mcp.json"),
            _inspect_codex_host(codex_home / "config.toml"),
        ],
    }


def _backup_file(home: Path, path: Path) -> str | None:
    if not path.exists():
        return None
    backup_dir = home / "backups" / ("conductor-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
    backup_dir.mkdir(parents=True, exist_ok=False)
    shutil.copy2(path, backup_dir / path.name)
    return str(backup_dir)


def _install_json_host(host: str, home: Path, filename: str, *, apply: bool, executable: str | None = None) -> dict:
    path = home / filename
    if path.exists():
        raw = _read_config(path)
        text = raw.decode("utf-8-sig")
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as exc:
            raise ConductorError("mcp_config_invalid", f"{path.name} 无法解析，原文件未修改") from exc
    else:
        data = {}
    if not isinstance(data, dict):
        raise ConductorError("mcp_config_invalid", f"{path.name} 顶层必须是对象，原文件未修改")
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    if not isinstance(servers, dict):
        raise ConductorError("mcp_config_invalid", "mcpServers 必须是对象，原文件未修改")
    entry = build_host_entry(host, executable=executable)
    existing = servers.get("conductor")
    if isinstance(existing, dict) and isinstance(existing.get("env"), dict) and RELOAD_ENV in existing["env"]:
        entry["env"][RELOAD_ENV] = str(existing["env"][RELOAD_ENV])
    changed = existing != entry
    receipt = {
        "host": host,
        "config_path": str(path),
        "apply": apply,
        "changed": changed,
        "entry": _sanitize_entry(entry),
        "backup": None,
        "status": "registered" if (apply or not changed) else "dry_run",
    }
    if apply and changed:
        receipt["backup"] = _backup_file(home, path)
        servers["conductor"] = entry
        _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return receipt


def _uninstall_json_host(host: str, home: Path, filename: str) -> dict:
    path = home / filename
    if not path.exists():
        return {"host": host, "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    raw = _read_config(path)
    text = raw.decode("utf-8-sig")
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as exc:
        raise ConductorError("mcp_config_invalid", f"{path.name} 无法解析，原文件未修改") from exc
    if not isinstance(data, dict):
        raise ConductorError("mcp_config_invalid", f"{path.name} 顶层必须是对象，原文件未修改")
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "conductor" not in servers:
        return {"host": host, "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    backup = _backup_file(home, path)
    del servers["conductor"]
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"host": host, "config_path": str(path), "removed": True, "backup": backup, "status": "removed"}


_TOML_SECTION = re.compile(r"(?m)^\[([^\r\n]+)\][ \t]*(?:#[^\r\n]*)?\r?$")


def _strip_codex_conductor_sections(text: str) -> str:
    sections = list(_TOML_SECTION.finditer(text))
    if not sections:
        return text
    kept = []
    pos = 0
    for idx, match in enumerate(sections):
        start = match.start()
        end = sections[idx + 1].start() if idx + 1 < len(sections) else len(text)
        name = match.group(1).strip()
        if name in {"mcp_servers.conductor", "mcp_servers.conductor.env"}:
            kept.append(text[pos:start])
            pos = end
    kept.append(text[pos:])
    return "".join(kept).rstrip() + ("\n" if "".join(kept).strip() else "")


def _format_codex_conductor_block(entry: dict) -> str:
    args_json = json.dumps(entry["args"], ensure_ascii=False)
    lines = [
        "[mcp_servers.conductor]",
        f'command = {json.dumps(entry["command"], ensure_ascii=False)}',
        f"args = {args_json}",
        f'cwd = {json.dumps(entry["cwd"], ensure_ascii=False)}',
        "",
        "[mcp_servers.conductor.env]",
        f'{RELOAD_ENV} = {json.dumps(entry["env"][RELOAD_ENV], ensure_ascii=False)}',
        "",
    ]
    return "\n".join(lines)


def _install_codex_host(home: Path, *, apply: bool, executable: str | None = None) -> dict:
    path = home / "config.toml"
    original = _read_config(path).decode("utf-8-sig") if path.exists() else ""
    try:
        parsed = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ConductorError("mcp_config_invalid", "Codex config.toml 无法解析，原文件未修改") from exc
    entry = build_host_entry("codex", executable=executable)
    servers = parsed.get("mcp_servers") if isinstance(parsed.get("mcp_servers"), dict) else {}
    existing = servers.get("conductor") if isinstance(servers, dict) else None
    if isinstance(existing, dict) and isinstance(existing.get("env"), dict) and RELOAD_ENV in existing["env"]:
        entry["env"][RELOAD_ENV] = str(existing["env"][RELOAD_ENV])
    stripped = _strip_codex_conductor_sections(original)
    updated = (stripped.rstrip() + "\n\n" if stripped.strip() else "") + _format_codex_conductor_block(entry)
    try:
        after = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise ConductorError("mcp_config_invalid", "Codex 配置生成结果无法解析") from exc
    before_others = {k: v for k, v in servers.items() if k != "conductor"}
    after_servers = after.get("mcp_servers", {})
    after_others = {k: v for k, v in after_servers.items() if k != "conductor"}
    if before_others != after_others:
        raise ConductorError("mcp_config_invalid", "其他 Codex MCP 配置发生非预期变化，已中止写入")
    changed = existing != entry or not path.exists()
    receipt = {
        "host": "codex",
        "config_path": str(path),
        "apply": apply,
        "changed": changed,
        "entry": _sanitize_entry(entry),
        "backup": None,
        "status": "registered" if (apply or not changed) else "dry_run",
    }
    if apply and changed:
        receipt["backup"] = _backup_file(home, path)
        _atomic_write(path, updated)
    return receipt


def _uninstall_codex_host(home: Path) -> dict:
    path = home / "config.toml"
    if not path.exists():
        return {"host": "codex", "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    original = _read_config(path).decode("utf-8-sig")
    try:
        parsed = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ConductorError("mcp_config_invalid", "Codex config.toml 无法解析，原文件未修改") from exc
    servers = parsed.get("mcp_servers")
    if not isinstance(servers, dict) or "conductor" not in servers:
        return {"host": "codex", "config_path": str(path), "removed": False, "backup": None, "status": "not_registered"}
    updated = _strip_codex_conductor_sections(original)
    tomllib.loads(updated) if updated.strip() else {}
    backup = _backup_file(home, path)
    _atomic_write(path, updated)
    return {"host": "codex", "config_path": str(path), "removed": True, "backup": backup, "status": "removed"}


def install_mcp_host(host: str, *, apply: bool = True, homes=None, executable: str | None = None) -> dict:
    if host not in SUPPORTED_MCP_HOSTS:
        raise ConductorError("invalid_args", f"未知 MCP 宿主: {host}")
    cursor_home, codex_home, antigravity_home = _resolve_homes(homes)
    if host == "antigravity":
        return _install_json_host("antigravity", antigravity_home, "mcp_config.json", apply=apply, executable=executable)
    if host == "cursor":
        return _install_json_host("cursor", cursor_home, "mcp.json", apply=apply, executable=executable)
    return _install_codex_host(codex_home, apply=apply, executable=executable)


def uninstall_mcp_host(host: str, *, homes=None) -> dict:
    if host not in SUPPORTED_MCP_HOSTS:
        raise ConductorError("invalid_args", f"未知 MCP 宿主: {host}")
    cursor_home, codex_home, antigravity_home = _resolve_homes(homes)
    if host == "antigravity":
        return _uninstall_json_host("antigravity", antigravity_home, "mcp_config.json")
    if host == "cursor":
        return _uninstall_json_host("cursor", cursor_home, "mcp.json")
    return _uninstall_codex_host(codex_home)


def probe_mcp_server(*, timeout: float = 10.0) -> dict:
    """Run a side-effect-free stdio MCP initialize + tools/list handshake."""
    started = time.perf_counter()
    py = _python_executable()
    requests = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "conductor-probe", "version": __version__}}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + "\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    try:
        completed = subprocess.run(
            [py, "-m", "conductor.mcp_server", "--worker"],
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
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    responses = {}
    for line in lines:
        try:
            msg = json.loads(line)
            if isinstance(msg, dict) and "id" in msg:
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
        "tool_names": [item.get("name") for item in tools if isinstance(item, dict)],
        "stderr": completed.stderr.strip()[:1000] if not ok else "",
    }
