"""Local & remote version inspection, update, and 3-day rollback manager for Agents and CLIs."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from conductor.errors import BridgeError
from conductor.executors import merged_path_env, resolve_cli_binary

ROLLBACK_TTL_SECONDS = 3 * 24 * 3600  # 3 days (72 hours)

_SEMVER_RE = re.compile(r"(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)")
_CALVER_RE = re.compile(r"(\d{4}\.\d{2}\.\d{2}(?:-[0-9A-Za-z.]+)?)")


def _default_state_dir() -> Path:
    env = os.environ.get("BRIDGE_VERSION_STATE_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".agent-bridge" / "version-history").resolve()


def parse_version_text(raw: str) -> str:
    """Extract a clean version string from CLI `--version` or metadata output."""
    text = (raw or "").strip()
    if not text:
        return ""
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        m = _CALVER_RE.search(stripped)
        if m:
            return m.group(1)
        m = _SEMVER_RE.search(stripped)
        if m:
            return m.group(1)
    return ""


def _version_sort_key(ver: str) -> tuple[int, ...]:
    parts = [int(p) for p in re.findall(r"\d+", ver or "")]
    return tuple(parts)


def compare_versions(local_ver: str, remote_ver: str) -> str:
    """Compare local vs remote version. Returns 'latest', 'outdated', 'ahead', or 'unknown'."""
    lv = (local_ver or "").strip()
    rv = (remote_ver or "").strip()
    if not lv or not rv:
        return "unknown"
    if lv == rv:
        return "latest"
    lk = _version_sort_key(lv)
    rk = _version_sort_key(rv)
    if lk and rk:
        max_len = max(len(lk), len(rk))
        lk_pad = lk + (0,) * (max_len - len(lk))
        rk_pad = rk + (0,) * (max_len - len(rk))
        if lk_pad < rk_pad:
            return "outdated"
        if lk_pad > rk_pad:
            return "ahead"
        return "latest"
    return "outdated" if lv != rv else "latest"


def format_remaining(seconds: float) -> str:
    secs = max(0, int(seconds))
    days = secs // 86400
    hours = (secs % 86400) // 3600
    mins = (secs % 3600) // 60
    if days > 0:
        return f"{days}天{hours}小时"
    if hours > 0:
        return f"{hours}小时{mins}分钟"
    return f"{max(1, mins)}分钟"


def _run_cmd(args: list[str], *, timeout: float = 12.0) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["PATH"] = merged_path_env()
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "check": False,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(args, **kwargs)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        err = exc.stderr if isinstance(exc.stderr, str) else "命令执行超时"
        return 124, out, err
    except OSError as exc:
        return 127, "", str(exc)


def _wrap_cli_exec(binary: str, args: list[str]) -> list[str]:
    if os.name == "nt":
        lower = binary.lower()
        if lower.endswith(".ps1"):
            search_path = merged_path_env()
            shell = shutil.which("pwsh", path=search_path) or shutil.which("powershell", path=search_path) or "powershell"
            return [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary, *args]
        if lower.endswith((".cmd", ".bat")):
            return ["cmd.exe", "/c", binary, *args]
    return [binary, *args]


def _resolve_npm_binary() -> str | None:
    search_path = merged_path_env()
    if os.name == "nt":
        for name in ("npm.cmd", "npm.exe", "npm"):
            found = shutil.which(name, path=search_path)
            if found:
                return found
    return shutil.which("npm", path=search_path)


def _read_npm_installed_version(binary_path: str, npm_package: str) -> str:
    if not binary_path or not npm_package:
        return ""
    parent = Path(binary_path).resolve().parent
    pkg_parts = npm_package.split("/")
    for base in (parent / "node_modules", parent.parent / "node_modules"):
        pkg_json = base.joinpath(*pkg_parts, "package.json")
        ver = _read_package_json_version(pkg_json)
        if ver:
            return ver
    return ""


def _cursor_launcher_version(binary: str) -> str:
    shim = Path(binary)
    if shim.name.lower() not in {"cursor-agent.cmd", "cursor-agent.ps1", "agent.cmd", "agent.ps1"}:
        return ""
    # The Windows launcher runs its sibling node.exe, or a build under versions/.
    # Ask the launcher itself when multiple builds could be selected.
    if (shim.parent / "node.exe").is_file():
        return ""
    try:
        builds = [p for p in (shim.parent / "versions").iterdir()
                  if re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(?:-\d{2}-\d{2}-\d{2})?-[a-f0-9]+", p.name)
                  and p.is_dir()]
    except OSError:
        return ""
    if len(builds) == 1 and all((builds[0] / name).is_file() for name in ("node.exe", "index.js")):
        return builds[0].name
    return ""


def _find_in_windows_uninstall(keywords: tuple[str, ...]) -> tuple[str, str]:
    if os.name != "nt":
        return "", ""
    try:
        import winreg  # type: ignore
    except ImportError:
        return "", ""

    hives = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    lower_keys = tuple(k.lower() for k in keywords)
    for root, subkey in hives:
        try:
            with winreg.OpenKey(root, subkey) as parent:
                count = winreg.QueryInfoKey(parent)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(parent, idx)
                        with winreg.OpenKey(parent, name) as item:
                            display_name = ""
                            display_ver = ""
                            install_loc = ""
                            try:
                                display_name = str(winreg.QueryValueEx(item, "DisplayName")[0] or "")
                            except OSError:
                                pass
                            if not display_name:
                                continue
                            dn_lower = display_name.lower()
                            if not any(k in dn_lower for k in lower_keys):
                                continue
                            try:
                                display_ver = str(winreg.QueryValueEx(item, "DisplayVersion")[0] or "").strip()
                            except OSError:
                                pass
                            try:
                                install_loc = str(winreg.QueryValueEx(item, "InstallLocation")[0] or "").strip()
                            except OSError:
                                pass
                            if not install_loc:
                                try:
                                    icon_val = str(winreg.QueryValueEx(item, "DisplayIcon")[0] or "").strip()
                                    if icon_val:
                                        install_loc = str(Path(icon_val.split(",")[0].strip().strip('"')).parent)
                                except OSError:
                                    pass
                            if display_ver or install_loc:
                                return display_ver, install_loc
                    except OSError:
                        continue
        except OSError:
            continue
    return "", ""


def _http_get_json(url: str, *, timeout: float = 5.0) -> tuple[dict[str, Any] | None, str]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "AgentBridge-VersionManager/2.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return (data if isinstance(data, dict) else None), ""
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return None, str(exc)


def _read_package_json_version(path: Path) -> str:
    try:
        if not path.is_file():
            return ""
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return str(data.get("version") or "").strip()
    except (OSError, ValueError):
        pass
    return ""


def _detect_codex_desktop() -> tuple[str, str]:
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    cache_path = codex_home / "models_cache.json"
    version = ""
    install_path = ""
    try:
        if cache_path.is_file():
            data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                version = str(data.get("client_version") or "").strip()
                install_path = str(cache_path)
    except (OSError, ValueError):
        pass
    cfg_path = codex_home / "config.toml"
    if cfg_path.is_file():
        try:
            text = cfg_path.read_text(encoding="utf-8-sig", errors="replace")
            m_cli = re.search(r"CODEX_CLI_PATH\s*=\s*['\"]([^'\"]+)['\"]", text)
            if m_cli:
                install_path = m_cli.group(1)
            if not version:
                m_ver = re.search(r"BROWSER_USE_CODEX_APP_VERSION\s*=\s*['\"]([^'\"]+)['\"]", text)
                if m_ver:
                    version = m_ver.group(1)
        except OSError:
            pass
    return version, install_path


def _detect_cursor_desktop() -> tuple[str, str]:
    candidates: list[Path] = []
    cursor_bin = shutil.which("cursor", path=merged_path_env())
    if cursor_bin:
        p = Path(cursor_bin).resolve()
        for parent in [p.parent.parent, p.parent.parent / "resources" / "app", p.parent]:
            candidates.append(parent / "package.json")
    local_app = Path(os.environ.get("LOCALAPPDATA") or "")
    if local_app.is_dir():
        candidates.append(local_app / "Programs" / "cursor" / "resources" / "app" / "package.json")
    for drive in ("C:", "D:", "E:", "K:"):
        candidates.append(Path(f"{drive}/Applications/Cursor/cursor/resources/app/package.json"))
        candidates.append(Path(f"{drive}/Applications/Cursor/resources/app/package.json"))
    for pkg in candidates:
        ver = _read_package_json_version(pkg)
        if ver:
            return ver, str(pkg.parent.parent.parent)
    return _find_in_windows_uninstall(("cursor",))


def _detect_antigravity_desktop() -> tuple[str, str]:
    candidates: list[Path] = []
    search_path = merged_path_env()
    for cmd_name in ("antigravity", "agy"):
        bin_path = shutil.which(cmd_name, path=search_path)
        if bin_path:
            p = Path(bin_path).resolve()
            candidates.append(p.parent.parent / "resources" / "app" / "package.json")
            candidates.append(p.parent.parent / "package.json")
    reg_ver, reg_loc = _find_in_windows_uninstall(("antigravity",))
    if reg_loc:
        candidates.insert(0, Path(reg_loc) / "resources" / "app" / "package.json")
    local_app = Path(os.environ.get("LOCALAPPDATA") or "")
    if local_app.is_dir():
        candidates.append(local_app / "Programs" / "Antigravity" / "resources" / "app" / "package.json")
        candidates.append(local_app / "Programs" / "antigravity" / "resources" / "app" / "package.json")
    for drive in ("C:", "D:", "E:", "K:"):
        candidates.append(Path(f"{drive}/AI/Antigravity/resources/app/package.json"))
        candidates.append(Path(f"{drive}/Applications/Antigravity/resources/app/package.json"))
        candidates.append(Path(f"{drive}/Program Files/Antigravity/resources/app/package.json"))
    for pkg in candidates:
        ver = _read_package_json_version(pkg)
        if ver:
            return ver, str(pkg.parent.parent.parent)
    if reg_ver or reg_loc:
        return reg_ver, reg_loc
    gemini_dir = Path.home() / ".gemini" / "antigravity"
    if gemini_dir.is_dir():
        return "", str(gemini_dir)
    return "", ""


def _detect_claude_desktop() -> tuple[str, str]:
    local_app = Path(os.environ.get("LOCALAPPDATA") or "")
    if local_app.is_dir():
        claude_dir = local_app / "AnthropicClaude"
        if claude_dir.is_dir():
            app_dirs = sorted(
                [d for d in claude_dir.glob("app-*") if d.is_dir()],
                key=lambda d: _version_sort_key(d.name),
                reverse=True,
            )
            if app_dirs:
                ver = parse_version_text(app_dirs[0].name)
                return ver, str(app_dirs[0])
    return _find_in_windows_uninstall(("claude",))


def _detect_npm_prefix_for_binary(binary_path: str) -> str:
    """If a CLI shim lives in a custom npm bin dir (e.g. K:\\AI\\npm\\codex.ps1), return that prefix."""
    if not binary_path:
        return ""
    parent = Path(binary_path).resolve().parent
    if (parent / "node_modules").is_dir():
        return str(parent)
    return ""


ITEM_SPECS: list[dict[str, Any]] = [
    {
        "id": "codex-cli",
        "name": "Codex CLI",
        "host": "codex",
        "category": "cli",
        "npm_package": "@openai/codex",
        "remote_kind": "npm",
        "update_kind": "npm",
        "notes": "OpenAI Codex 命令行执行端",
    },
    {
        "id": "claude-cli",
        "name": "Claude Code CLI",
        "host": "claude",
        "category": "cli",
        "npm_package": "@anthropic-ai/claude-code",
        "remote_kind": "npm",
        "update_kind": "npm",
        "notes": "Anthropic Claude Code 命令行执行端",
    },
    {
        "id": "cursor-cli",
        "name": "Cursor Agent CLI",
        "host": "cursor",
        "category": "cli",
        "npm_package": "",
        "remote_kind": "cursor_cli",
        "update_kind": "cursor_cli",
        "notes": "Cursor Agent 命令行工具 (cursor-agent)",
    },
    {
        "id": "antigravity-cli",
        "name": "Antigravity CLI",
        "host": "antigravity",
        "category": "cli",
        "npm_package": "",
        "remote_kind": "none",
        "update_kind": "manual",
        "notes": "Antigravity 命令行工具 (agy)",
    },
    {
        "id": "codex-app",
        "name": "Codex Desktop",
        "host": "codex",
        "category": "agent",
        "npm_package": "@openai/codex",
        "remote_kind": "npm",
        "update_kind": "desktop_managed",
        "notes": "Codex 桌面应用（与 @openai/codex 协议版本同步参考）",
    },
    {
        "id": "cursor-app",
        "name": "Cursor IDE",
        "host": "cursor",
        "category": "agent",
        "npm_package": "",
        "remote_kind": "cursor_desktop",
        "update_kind": "desktop_managed",
        "notes": "Cursor 桌面编辑器客户端",
    },
    {
        "id": "antigravity-app",
        "name": "Antigravity IDE",
        "host": "antigravity",
        "category": "agent",
        "npm_package": "",
        "remote_kind": "none",
        "update_kind": "desktop_managed",
        "notes": "Antigravity 桌面客户端",
    },
    {
        "id": "claude-app",
        "name": "Claude Desktop",
        "host": "claude",
        "category": "agent",
        "npm_package": "",
        "remote_kind": "none",
        "update_kind": "desktop_managed",
        "notes": "Claude 桌面客户端",
    },
]

_SPEC_BY_ID = {spec["id"]: spec for spec in ITEM_SPECS}


class VersionManager:
    """Inspects local/remote versions, performs updates & rollbacks, and auto-cleans 3-day backups."""

    def __init__(
        self,
        *,
        state_dir: Path | str | None = None,
        rollback_ttl_seconds: float = ROLLBACK_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
        cmd_runner: Callable[[list[str], float], tuple[int, str, str]] | None = None,
        remote_fetcher: Callable[[dict[str, Any]], tuple[str, str]] | None = None,
        local_detector: Callable[[dict[str, Any]], tuple[bool, str, str]] | None = None,
    ):
        self.state_dir = Path(state_dir).resolve() if state_dir is not None else _default_state_dir()
        self.backups_dir = self.state_dir / "backups"
        self.history_path = self.state_dir / "history.json"
        self.rollback_ttl_seconds = float(rollback_ttl_seconds)
        self._clock = clock
        self._cmd_runner = cmd_runner or (lambda args, timeout: _run_cmd(args, timeout=timeout))
        self._remote_fetcher = remote_fetcher
        self._local_detector = local_detector

        self._lock = threading.Lock()
        self._items_cache: dict[str, dict[str, Any]] = {}
        self._last_checked_at: float = 0.0
        self._scan_thread: threading.Thread | None = None
        self._check_remote = False
        self._jobs: dict[str, dict[str, Any]] = {}
        self._last_cleanup: dict[str, Any] = {"cleaned": [], "timestamp": 0.0}

        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.cleanup_expired_backups()

    # ── Persistence & 3-day auto-cleanup ───────────────────────────

    def _load_history(self) -> dict[str, Any]:
        if not self.history_path.is_file():
            return {"records": {}, "cleaned_log": []}
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("records", {})
                data.setdefault("cleaned_log", [])
                return data
        except (OSError, ValueError):
            pass
        return {"records": {}, "cleaned_log": []}

    def _save_history(self, data: dict[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.history_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.history_path)

    def cleanup_expired_backups(self, now: float | None = None) -> dict[str, Any]:
        """Remove rollback records and backup directories older than `rollback_ttl_seconds` (3 days)."""
        ts = self._clock() if now is None else float(now)
        cleaned: list[dict[str, Any]] = []
        with self._lock:
            history = self._load_history()
            records = history.get("records", {})
            expired_ids: list[str] = []
            for item_id, rec in list(records.items()):
                expires_at = float(rec.get("expires_at") or 0.0)
                if expires_at > 0 and ts >= expires_at:
                    expired_ids.append(item_id)
            for item_id in expired_ids:
                rec = records.pop(item_id)
                backup_path = str(rec.get("backup_path") or "").strip()
                removed_files = False
                if backup_path:
                    bp = Path(backup_path)
                    try:
                        if bp.is_dir():
                            shutil.rmtree(bp, ignore_errors=True)
                            removed_files = True
                        elif bp.is_file():
                            bp.unlink(missing_ok=True)
                            removed_files = True
                    except OSError:
                        pass
                entry = {
                    "id": item_id,
                    "previous_version": rec.get("previous_version", ""),
                    "expired_at": rec.get("expires_at", 0.0),
                    "cleaned_at": ts,
                    "removed_files": removed_files,
                }
                cleaned.append(entry)
                history.setdefault("cleaned_log", []).append(entry)

            # Also sweep orphan backup dirs whose mtime exceeds TTL
            if self.backups_dir.is_dir():
                active_paths = {
                    str(Path(str(r.get("backup_path"))).resolve())
                    for r in records.values()
                    if r.get("backup_path")
                }
                for item_dir in self.backups_dir.iterdir():
                    if not item_dir.is_dir():
                        continue
                    for ver_dir in list(item_dir.iterdir()):
                        try:
                            resolved = str(ver_dir.resolve())
                            if resolved in active_paths:
                                continue
                            age = ts - ver_dir.stat().st_mtime
                            if age >= self.rollback_ttl_seconds:
                                if ver_dir.is_dir():
                                    shutil.rmtree(ver_dir, ignore_errors=True)
                                else:
                                    ver_dir.unlink(missing_ok=True)
                        except OSError:
                            continue

            if cleaned:
                history["cleaned_log"] = history["cleaned_log"][-50:]
                self._save_history(history)
            self._last_cleanup = {"cleaned": cleaned, "timestamp": ts}
        return {"cleaned": cleaned, "count": len(cleaned), "timestamp": ts}

    def _record_update_backup(
        self,
        item_id: str,
        previous_version: str,
        new_version: str,
        *,
        install_path: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ts = self._clock()
        expires_at = ts + self.rollback_ttl_seconds
        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", previous_version or "unknown")
        backup_dir = self.backups_dir / item_id / safe_ver
        backup_dir.mkdir(parents=True, exist_ok=True)

        # Save metadata manifest inside backup directory
        manifest = {
            "id": item_id,
            "previous_version": previous_version,
            "new_version": new_version,
            "install_path": install_path,
            "backed_up_at": ts,
            "expires_at": expires_at,
            **(extra or {}),
        }
        (backup_dir / "backup_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # If binary is a standalone file (e.g. non-npm shim), copy a lightweight backup copy
        if install_path:
            src = Path(install_path)
            if src.is_file() and src.stat().st_size <= 64 * 1024 * 1024:
                try:
                    shutil.copy2(src, backup_dir / src.name)
                except OSError:
                    pass

        record = {
            "id": item_id,
            "previous_version": previous_version,
            "current_version": new_version,
            "updated_at": ts,
            "expires_at": expires_at,
            "backup_path": str(backup_dir),
            "install_path": install_path,
            **(extra or {}),
        }
        with self._lock:
            history = self._load_history()
            old_rec = history.get("records", {}).get(item_id)
            if old_rec and old_rec.get("backup_path") and old_rec["backup_path"] != str(backup_dir):
                shutil.rmtree(Path(old_rec["backup_path"]), ignore_errors=True)
            history.setdefault("records", {})[item_id] = record
            self._save_history(history)
        return record

    def _clear_rollback_record(self, item_id: str) -> None:
        with self._lock:
            history = self._load_history()
            rec = history.get("records", {}).pop(item_id, None)
            if rec and rec.get("backup_path"):
                shutil.rmtree(Path(rec["backup_path"]), ignore_errors=True)
            self._save_history(history)

    # ── Local & Remote Detection ───────────────────────────────────

    def _detect_local(self, spec: dict[str, Any]) -> tuple[bool, str, str]:
        if self._local_detector is not None:
            return self._local_detector(spec)
        item_id = spec["id"]
        if spec["category"] == "cli":
            binary = resolve_cli_binary(spec["host"])
            if not binary and spec["host"] == "antigravity":
                binary = shutil.which("antigravity", path=merged_path_env())
            if not binary:
                return False, "", ""
            if spec["host"] == "cursor":
                version = _cursor_launcher_version(binary)
                if version:
                    return True, version, binary
            code, out, err = self._cmd_runner(_wrap_cli_exec(binary, ["--version"]), 10.0)
            version = parse_version_text(out) or parse_version_text(err)
            if not version and spec.get("npm_package"):
                version = _read_npm_installed_version(binary, spec["npm_package"])
            return True, version, binary

        if item_id == "codex-app":
            ver, path = _detect_codex_desktop()
            return bool(ver or path), ver, path
        if item_id == "cursor-app":
            ver, path = _detect_cursor_desktop()
            return bool(ver or path), ver, path
        if item_id == "antigravity-app":
            ver, path = _detect_antigravity_desktop()
            return bool(ver or path), ver, path
        if item_id == "claude-app":
            ver, path = _detect_claude_desktop()
            return bool(ver or path), ver, path
        return False, "", ""

    def _fetch_remote(self, spec: dict[str, Any]) -> tuple[str, str]:
        if self._remote_fetcher is not None:
            return self._remote_fetcher(spec)
        kind = spec.get("remote_kind", "none")
        if kind == "npm" and spec.get("npm_package"):
            pkg = spec["npm_package"]
            url = f"https://registry.npmjs.org/{pkg}/latest"
            data, err = _http_get_json(url, timeout=5.0)
            if data and data.get("version"):
                return str(data["version"]).strip(), ""
            return "", err or "无法解析 npm 远程版本"
        if kind == "cursor_desktop":
            url = "https://www.cursor.com/api/download?platform=win32-x64&releaseTrack=stable"
            data, err = _http_get_json(url, timeout=5.0)
            if data:
                ver = str(data.get("version") or "").strip()
                if ver:
                    return ver, ""
            return "", err or "无法获取 Cursor 远程版本"
        if kind == "cursor_cli":
            # Cursor CLI manages its own version feed; no public unauthenticated JSON endpoint
            return "", "支持内置 update 命令检查更新"
        return "", "暂无公开远程版本接口"

    @staticmethod
    def _pending_item(spec: dict[str, Any]) -> dict[str, Any]:
        return {
            **{key: spec[key] for key in ("id", "name", "host", "category", "notes", "npm_package", "update_kind")},
            "installed": False,
            "local_version": "",
            "remote_version": "",
            "remote_error": "",
            "install_path": "",
            "status": "pending",
            "can_update": False,
            "checked_at": 0.0,
        }

    def _with_remote(self, item: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        try:
            version, error = self._fetch_remote(spec)
        except Exception as exc:
            version, error = "", str(exc)
        result = dict(item, remote_version=version, remote_error=error)
        if item["installed"]:
            result["status"] = compare_versions(item["local_version"], version)
        return result

    def _inspect_one(self, spec: dict[str, Any], *, fetch_remote: bool) -> dict[str, Any]:
        item = self._pending_item(spec)
        installed, version, path = self._detect_local(spec)
        with self._lock:
            previous = self._items_cache.get(spec["id"], {})
        item.update(
            installed=installed, local_version=version, install_path=path,
            remote_version=previous.get("remote_version", ""),
            remote_error=previous.get("remote_error", ""),
            status=compare_versions(version, previous.get("remote_version", "")) if installed else "not_installed",
            can_update=spec["update_kind"] == "npm" or (installed and spec["update_kind"] == "cursor_cli"),
            checked_at=self._clock(),
        )
        return self._with_remote(item, spec) if fetch_remote else item

    def _scan_all(self) -> None:
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                with self._lock:
                    previous = self._items_cache.copy()
                local = {pool.submit(self._inspect_one, spec, fetch_remote=False): spec for spec in ITEM_SPECS}
                for future in concurrent.futures.as_completed(local):
                    spec = local[future]
                    item_id = spec["id"]
                    try:
                        item = future.result()
                    except Exception as exc:
                        item = dict(self._pending_item(spec), status="error", local_error=str(exc))
                    with self._lock:
                        # An update or rollback may have published a newer result.
                        if self._items_cache.get(item_id) is previous.get(item_id):
                            self._items_cache[item_id] = item

                with self._lock:
                    if not self._check_remote:
                        self._last_checked_at = self._clock()
                        self._scan_thread = None
                        return
                    local_items = self._items_cache.copy()
                remote = {
                    pool.submit(self._with_remote, item, _SPEC_BY_ID[item_id]): item_id
                    for item_id, item in local_items.items()
                }
                for future in concurrent.futures.as_completed(remote):
                    item_id = remote[future]
                    result = future.result()
                    with self._lock:
                        if self._items_cache[item_id] is local_items[item_id]:
                            self._items_cache[item_id] = result
                with self._lock:
                    self._last_checked_at = self._clock()
        finally:
            with self._lock:
                if self._scan_thread is threading.current_thread():
                    self._scan_thread = None

    def _start_scan(self, check_remote: bool, *, only_if_cold: bool = False) -> threading.Thread | None:
        with self._lock:
            if only_if_cold and self._last_checked_at:
                return None
            if self._scan_thread is not None:
                self._check_remote |= check_remote
                return self._scan_thread
            self._check_remote = check_remote
            self._scan_thread = threading.Thread(target=self._scan_all, name="version-check", daemon=True)
            self._scan_thread.start()
            return self._scan_thread

    def refresh(self, *, check_remote: bool = True) -> dict[str, Any]:
        worker = self._start_scan(check_remote)
        if worker is not None:
            worker.join()
        return self.snapshot()

    def start_async_check(self, *, check_remote: bool = True) -> dict[str, Any]:
        self._start_scan(check_remote)
        return self.snapshot()

    def snapshot(self, *, ensure_local: bool = False) -> dict[str, Any]:
        """Read cached results; a cold GET can schedule local discovery in the background."""
        if ensure_local:
            self._start_scan(False, only_if_cold=True)
        self.cleanup_expired_backups()
        ts = self._clock()
        with self._lock:
            checking = self._scan_thread is not None
            last_checked = self._last_checked_at
            jobs_copy = {k: dict(v) for k, v in self._jobs.items()}
            last_cleanup = dict(self._last_cleanup)
            history = self._load_history()
            records = history.get("records", {})
            cleaned_log = list(history.get("cleaned_log", []))[-10:]
            cache_copy = self._items_cache.copy()

        items: list[dict[str, Any]] = []
        installed_count = 0
        outdated_count = 0
        rollback_count = 0

        for spec in ITEM_SPECS:
            item_id = spec["id"]
            item = dict(cache_copy[item_id]) if item_id in cache_copy else self._pending_item(spec)
            rec = records.get(item_id)
            rb_available = False
            rb_version = ""
            rb_expires_at = 0.0
            rb_remaining = 0.0
            rb_remaining_text = ""
            if rec:
                expires_at = float(rec.get("expires_at") or 0.0)
                if expires_at > ts and rec.get("previous_version"):
                    rb_available = True
                    rb_version = str(rec.get("previous_version") or "")
                    rb_expires_at = expires_at
                    rb_remaining = max(0.0, expires_at - ts)
                    rb_remaining_text = format_remaining(rb_remaining)
                    rollback_count += 1

            item["rollback_available"] = rb_available
            item["rollback_version"] = rb_version
            item["rollback_expires_at"] = rb_expires_at
            item["rollback_remaining_seconds"] = rb_remaining
            item["rollback_remaining_text"] = rb_remaining_text

            job = jobs_copy.get(item_id)
            item["busy"] = bool(job and job.get("status") == "running")
            item["job"] = job

            if item.get("installed"):
                installed_count += 1
            if item.get("status") == "outdated":
                outdated_count += 1
            items.append(item)

        active_jobs = [j for j in jobs_copy.values() if j.get("status") == "running"]
        recent_jobs = sorted(
            jobs_copy.values(),
            key=lambda j: float(j.get("updated_at") or 0.0),
            reverse=True,
        )[:10]

        return {
            "items": items,
            "checking": checking,
            "last_checked_at": last_checked,
            "rollback_ttl_days": round(self.rollback_ttl_seconds / 86400.0, 2),
            "summary": {
                "total": len(items),
                "installed": installed_count,
                "outdated": outdated_count,
                "rollback_available": rollback_count,
                "active_jobs": len(active_jobs),
            },
            "jobs": recent_jobs,
            "last_cleanup": last_cleanup,
            "cleaned_log": cleaned_log,
        }

    # ── Update & Rollback Execution ────────────────────────────────

    def _build_npm_install_cmd(self, pkg_spec: str, install_path: str) -> list[str]:
        npm_bin = _resolve_npm_binary()
        if not npm_bin:
            raise BridgeError("npm_not_found", "未找到 npm 命令，无法执行全局包更新/回退")
        args = ["install", "-g", pkg_spec]
        custom_prefix = _detect_npm_prefix_for_binary(install_path)
        if custom_prefix:
            args.extend(["--prefix", custom_prefix])
        return _wrap_cli_exec(npm_bin, args)

    def start_update(self, item_id: str) -> dict[str, Any]:
        item_id = (item_id or "").strip()
        spec = _SPEC_BY_ID.get(item_id)
        if not spec:
            raise BridgeError("invalid_args", f"未知的组件 ID: {item_id}")
        if spec["update_kind"] not in {"npm", "cursor_cli"}:
            raise BridgeError(
                "unsupported_update",
                f"{spec['name']} 由桌面客户端自身更新机制管理，暂不支持通过 CLI 一键更新",
            )

        with self._lock:
            existing = self._jobs.get(item_id)
            if existing and existing.get("status") == "running":
                raise BridgeError("job_running", f"{spec['name']} 正在执行操作，请稍候")
            now = self._clock()
            job = {
                "id": item_id,
                "name": spec["name"],
                "action": "update",
                "status": "running",
                "message": f"正在更新 {spec['name']}…",
                "log": "",
                "started_at": now,
                "updated_at": now,
                "finished_at": 0.0,
            }
            self._jobs[item_id] = job

        def _worker() -> None:
            try:
                installed, prev_ver, install_path = self._detect_local(spec)
                if spec["update_kind"] == "npm":
                    cmd = self._build_npm_install_cmd(f"{spec['npm_package']}@latest", install_path)
                    code, out, err = self._cmd_runner(cmd, 180.0)
                elif spec["update_kind"] == "cursor_cli":
                    binary = resolve_cli_binary("cursor")
                    if not binary:
                        raise BridgeError("cli_not_found", "未找到 cursor-agent 可执行文件")
                    cmd = _wrap_cli_exec(binary, ["update"])
                    code, out, err = self._cmd_runner(cmd, 180.0)
                else:
                    raise BridgeError("unsupported_update", "不支持的更新方式")

                combined_log = "\n".join(part for part in (out.strip(), err.strip()) if part).strip()
                if code != 0:
                    raise BridgeError(
                        "update_failed",
                        f"更新失败 (exit={code}): {combined_log[-500:] or '未知错误'}",
                    )

                refreshed = self._inspect_one(spec, fetch_remote=True)
                new_ver = refreshed.get("local_version") or ""
                if installed and prev_ver and (not new_ver or new_ver != prev_ver):
                    self._record_update_backup(
                        item_id,
                        prev_ver,
                        new_ver,
                        install_path=install_path or refreshed.get("install_path", ""),
                        extra={"npm_package": spec.get("npm_package", "")},
                    )
                elif installed and prev_ver and new_ver == prev_ver:
                    # Version unchanged; no rollback needed
                    pass

                with self._lock:
                    self._items_cache[item_id] = refreshed
                    self._jobs[item_id].update({
                        "status": "completed",
                        "message": (
                            f"更新完成：{prev_ver or '未安装'} → {new_ver or '最新'}"
                            + ("（3天内支持回退）" if installed and prev_ver and new_ver != prev_ver else "")
                        ),
                        "log": combined_log[-4000:],
                        "updated_at": self._clock(),
                        "finished_at": self._clock(),
                    })
            except Exception as exc:
                msg = exc.message if isinstance(exc, BridgeError) else str(exc)
                with self._lock:
                    self._jobs[item_id].update({
                        "status": "failed",
                        "message": msg,
                        "log": msg,
                        "updated_at": self._clock(),
                        "finished_at": self._clock(),
                    })

        threading.Thread(target=_worker, name=f"version-update-{item_id}", daemon=True).start()
        return dict(job)

    def start_rollback(self, item_id: str) -> dict[str, Any]:
        item_id = (item_id or "").strip()
        spec = _SPEC_BY_ID.get(item_id)
        if not spec:
            raise BridgeError("invalid_args", f"未知的组件 ID: {item_id}")

        self.cleanup_expired_backups()
        ts = self._clock()
        with self._lock:
            history = self._load_history()
            rec = history.get("records", {}).get(item_id)
            if not rec or float(rec.get("expires_at") or 0.0) <= ts:
                raise BridgeError("rollback_expired", f"{spec['name']} 没有可用的回退记录（或已超过 3 天自动清理）")
            prev_ver = str(rec.get("previous_version") or "").strip()
            if not prev_ver:
                raise BridgeError("rollback_unavailable", f"{spec['name']} 缺少旧版本号，无法回退")

            existing = self._jobs.get(item_id)
            if existing and existing.get("status") == "running":
                raise BridgeError("job_running", f"{spec['name']} 正在执行操作，请稍候")

            job = {
                "id": item_id,
                "name": spec["name"],
                "action": "rollback",
                "status": "running",
                "message": f"正在回退 {spec['name']} 至 v{prev_ver}…",
                "log": "",
                "started_at": ts,
                "updated_at": ts,
                "finished_at": 0.0,
            }
            self._jobs[item_id] = job
            rec_copy = dict(rec)

        def _worker() -> None:
            try:
                prev_ver = str(rec_copy["previous_version"])
                install_path = str(rec_copy.get("install_path") or "")
                backup_path = str(rec_copy.get("backup_path") or "")

                if spec["update_kind"] == "npm":
                    cmd = self._build_npm_install_cmd(f"{spec['npm_package']}@{prev_ver}", install_path)
                    code, out, err = self._cmd_runner(cmd, 180.0)
                    combined_log = "\n".join(part for part in (out.strip(), err.strip()) if part).strip()
                    if code != 0:
                        raise BridgeError(
                            "rollback_failed",
                            f"回退失败 (exit={code}): {combined_log[-500:] or '未知错误'}",
                        )
                elif backup_path and install_path:
                    src_file = Path(backup_path) / Path(install_path).name
                    if not src_file.is_file():
                        raise BridgeError("rollback_failed", "备份文件不存在，无法恢复旧版本")
                    shutil.copy2(src_file, Path(install_path))
                    combined_log = f"已从备份还原 {src_file} -> {install_path}"
                else:
                    raise BridgeError("rollback_unsupported", f"{spec['name']} 暂不支持自动回退")

                self._clear_rollback_record(item_id)
                refreshed = self._inspect_one(spec, fetch_remote=True)
                with self._lock:
                    self._items_cache[item_id] = refreshed
                    self._jobs[item_id].update({
                        "status": "completed",
                        "message": f"已回退至 v{refreshed.get('local_version') or prev_ver}",
                        "log": combined_log[-4000:],
                        "updated_at": self._clock(),
                        "finished_at": self._clock(),
                    })
            except Exception as exc:
                msg = exc.message if isinstance(exc, BridgeError) else str(exc)
                with self._lock:
                    self._jobs[item_id].update({
                        "status": "failed",
                        "message": msg,
                        "log": msg,
                        "updated_at": self._clock(),
                        "finished_at": self._clock(),
                    })

        threading.Thread(target=_worker, name=f"version-rollback-{item_id}", daemon=True).start()
        return dict(job)
