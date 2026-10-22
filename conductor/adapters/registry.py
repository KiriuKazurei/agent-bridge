"""Harness adapter registry. Executors are selected by the ref prefix."""

from __future__ import annotations

from conductor.adapters.acp_validator import AcpValidator
from conductor.adapters.dsh_executor import DshExecutorAdapter
from conductor.adapters.intercom import IntercomAdapter
from conductor.adapters.pi_executor import PiExecutorAdapter
from conductor.adapters.workbuddy import WorkBuddyExecutorAdapter
from conductor.errors import ConductorError

EXECUTORS = ("dsh", "pi", "workbuddy", "intercom")
REVIEWERS = ("codex", "dsh", "pi", "workbuddy", "acp")


def ref_prefix(ref: str) -> str:
    if not isinstance(ref, str) or ":" not in ref or not ref.split(":", 1)[0] or not ref.split(":", 1)[1]:
        raise ConductorError("invalid_args", "引用必须是 harness:target")
    return ref.split(":", 1)[0]


def ref_target(ref: str) -> str:
    ref_prefix(ref)
    return ref.split(":", 1)[1]


class AdapterRegistry:
    def __init__(self, herdr, config, intercom=None, acp_runner=None):
        self.herdr = herdr
        self.config = config
        self.executors = {
            "dsh": DshExecutorAdapter(herdr, config),
            "pi": PiExecutorAdapter(herdr, config),
            "workbuddy": WorkBuddyExecutorAdapter(herdr, config),
            "intercom": IntercomAdapter(intercom),
        }
        self.acp = AcpValidator(acp_runner)

    def executor_names(self) -> list[str]:
        return list(EXECUTORS)

    def reviewer_names(self) -> list[str]:
        return list(REVIEWERS)

    def executor_for(self, ref: str):
        prefix = ref_prefix(ref)
        adapter = self.executors.get(prefix)
        if adapter is None:
            raise ConductorError("unknown_executor", f"没有执行器适配器: {prefix}")
        return adapter

    def ensure_reviewer(self, ref: str) -> str:
        prefix = ref_prefix(ref)
        if prefix not in REVIEWERS:
            raise ConductorError("invalid_args", f"没有验收适配器: {prefix}")
        return prefix
