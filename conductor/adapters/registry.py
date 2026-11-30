"""Harness adapter registry. Executors are selected by the ref prefix."""

from __future__ import annotations

from conductor.adapters.acp_validator import AcpValidator
from conductor.adapters.antigravity_executor import AntigravityExecutorAdapter
from conductor.adapters.codex_executor import CodexExecutorAdapter
from conductor.adapters.cursor_executor import CursorExecutorAdapter
from conductor.adapters.dsh_executor import DshExecutorAdapter
from conductor.adapters.intercom import IntercomAdapter
from conductor.adapters.pi_executor import PiExecutorAdapter
from conductor.adapters.workbuddy import WorkBuddyExecutorAdapter
from conductor.errors import ConductorError
from conductor.adapters.dsh_desktop import DshDesktopAdapter
from pathlib import Path
import shutil

EXECUTORS = ("dsh", "pi", "workbuddy", "intercom", "cursor", "antigravity", "codex")
REVIEWERS = ("codex", "cursor", "antigravity", "dsh", "pi", "workbuddy", "acp")


def ref_prefix(ref: str) -> str:
    if not isinstance(ref, str) or ":" not in ref or not ref.split(":", 1)[0] or not ref.split(":", 1)[1]:
        raise ConductorError("invalid_args", "引用必须是 harness:target")
    return ref.split(":", 1)[0]


def ref_target(ref: str) -> str:
    ref_prefix(ref)
    return ref.split(":", 1)[1]


class AdapterRegistry:
    def __init__(self, herdr, config, intercom=None, acp_runner=None, project=None, cursor_runner=None, antigravity_runner=None, codex_runner=None):
        self.herdr = herdr
        self.config = config
        project_path = Path(project or ".")
        self.cursor = CursorExecutorAdapter(project_path, config, runner=cursor_runner)
        self.antigravity = AntigravityExecutorAdapter(project_path, config, runner=antigravity_runner)
        self.codex = CodexExecutorAdapter(project_path, config, runner=codex_runner)
        self.executors = {
            "dsh": DshExecutorAdapter(herdr, config),
            "pi": PiExecutorAdapter(herdr, config),
            "workbuddy": WorkBuddyExecutorAdapter(herdr, config),
            "intercom": IntercomAdapter(intercom),
            "cursor": self.cursor,
            "antigravity": self.antigravity,
            "codex": self.codex,
        }
        self.acp = AcpValidator(acp_runner)
        self.desktop = DshDesktopAdapter(project_path, config)

    def executor_names(self) -> list[str]:
        return list(EXECUTORS)

    def reviewer_names(self) -> list[str]:
        return list(REVIEWERS)

    def executor_for(self, ref: str):
        prefix = ref_prefix(ref)
        if ref == "dsh:desktop":
            return self.desktop
        adapter = self.executors.get(prefix)
        if adapter is None:
            raise ConductorError("unknown_executor", f"没有执行器适配器: {prefix}")
        return adapter

    def capabilities_for(self, ref: str) -> dict:
        adapter = self.executor_for(ref)
        if hasattr(adapter, "capabilities"):
            return adapter.capabilities()
        return {
            "supports_code": True,
            "supports_image_in": False,
            "supports_image_out": False,
            "supports_video_in": False,
            "supports_video_out": False,
            "supports_cancel": True,
            "supports_resume": False,
        }

    def availability(self) -> dict:
        return {"dsh:desktop": self.desktop.availability(),
                "cursor": self.cursor.availability(),
                "antigravity": self.antigravity.availability(),
                "codex": self.codex.availability(),
                "pi": {"available": bool(shutil.which(self.config.pi_launch.split()[0])), "verified": False},
                "workbuddy": {"available": False, "reason": "未验证实际运行契约"},
                "intercom": {"available": False, "reason": "未实现可恢复执行契约"},
                "acp": {"available": self.acp.runner is not None, "verified": False}}

    def ensure_reviewer(self, ref: str) -> str:
        prefix = ref_prefix(ref)
        if prefix not in REVIEWERS:
            raise ConductorError("invalid_args", f"没有验收适配器: {prefix}")
        return prefix
