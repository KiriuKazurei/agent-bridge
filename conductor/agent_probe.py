"""Project-scoped observations collected even while both agents are silent."""
from __future__ import annotations

import ctypes
from contextlib import closing
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time
import uuid
from urllib.parse import unquote

from conductor.codex_status import native_codex_status
from conductor.controller_presence import read_controller_presence
from conductor.native_sessions import discover_sessions


INTERVAL = 10
QUIET_SECONDS = 120


def antigravity_session(database, project, session):
    unknown = {"state": "unknown"}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute("SELECT workspace_uris,status,killed,last_modified_time FROM conversation_summaries "
                             "WHERE conversation_id=?", (session,)).fetchone()
        if not row:
            return unknown
        target = unquote(project.resolve().as_uri()).rstrip("/")
        uris = [unquote(uri).rstrip("/") for uri in json.loads(row[0])]
        if os.path.normcase(target) not in {os.path.normcase(uri) for uri in uris}:
            return unknown
        state = {"CASCADE_RUN_STATUS_RUNNING": "working", "CASCADE_RUN_STATUS_IDLE": "idle"}.get(row[1], "unknown")
        return {"state": "aborted" if row[2] == 1 else state, "runtime_source": "antigravity_native_store",
                "last_native_event_at": datetime.fromisoformat(row[3]).timestamp(), "runtime_detail": "Antigravity 原生会话状态"}
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return unknown


def _native_session(host, project, session, now):
    if host == "codex":
        return native_codex_status(project, session, now=now)
    if host == "antigravity":
        database = Path.home() / ".gemini/antigravity/conversation_summaries.db"
        return antigravity_session(database, project, session)
    if host == "cursor" and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session or ""):
        # Cursor mirrors the workspace path in its projects directory.
        slug = re.sub(r"[^\w-]+", "-", str(project.resolve())).strip("-")
        root = Path.home() / ".cursor/projects" / slug / "agent-transcripts"
        for path in (root / session / (session + ".jsonl"), root / (session + ".jsonl")):
            try:
                stamp = path.stat().st_mtime
                return {"state": "unknown", "runtime_source": "cursor_native_transcript",
                        "progress": "recent_output" if 0 <= now - stamp < QUIET_SECONDS else "no_recent_output",
                        "last_native_event_at": stamp, "runtime_detail": "Cursor 会话记录最近写入时间"}
            except OSError:
                continue
    return {"state": "unknown"}


def process_state(pid, recorded_at=0):
    if type(pid) is not int or not 0 < pid < 2**31:
        return "unknown"
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x101000, False, pid)
        if not handle:
            return "exited" if ctypes.get_last_error() == 87 else "unknown"
        handle = ctypes.c_void_p(handle)
        try:
            wait = kernel.WaitForSingleObject(handle, 0)
            if wait == 0:
                return "exited"
            if wait != 258:
                return "unknown"
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if recorded_at and kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                created = times[0].value / 10_000_000 - 11644473600
                if created > recorded_at + 1:
                    return "exited"  # Windows reused the PID after the native receipt.
            return "present"
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return "present"
    except ProcessLookupError:
        return "exited"
    except OSError:
        return "unknown"


def _log_activity(directory, harness):
    last_output, repeating = 0, False
    for channel in ("stdout", "stderr"):
        path = directory / f"{harness}.{channel}.log"
        try:
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                if not stat.st_size:
                    continue
                last_output = max(last_output, stat.st_mtime)
                stream.seek(max(0, stat.st_size - 8192))
                lines = stream.read(8192).strip().splitlines()[-16:]
                repeating |= len(lines) == 16 and any(
                    lines[period:] == lines[:-period] for period in (1, 2, 3, 4)
                )
        except OSError:
            continue
    return last_output, repeating


