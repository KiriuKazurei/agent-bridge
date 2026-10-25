"""Harness adapter registry. Executors are selected by the ref prefix."""

from __future__ import annotations

from conductor.adapters.acp_validator import AcpValidator
from conductor.adapters.dsh_executor import DshExecutorAdapter
from conductor.adapters.intercom import IntercomAdapter
from conductor.adapters.pi_executor import PiExecutorAdapter
from conductor.adapters.workbuddy import WorkBuddyExecutorAdapter
from conductor.errors import ConductorError
from conductor.adapters.dsh_desktop import DshDesktopAdapter
from pathlib import Path
import shutil

EXECUTORS = ("dsh", "pi", "workbuddy", "intercom")
REVIEWERS = ("codex", "cursor", "dsh", "pi", "workbuddy", "acp")


def ref_prefix(ref: str) -> str:
    if not isinstance(ref, str) or ":" not in ref or not ref.split(":", 1)[0] or not ref.split(":", 1)[1]:
        raise ConductorError("invalid_args", "引用必须是 harness:target")
    return ref.split(":", 1)[0]


def ref_target(ref: str) -> str:
    ref_prefix(ref)
    return ref.split(":", 1)[1]


class AdapterRegistry:
    def __init__(self, herdr, config, intercom=None, acp_runner=None, project=None):
        self.herdr = herdr
        self.config = config
        self.executors = {
            "dsh": DshExecutorAdapter(herdr, config),
            "pi": PiExecutorAdapter(herdr, config),
            "workbuddy": WorkBuddyExecutorAdapter(herdr, config),
            "intercom": IntercomAdapter(intercom),
        }
        self.acp = AcpValidator(acp_runner)
        self.desktop = DshDesktopAdapter(Path(project or "."), config)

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

    def availability(self) -> dict:
        return {"dsh:desktop": self.desktop.availability(),
                "pi": {"available": bool(shutil.which(self.config.pi_launch.split()[0])), "verified": False},
                "workbuddy": {"available": False, "reason": "未验证实际运行契约"},
                "intercom": {"available": False, "reason": "未实现可恢复执行契约"},
                "acp": {"available": self.acp.runner is not None, "verified": False}}

    def ensure_reviewer(self, ref: str) -> str:
        prefix = ref_prefix(ref)
        if prefix not in REVIEWERS:
            raise ConductorError("invalid_args", f"没有验收适配器: {prefix}")
        return prefix
