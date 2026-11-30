"""Bump registered Conductor MCP configs so hosts recreate the client.

The desktop one-click action uses this. It reuses ledger request receipts without
changing tasks, approvals or budgets; receipts omit other servers' credentials.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import tomllib
import uuid

from conductor.errors import ConductorError
from conductor.models import check_request_id, utcnow
from conductor.runtime import request_project_restart
from conductor.idempotency import IdempotencyStore
from conductor.ledger import Ledger


RELOAD_ENV = "CONDUCTOR_MCP_RELOAD"
_SECTION = re.compile(r"(?m)^\[([^\r\n]+)\][ \t]*(?:#[^\r\n]*)?\r?$")
_VALUE = re.compile(rf'(?m)^{RELOAD_ENV}[ \t]*=[ \t]*(?:"[^"\r\n]*"|\'[^\'\r\n]*\')[ \t]*\r?\n?')
_MAX_CONFIG = 1_048_576


def antigravity_config_home() -> Path:
    return Path(os.environ.get("ANTIGRAVITY_CONFIG_HOME", Path.home() / ".gemini" / "config"))


def host_homes() -> tuple[Path, Path, Path]:
    return (
        Path(os.environ.get("CURSOR_HOME", Path.home() / ".cursor")),
        Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")),
        antigravity_config_home(),
    )


def _read_config(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ConductorError("mcp_reload_failed", f"{path.name} 不是普通文件，未改写")
    if path.stat().st_size > _MAX_CONFIG:
        raise ConductorError("mcp_reload_failed", f"{path.name} 过大，未改写")
    return path.read_bytes()


def _atomic_write(path: Path, text: str) -> None:
    if path.is_symlink():
        raise ConductorError("mcp_reload_failed", f"{path.name} 不是普通文件，未改写")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".mcp-reload-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _prepare_json_mcp(path: Path, label: str, generation: str, changes: list) -> dict:
    if not path.exists():
        return {"updated": False, "reason": "missing"}
    original = _read_config(path)
    try:
        data = json.loads(original.decode("utf-8-sig") or "{}")
    except json.JSONDecodeError as exc:
        raise ConductorError("mcp_reload_failed", f"{label} {path.name} 无法解析，未改写") from exc
    except ConductorError:
        raise
    if not isinstance(data, dict):
        raise ConductorError("mcp_reload_failed", f"{label} {path.name} 顶层必须是对象，未改写")
    servers = data.get("mcpServers")
    entry = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        return {"updated": False, "reason": "not_registered"}
    env = entry.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict):
        raise ConductorError("mcp_reload_failed", "conductor.env 必须是对象，未改写")
    env[RELOAD_ENV] = generation
    entry["env"] = env
    changes.append((path, original, json.dumps(data, ensure_ascii=False, indent=2) + "\n"))
    return {"updated": True}


def _prepare_cursor_mcp(path: Path, generation: str, changes: list) -> dict:
    return _prepare_json_mcp(path, "Cursor", generation, changes)


def _prepare_antigravity_mcp(path: Path, generation: str, changes: list) -> dict:
    return _prepare_json_mcp(path, "Antigravity", generation, changes)


def _insert_codex_env(text: str, generation: str) -> str:
    sections = list(_SECTION.finditer(text))
    conductor = env = None
    for index, section in enumerate(sections):
        name = section.group(1).strip()
        end = sections[index + 1].start() if index + 1 < len(sections) else len(text)
        if name == "mcp_servers.conductor":
            conductor = (section.end(), end)
        elif name == "mcp_servers.conductor.env":
            env = (section.end(), end)
    if conductor is None:
        raise ConductorError("mcp_reload_failed", "Codex Conductor 配置不是独立表，未改写")
    line = f'{RELOAD_ENV} = "{generation}"\n'
    if env:
        header_end, section_end = env
        body = text[header_end:section_end]
        if _VALUE.search(body):
            body = _VALUE.sub(line, body, count=1)
        else:
            body = "\n" + line + body.lstrip("\r\n")
        return text[:header_end] + body + text[section_end:]
    header_end, section_end = conductor
    block = text[:section_end].rstrip() + f"\n\n[mcp_servers.conductor.env]\n{line}"
    return block + text[section_end:]


def _prepare_codex_mcp(path: Path, generation: str, changes: list) -> dict:
    if not path.exists():
        return {"updated": False, "reason": "missing"}
    original_bytes = _read_config(path)
    original = original_bytes.decode("utf-8-sig")
    try:
        parsed = tomllib.loads(original) if original.strip() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ConductorError("mcp_reload_failed", "Codex config.toml 无法解析，未改写") from exc
    servers = parsed.get("mcp_servers", {})
    conductor = servers.get("conductor") if isinstance(servers, dict) else None
    if not isinstance(conductor, dict):
        return {"updated": False, "reason": "not_registered"}
    updated = _insert_codex_env(original, generation)
    try:
        after = tomllib.loads(updated).get("mcp_servers", {})
    except tomllib.TOMLDecodeError as exc:
        raise ConductorError("mcp_reload_failed", "Codex 配置改写后无法解析，未改写") from exc
    before_others = {key: value for key, value in servers.items() if key != "conductor"}
    after_others = {key: value for key, value in after.items() if key != "conductor"}
    after_conductor = after.get("conductor", {})
    same_command = after_conductor.get("command") == conductor.get("command")
    env = after_conductor.get("env") if isinstance(after_conductor.get("env"), dict) else {}
    if before_others != after_others or not same_command or env.get(RELOAD_ENV) != generation:
        raise ConductorError("mcp_reload_failed", "Codex 其他 MCP 条目不能变化，未改写")
    if updated != original:
        changes.append((path, original_bytes, updated if updated.endswith("\n") else updated + "\n"))
    return {"updated": True}


def reload_registered_mcp(
    project,
    request_id: str,
    cursor_home: Path,
    codex_home: Path,
    antigravity_home: Path | None = None,
) -> dict:
    """Restart signal plus a new host generation. Same request_id does not bump twice."""
    check_request_id(request_id)
    ledger = Ledger(project)
    def reload():
        generation = uuid.uuid4().hex
        changes, committed = [], []
        cursor = _prepare_cursor_mcp(Path(cursor_home) / "mcp.json", generation, changes)
        codex = _prepare_codex_mcp(Path(codex_home) / "config.toml", generation, changes)
        antigravity = (
            _prepare_antigravity_mcp(Path(antigravity_home) / "mcp_config.json", generation, changes)
            if antigravity_home is not None
            else {"updated": False, "reason": "skipped"}
        )
        try:
            for path, original, updated in changes:
                if path.read_bytes() != original:
                    raise ConductorError("mcp_reload_failed", f"{path.name} 已被其他程序修改，请重试")
                _atomic_write(path, updated)
                committed.append((path, original, updated))
        except (OSError, ConductorError) as exc:
            unrestored = []
            for path, original, updated in reversed(committed):
                try:
                    if path.read_bytes() != updated.encode("utf-8"):
                        raise OSError("配置已再次变化")
                    _atomic_write(path, original.decode("utf-8"))
                except (OSError, ConductorError):
                    unrestored.append(path.name)
            detail = "；未能恢复：" + ", ".join(unrestored) if unrestored else "；已恢复本次配置改动"
            raise ConductorError("mcp_reload_failed", "MCP 配置更新失败：" + str(exc) + detail) from exc
        restart = request_project_restart(project, request_id)
        mcp_payload = {"generation": generation, "cursor": cursor, "codex": codex}
        if antigravity_home is not None:
            mcp_payload["antigravity"] = antigravity
        receipt = {"request_id": request_id, "restart": {"generation": restart["generation"]},
            "mcp": mcp_payload, "created_at": utcnow()}
        _atomic_write(ledger.root / "mcp-reload.json", json.dumps(receipt, ensure_ascii=False) + "\n")
        return receipt
    idempotency_payload = {"cursor_home": str(cursor_home), "codex_home": str(codex_home)}
    if antigravity_home is not None:
        idempotency_payload["antigravity_home"] = str(antigravity_home)
    try:
        return IdempotencyStore(ledger, "mcp-reload").run("reload", request_id, idempotency_payload, reload)
    finally:
        ledger.close()
