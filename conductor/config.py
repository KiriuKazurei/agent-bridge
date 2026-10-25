"""Project .conductor/config.toml loader. Missing file gets the MVP defaults."""

from __future__ import annotations

import tomllib
import json
import re
import uuid
import hashlib
from dataclasses import dataclass, field, fields
from pathlib import Path

from conductor.models import ROOT

DEFAULT_CONFIG = """\
default_executor = "dsh:desktop"
default_reviewer = "codex:default"
rework_limit = 1
infra_retry_limit = 2
single_active_worker = false
max_active_workers = 4
workspace_mode = "worktree"
herdr_bin = "herdr"
herdr_pane = ""
dsh_agent_kind = "dsh"
dsh_launch = "dsh headless"
dsh_use_shell_launch = false
pi_agent_kind = "pi"
pi_launch = "pi"
pi_use_shell_launch = false
workbuddy_agent_kind = "workbuddy"
workbuddy_launch = "workbuddy"
workbuddy_use_shell_launch = false
review_commands = []
"""


@dataclass
class ConductorConfig:
    default_executor: str = "dsh:desktop"
    default_reviewer: str = "codex:default"
    rework_limit: int = 1
    infra_retry_limit: int = 2
    dsh_reasoning_effort: str | None = None
    revision: str = field(default="", init=False)
    single_active_worker: bool = False
    max_active_workers: int = 4
    workspace_mode: str = "worktree"
    dsh_exchange_dir: str = ""
    dsh_session_id: str = ""
    dsh_provider: str = ""
    dsh_model: str = ""
    herdr_bin: str = "herdr"
    herdr_pane: str | None = None
    dsh_agent_kind: str = "dsh"
    dsh_launch: str = "dsh headless"
    dsh_use_shell_launch: bool = False
    pi_agent_kind: str = "pi"
    pi_launch: str = "pi"
    pi_use_shell_launch: bool = False
    workbuddy_agent_kind: str = "workbuddy"
    workbuddy_launch: str = "workbuddy"
    workbuddy_use_shell_launch: bool = False
    review_commands: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "default_executor": self.default_executor,
            "default_reviewer": self.default_reviewer,
            "rework_limit": self.rework_limit,
            "infra_retry_limit": self.infra_retry_limit,
            "dsh_reasoning_effort": self.dsh_reasoning_effort,
            "revision": self.revision,
            "single_active_worker": self.single_active_worker,
            "max_active_workers": self.max_active_workers,
            "workspace_mode": self.workspace_mode,
            "herdr_pane_configured": bool(self.herdr_pane),
            "review_commands": list(self.review_commands),
        }


def resolve_herdr_bin(configured: str) -> str:
    """Prefer the project-local Herdr package when config still says `herdr`."""
    if configured and configured not in {"herdr", "herdr.exe"}:
        return configured
    bundled = ROOT / "third_party" / "herdr" / "current" / "herdr.exe"
    if bundled.is_file():
        return str(bundled)
    return configured or "herdr"


def patch_config(path: Path, values: dict) -> None:
    """Patch only top-level route keys; retain comments and unrelated settings."""
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    # Top-level scalars only; reject ambiguous/multiline route declarations.
    first_table = re.search(r"(?m)^\s*\[", text)
    split = first_table.start() if first_table else len(text)
    top, tables = text[:split], text[split:]
    for key, value in values.items():
        # TOML has no null; empty effort is the persisted 'do not declare' value.
        declaration = f"{key} = {json.dumps('' if value is None else value, ensure_ascii=False)}"
        pattern = rf"(?m)^{key}\s*=.*$"
        if key in data:
            if not re.search(pattern, top):
                raise ValueError(f"Unsupported existing route declaration: {key}")
            top = re.sub(pattern, lambda _match: declaration, top)
        else:
            top = top.rstrip() + "\n" + declaration + "\n"
    updated = top + tables
    parsed = tomllib.loads(updated)
    assert all(parsed[key] == ('' if value is None else value) for key, value in values.items())
    config_from_data(parsed)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".new")
    temporary.write_text(updated, encoding="utf-8")
    temporary.replace(path)


def configure_dsh(path: Path, session_id: str, provider: str, model: str) -> None:
    patch_config(path, {"dsh_session_id": session_id, "dsh_provider": provider, "dsh_model": model})


def config_revision(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes())
    legacy = path.with_name("dsh-options.json")
    if legacy.exists():
        digest.update(legacy.read_bytes())
    return digest.hexdigest()


def load_or_create_config(path: Path) -> ConductorConfig:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_CONFIG, encoding="utf-8")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    legacy = path.with_name("dsh-options.json")
    if "dsh_reasoning_effort" not in data and legacy.exists():
        data["dsh_reasoning_effort"] = json.loads(legacy.read_text(encoding="utf-8")).get("reasoningEffort")
    config = config_from_data(data)
    config.revision = config_revision(path)
    return config


def config_from_data(data: dict) -> ConductorConfig:
    known = {item.name for item in fields(ConductorConfig) if item.init}
    config = ConductorConfig(**{key: value for key, value in data.items() if key in known})
    if config.workspace_mode not in {"worktree", "shared"}:
        raise ValueError("workspace_mode must be worktree or shared")
    if isinstance(config.max_active_workers, bool) or not isinstance(config.max_active_workers, int) or not 1 <= config.max_active_workers <= 32:
        raise ValueError("max_active_workers must be 1-32")
    if not isinstance(config.single_active_worker, bool) or not isinstance(config.review_commands, list):
        raise ValueError("invalid single_active_worker or review_commands")
    config.herdr_pane = config.herdr_pane or None
    for key in ("rework_limit", "infra_retry_limit"):
        value = getattr(config, key)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 20:
            raise ValueError(key + " must be 0-20")
    if config.dsh_reasoning_effort is not None:
        if not isinstance(config.dsh_reasoning_effort, str):
            raise ValueError("dsh_reasoning_effort must be a string or omitted")
        config.dsh_reasoning_effort = config.dsh_reasoning_effort.strip() or None
    return config
