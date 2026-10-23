"""ACP validator reviewer. It drafts a review; the brain still submits the verdict."""

from __future__ import annotations
from conductor.errors import ConductorError


class AcpValidator:
    harness = "acp"

    def __init__(self, runner=None):
        self.runner = runner

    def run(self, brief: str) -> dict:
        if self.runner is None:
            raise ConductorError("reviewer_unavailable", "ACP runner 未配置")
        return {"draft": self.runner(brief), "spawned": True}
