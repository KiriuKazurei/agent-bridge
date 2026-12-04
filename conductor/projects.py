"""Global recent-project registry shared between MCP dispatchers and the desktop UI."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_DEFAULT_LIMIT = 20
_MAX_ENTRIES = 30


def _skip_default_registry_in_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and not os.environ.get("AGENT_BRIDGE_PROJECTS_FILE")


def registry_path() -> Path:
    override = os.environ.get("AGENT_BRIDGE_PROJECTS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".conductor" / "projects.json"


def normalize_project_path(project_path: str | Path) -> str:
    text = str(project_path or "").strip()
    if not text:
        return ""
    try:
        return Path(text).expanduser().resolve().as_posix()
    except OSError:
        return Path(text).expanduser().as_posix()


def _load_entries(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("projects") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            norm = normalize_project_path(item)
            last_used = 0.0
            source = ""
        elif isinstance(item, dict):
            norm = normalize_project_path(item.get("path", ""))
            try:
                last_used = float(item.get("last_used") or 0.0)
            except (TypeError, ValueError):
                last_used = 0.0
            source = str(item.get("source") or "")
        else:
            continue
        if not norm:
            continue
        key = os.path.normcase(norm)
        if key in seen:
            continue
        seen.add(key)
        entries.append({"path": norm, "last_used": last_used, "source": source})
    return entries


def _write_entries(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": time.time(),
        "projects": entries,
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def record_project(
    project_path: str | Path,
    *,
    source: str = "dispatch",
    max_entries: int = _MAX_ENTRIES,
) -> list[str]:
    """Record a project directory in the global recent-project registry."""
    if _skip_default_registry_in_pytest():
        return []
    norm = normalize_project_path(project_path)
    if not norm or not Path(norm).is_dir():
        return list_recent_projects(limit=max_entries)

    now = time.time()
    target_key = os.path.normcase(norm)
    reg = registry_path()

    with _LOCK:
        existing = _load_entries(reg)
        updated: list[dict[str, Any]] = [
            {"path": norm, "last_used": now, "source": source},
        ]
        for entry in existing:
            if os.path.normcase(entry["path"]) == target_key:
                continue
            if Path(entry["path"]).is_dir():
                updated.append(entry)
        updated.sort(key=lambda item: float(item.get("last_used") or 0.0), reverse=True)
        updated = updated[: max(1, int(max_entries))]
        try:
            _write_entries(reg, updated)
        except OSError:
            pass
        return [item["path"] for item in updated]


def list_recent_projects(limit: int = _DEFAULT_LIMIT) -> list[str]:
    """Return existing recently-used project paths ordered by recency."""
    if _skip_default_registry_in_pytest():
        return []
    reg = registry_path()
    with _LOCK:
        entries = _load_entries(reg)
    entries.sort(key=lambda item: float(item.get("last_used") or 0.0), reverse=True)
    valid: list[str] = []
    for entry in entries:
        if Path(entry["path"]).is_dir():
            valid.append(entry["path"])
            if len(valid) >= max(1, int(limit)):
                break
    return valid
