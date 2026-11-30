"""Thread-safe state version tracker and SSE notification hub."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any


def state_fingerprint(payload: dict[str, Any]) -> str:
    """Compute a deterministic fingerprint ignoring volatile timestamps."""
    graph = payload.get("graph") or {}
    approvals = payload.get("approvals") or []
    connections = payload.get("connections") or {}
    workbench = payload.get("workbench") or {}
    slim_agents = [
        {
            "id": a.get("id"),
            "status": a.get("status"),
            "route": (a.get("route") or {}).get("status"),
            "sessions": [
                (s.get("session_id"), s.get("connection_status"), s.get("state"), len(s.get("tasks") or []))
                for s in (a.get("sessions") or [])
            ],
        }
        for a in (connections.get("agents") or [])
    ]
    basis = {
        "tasks": [
            (
                t.get("task_id"),
                t.get("status"),
                t.get("blocked_reason"),
                t.get("rework_count"),
                t.get("infra_retry_count"),
                (t.get("attempt") or {}).get("attempt_id"),
                (t.get("attempt") or {}).get("status"),
                t.get("herdr_status"),
            )
            for t in (graph.get("tasks") or [])
        ],
        "edges": graph.get("edges") or [],
        "requirements": [
            (r.get("requirement_id"), r.get("status"), r.get("title"), r.get("closable"))
            for r in (graph.get("requirements") or [])
        ],
        "approvals": [
            (a.get("approval_id"), a.get("status"))
            for a in approvals
        ],
        "dsh": payload.get("dsh") or {},
        "codex": payload.get("codex") or {},
        "bridge": payload.get("bridge") or {},
        "latest_dispatch": workbench.get("latest_dispatch"),
        "latest_delivery": workbench.get("latest_delivery"),
        "task_progress": [(task.get("task_id"), task.get("title"), task.get("live_progress"))
                          for task in workbench.get("tasks", [])],
        "routing": workbench.get("routing") or {},
        "agents": slim_agents,
    }
    raw = json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


class StateHub:
    """Tracks monotonic state versions and wakes SSE listeners on change."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._version = 1
        self._fingerprint = ""
        self._last_event: dict[str, Any] = {"type": "init", "state_version": 1, "at": time.time()}
        self._closed = False

    @property
    def version(self) -> int:
        with self._cond:
            return self._version

    def bump(self, event_type: str = "state_changed", detail: dict[str, Any] | None = None) -> int:
        with self._cond:
            self._version += 1
            self._last_event = {
                "type": event_type,
                "state_version": self._version,
                "at": time.time(),
                **({"detail": detail} if detail else {}),
            }
            self._cond.notify_all()
            return self._version

    def observe_payload(self, payload: dict[str, Any]) -> tuple[int, bool]:
        fp = state_fingerprint(payload)
        with self._cond:
            if fp != self._fingerprint:
                self._fingerprint = fp
                self._version += 1
                self._last_event = {
                    "type": "state_changed",
                    "state_version": self._version,
                    "at": time.time(),
                }
                self._cond.notify_all()
                return self._version, True
            return self._version, False

    def wait_for_change(self, since_version: int, timeout: float = 15.0) -> tuple[int, dict[str, Any] | None]:
        with self._cond:
            if self._closed:
                return self._version, None
            if self._version > since_version:
                return self._version, dict(self._last_event)
            self._cond.wait(timeout=timeout)
            if self._closed or self._version <= since_version:
                return self._version, None
            return self._version, dict(self._last_event)

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
