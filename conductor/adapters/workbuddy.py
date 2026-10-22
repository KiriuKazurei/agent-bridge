"""WorkBuddy executor. Registered for later harnesses; MVP tests drive it with a fake Herdr."""

from __future__ import annotations

from conductor.adapters.base import HerdrPromptExecutor


class WorkBuddyExecutorAdapter(HerdrPromptExecutor):
    def __init__(self, herdr, config):
        super().__init__(
            herdr,
            harness="workbuddy",
            kind=config.workbuddy_agent_kind,
            launch_cmd=config.workbuddy_launch,
            use_shell_launch=config.workbuddy_use_shell_launch,
        )
