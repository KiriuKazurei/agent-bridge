"""Optional Agent Intercom transport. Unconfigured peers fail closed."""

from __future__ import annotations

from conductor.errors import ConductorError


class IntercomAdapter:
    harness = "intercom"

    def __init__(self, transport=None):
        self.transport = transport
        self._output: dict[str, str] = {}
        self._status: dict[str, str] = {}

    def send(self, peer: str, message: str) -> str:
        if self.transport is None:
            raise ConductorError("intercom_unconfigured", "未配置 Agent Intercom transport")
        response = self.transport.send(peer, message)
        self._output[peer] = response or ""
        self._status[peer] = "idle" if response else "working"
        return peer

    def collect_text(self, peer: str) -> str:
        return self._output.get(peer, "")

    def poll(self, peer: str) -> str:
        return self._status.get(peer, "unknown")


class MemoryIntercom:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.responses: dict[str, str] = {}

    def send(self, peer: str, message: str) -> str:
        self.sent.append((peer, message))
        return self.responses.get(peer, "")
