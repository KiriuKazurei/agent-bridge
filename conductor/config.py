"""Project .conductor/config.toml loader. Missing file gets the MVP defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from conductor.models import ROOT

DEFAULT_CONFIG = """\
default_executor = "dsh:desktop"
default_reviewer = "codex:default"
rework_limit = 1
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


def load_or_create_config(path: Path) -> ConductorConfig:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_CONFIG, encoding="utf-8")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    known = {item.name for item in fields(ConductorConfig)}
    config = ConductorConfig(**{key: value for key, value in data.items() if key in known})
    if config.workspace_mode not in {"worktree", "shared"}:
        raise ValueError("workspace_mode must be worktree or shared")
    if isinstance(config.max_active_workers, bool) or not isinstance(config.max_active_workers, int) or not 1 <= config.max_active_workers <= 32:
        raise ValueError("max_active_workers must be 1-32")
    if not isinstance(config.single_active_worker, bool) or not isinstance(config.review_commands, list):
        raise ValueError("invalid single_active_worker or review_commands")
    config.herdr_pane = config.herdr_pane or None
    return config
