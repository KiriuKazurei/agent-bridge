"""DSH executor. The worker sees the task envelope only, never the brain MCP."""

from __future__ import annotations

from conductor.adapters.base import HerdrPromptExecutor


class DshExecutorAdapter(HerdrPromptExecutor):
    def __init__(self, herdr, config):
        super().__init__(
            herdr,
            harness="dsh",
            kind=config.dsh_agent_kind,
            launch_cmd=config.dsh_launch,
            use_shell_launch=config.dsh_use_shell_launch,
        )
