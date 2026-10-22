"""Project .conductor/config.toml loader. Missing file gets the MVP defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from conductor.models import ROOT

DEFAULT_CONFIG = """\
default_executor = "dsh:profile=headless"
default_reviewer = "codex:default"
rework_limit = 1
single_active_worker = true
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
    default_executor: str = "dsh:profile=headless"
    default_reviewer: str = "codex:default"
    rework_limit: int = 1
    single_active_worker: bool = True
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
    pane = data.get("herdr_pane") or ""
    commands = data.get("review_commands") or []
    return ConductorConfig(
        default_executor=data.get("default_executor", "dsh:profile=headless"),
        default_reviewer=data.get("default_reviewer", "codex:default"),
        rework_limit=int(data.get("rework_limit", 1)),
        single_active_worker=bool(data.get("single_active_worker", True)),
        herdr_bin=data.get("herdr_bin", "herdr"),
        herdr_pane=pane or None,
        dsh_agent_kind=data.get("dsh_agent_kind", "dsh"),
        dsh_launch=data.get("dsh_launch", "dsh headless"),
        dsh_use_shell_launch=bool(data.get("dsh_use_shell_launch", False)),
        pi_agent_kind=data.get("pi_agent_kind", "pi"),
        pi_launch=data.get("pi_launch", "pi"),
        pi_use_shell_launch=bool(data.get("pi_use_shell_launch", False)),
        workbuddy_agent_kind=data.get("workbuddy_agent_kind", "workbuddy"),
        workbuddy_launch=data.get("workbuddy_launch", "workbuddy"),
        workbuddy_use_shell_launch=bool(data.get("workbuddy_use_shell_launch", False)),
        review_commands=[str(item) for item in commands],
    )
