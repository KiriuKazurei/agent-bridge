"""Pi executor. Same Herdr prompt path as DSH, different kind and launch command."""

from __future__ import annotations

from conductor.adapters.base import HerdrPromptExecutor


class PiExecutorAdapter(HerdrPromptExecutor):
    def __init__(self, herdr, config):
        super().__init__(
            herdr,
            harness="pi",
            kind=config.pi_agent_kind,
            launch_cmd=config.pi_launch,
            use_shell_launch=config.pi_use_shell_launch,
        )
