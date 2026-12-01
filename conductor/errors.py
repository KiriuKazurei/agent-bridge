"""Minimal structured error type for Agent Bridge."""

from __future__ import annotations


class BridgeError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# Backwards-compatible alias
ConductorError = BridgeError