class ProjectProbe:
    def __init__(self, gateway, interval=INTERVAL, *, desktop=False):
        self.gateway = gateway
        self.interval = interval
        self.desktop = desktop
        self.path = gateway.ledger.root / "connections" / "agent-probe.json"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="agent-probe", daemon=True)
        self.missing = {}

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3)

    def latest(self):
        try:
            result = json.loads(self.path.read_bytes())
            if result["project_id"] == self.gateway.context.project_id:
                age = time.time() - result["checked_at"]
                result["stale"] = not 0 <= age < 3 * result["interval_seconds"]
                return result
        except (ValueError, KeyError, TypeError, OSError):
            pass
        return {}

    def _executor(self, attempt, now):
        gateway = self.gateway
        aid = attempt["attempt_id"]
        runtime = json.loads(attempt["runtime_json"] or "{}")
        harness = attempt["executor_ref"].partition(":")[0]
        item = {"task_id": attempt["task_id"], "harness": harness, "state": "unknown"}
        handle = gateway._handle(attempt, runtime)
        if not handle.name or runtime.get("dispatch_state") in {"sending", "unknown"}:
            return item
        adapter = gateway.registry.executor_for(attempt["executor_ref"])
        if harness not in {"codex", "cursor", "antigravity"}:
            item.update(state=adapter.poll(handle), source="adapter_poll")
            return item
        state = adapter._read_state(handle.name)
        if state.get("attempt_id") != aid:
            return item
        item.update(state=adapter.poll(handle), source="native_receipt")
        if state.get("mode") == "mailbox" and state.get("status") in {"working", "running", "prepared"}:
            host, _, session = (state.get("claimed_by") or "").partition(":")
            item["state"] = "claimed" if session else "awaiting_claim"
            if session:
                item["worker_session"] = _native_session(host, gateway.context.project_path, session, now)
            return item
        if state.get("mode") != "cli" or state.get("status") not in {"working", "running"}:
            return item
        host = state.get("process_host")
        # Legacy Windows receipts have no host ID. A network share cannot
        # establish that its PID belongs to this machine.
        local = host == socket.gethostname()
        if not host and os.name == "nt":
            drive = Path(handle.cwd).resolve().anchor
            local = bool(drive and ctypes.windll.kernel32.GetDriveTypeW(drive) == 3)
        if not local:
            item.update(state="unknown", source="remote_process")
            return item
        stamp = state.get("updated_at") or 0
        pid = state.get("pid")
        observed = process_state(pid, stamp)
        item.update(pid=pid, state=observed, source="os_process")
        if observed == "exited":
            previous = self.missing.get(aid)
            self.missing[aid] = (pid, stamp)
            authorized = self.desktop or (gateway.context.can_mutate() and attempt["owner_brain_id"] == gateway.context.brain_id)
            item["delivery_present"] = Path(runtime.get("delivery_path") or handle.cwd).is_file()
            if authorized and previous == (pid, stamp) and adapter._read_state(handle.name) == state:
                gateway.ledger.record_executor_exit(attempt, pid)
            return item
        self.missing.pop(aid, None)
        if observed == "present":
            directory = Path(handle.cwd) / ".conductor" / "artifacts" / aid
            output, repeated = _log_activity(directory, harness)
            last = max(output, stamp)
            item["last_activity_at"] = last or None
            if repeated:
                item["state"] = "repeated_output"
            elif last and now - last >= QUIET_SECONDS:
                item["state"] = "no_recent_output"
        return item

    def sample(self):
        from conductor.connections import _dsh_connection
        gateway = self.gateway
        now = time.time()
        controllers = {}
        pulses = read_controller_presence(gateway, now)
        dsh = _dsh_connection(gateway, now)
        native_dsh = None
        for brain in gateway.ledger.list_brains():
            if brain["owner"] == "panel-observer":
                continue
            pulse = pulses.get(brain["brain_id"], {})
            item = {"host": brain["host"], "session_id": brain["session_id"], "state": "unknown",
                    "transport_process": process_state(pulse.get("pid"), pulse.get("last_seen"))}
            if brain["host"] in {"codex", "cursor", "antigravity"}:
                item.update(_native_session(brain["host"], gateway.context.project_path, brain["session_id"], now))
            elif brain["host"] == "dsh":
                if native_dsh is None:
                    native_dsh = {s["session_id"]: s for s in discover_sessions(gateway.context.project_path)["sessions"]
                                  if s["harness"] == "dsh"}
                session = native_dsh.get(brain["session_id"], {})
                if session:
                    item.update(state=session["state"], runtime_source="dsh_native_store",
                                last_activity_at=session.get("updated_at"))
                if dsh["status"] == "connected":
                    live = next((s for s in dsh["sessions"] if s["session_id"] == brain["session_id"]), {})
                    if live.get("state") and live["state"] != "unknown":
                        item.update(state=live["state"], runtime_source="plugin_heartbeat")
            controllers[brain["brain_id"]] = item
        executors = {}
        for attempt in gateway.ledger.probe_attempts():
            try:
                executors[attempt["attempt_id"]] = self._executor(attempt, now)
            except Exception:
                logging.exception("Cannot observe attempt %s", attempt["attempt_id"])
                executors[attempt["attempt_id"]] = {"state": "unknown", "task_id": attempt["task_id"]}
        self.missing = {aid: value for aid, value in self.missing.items()
                        if executors.get(aid, {}).get("state") == "exited"}
        report = {"project_id": gateway.context.project_id, "checked_at": now, "interval_seconds": self.interval,
                  "controllers": controllers, "executors": executors}
        self.path.parent.mkdir(exist_ok=True, parents=True)
        temporary = self.path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            with gateway.ledger.configuration_guard():
                previous = self.latest()
                if previous.get("checked_at", 0) <= now:
                    for aid, item in previous.get("executors", {}).items():
                        if (aid not in executors and item.get("state") == "exited"
                                and now - item.get("observed_at", 0) < 900):
                            executors[aid] = item
                    for item in executors.values():
                        item.setdefault("observed_at", now)
                    temporary.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                    temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        return report

    def _run(self):
        while not self.stop.is_set():
            try:
                self.sample()
            except Exception:
                logging.exception("Project agent probe failed")
            self.stop.wait(self.interval)
