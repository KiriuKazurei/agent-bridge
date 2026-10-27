"""Per-connection MCP telemetry. Only identity and operation names, never arguments."""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid


class ControllerPresence:
    def __init__(self):
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.identity = None
        self.path = None
        self.instance = uuid.uuid4().hex
        self.activity = "idle"
        self.tool = None
        self.last_activity = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def bind(self, identity):
        with self.lock:
            if self.identity is not None:
                return
            self.identity = {key: identity[key] for key in ("project_id", "brain_id", "host", "owner", "session_id")}
            root = Path(identity["project_path"]) / ".conductor/connections/controllers"
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError:
                return
            self.path = root / (self.identity["brain_id"] + "-" + self.instance + ".json")
            self.last_activity = time.time()
            self._publish()

    def begin(self, tool):
        with self.lock:
            self.activity = "calling"; self.tool = str(tool)[:128]; self.last_activity = time.time()
            self._publish()

    def end(self):
        with self.lock:
            self.activity = "idle"; self.tool = None; self.last_activity = time.time(); self._publish()

    def _publish(self):
        if self.path is None:
            return
        value = {"version": 1, **self.identity, "instance_id": self.instance, "pid": os.getpid(),
                 "updated_at": time.time(), "connected": not self.stop.is_set(),
                 "bridge_activity": self.activity, "active_tool": self.tool, "last_activity_at": self.last_activity}
        temporary = self.path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            # Diagnostic telemetry must never alter the result of a business tool.
            pass

    def _run(self):
        while not self.stop.wait(0.5):
            with self.lock:
                self._publish()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=1)
        with self.lock:
            self.activity = "idle"; self.tool = None; self._publish()


def read_controller_presence(gateway, now):
    result = {}
    root = gateway.ledger.root / "connections/controllers"
    paths = []
    for path in root.glob("*.json"):
        try:
            paths.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, path in sorted(paths, reverse=True)[:500]:
        try:
            with path.open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                continue
            value = json.loads(raw)
            if not isinstance(value, dict):
                continue
            stamp = value["updated_at"]
            if (value.get("version") != 1 or value.get("project_id") != gateway.context.project_id
                    or not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not math.isfinite(stamp)):
                continue
            from conductor.context import brain_id_for
            key = brain_id_for(gateway.context.project_id, value["host"], value["owner"], value["session_id"])
            if value.get("brain_id") != key or path.stem != key + "-" + value.get("instance_id", ""):
                continue
            age = now - stamp
            state = "connected" if value.get("connected") is True and -1 <= age < 10 else "offline" if value.get("connected") is False else "stale"
            current = {"status": state, "last_seen": stamp, "bridge_activity": value.get("bridge_activity", "idle"),
                       "active_tool": value.get("active_tool"), "last_activity_at": value.get("last_activity_at"),
                       "instance_id": value["instance_id"], "pid": value.get("pid")}
            previous = result.get(key)
            if previous is None or (state == "connected", stamp) > (previous["status"] == "connected", previous["last_seen"]):
                result[key] = current
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return result
