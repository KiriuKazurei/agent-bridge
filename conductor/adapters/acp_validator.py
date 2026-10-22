"""ACP validator reviewer. It drafts a review; the brain still submits the verdict."""

from __future__ import annotations


class AcpValidator:
    harness = "acp"

    def __init__(self, runner=None):
        self.runner = runner

    def run(self, brief: str) -> dict:
        if self.runner is None:
            return {"draft": brief, "spawned": False}
        return {"draft": self.runner(brief), "spawned": True}
