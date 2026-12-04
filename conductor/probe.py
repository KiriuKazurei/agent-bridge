"""Active bidirectional probe for controllers (dispatchers) and executors (CLI & MCP workers)."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from conductor.codex_status import native_codex_status
from conductor.executors import extract_latest_progress, extract_result_text, resolve_cli_binary, SUPPORTED_HOSTS
from conductor.lifecycle import read_exit_record, reconcile_task
from conductor.store import BridgeStore

DEFAULT_INTERVAL = 3.0
QUIET_SECONDS = 60.0
WORKER_STALE_SECONDS = 45.0


def process_state(pid: int | None, started_at: float = 0.0) -> str:
    """Return 'present', 'exited', or 'unknown' for a local OS PID."""
    if type(pid) is not int or not 0 < pid < 2**31:
        return "unknown"
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        # PROCESS_QUERY_LIMITED_INFORMATION (0x1000) | SYNCHRONIZE (0x100000)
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
            if started_at and kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                created = times[0].value / 10_000_000 - 11644473600
                if created > started_at + 2.0:
                    return "exited"  # OS reused the PID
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


def _probe_antigravity_session(project: Path, session_id: str) -> dict[str, Any]:
    database = Path.home() / ".gemini" / "antigravity" / "conversation_summaries.db"
    if not database.is_file() or not session_id:
        return {"state": "unknown"}
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute(
                "SELECT workspace_uris, status, killed, last_modified_time FROM conversation_summaries WHERE conversation_id = ?",
                (session_id,),
            ).fetchone()
        if not row:
            return {"state": "unknown"}
        target = unquote(project.resolve().as_uri()).rstrip("/")
        uris = [unquote(uri).rstrip("/") for uri in json.loads(row[0] or "[]")]
        if uris and os.path.normcase(target) not in {os.path.normcase(uri) for uri in uris}:
            return {"state": "unknown"}
        state = {"CASCADE_RUN_STATUS_RUNNING": "working", "CASCADE_RUN_STATUS_IDLE": "idle"}.get(row[1], "unknown")
        if row[2] == 1:
            state = "aborted"
        last_at = None
        if row[3]:
            try:
                last_at = datetime.fromisoformat(str(row[3]).replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        return {
            "state": state,
            "source": "antigravity_native_store",
            "last_event_at": last_at,
            "detail": "Antigravity 原生会话状态",
        }
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return {"state": "unknown"}


def _probe_cursor_session(project: Path, session_id: str, now: float) -> dict[str, Any]:
    if not session_id or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session_id):
        return {"state": "unknown"}
    slug = re.sub(r"[^\w-]+", "-", str(project.resolve())).strip("-")
    root = Path.home() / ".cursor" / "projects" / slug / "agent-transcripts"
    for path in (root / session_id / f"{session_id}.jsonl", root / f"{session_id}.jsonl"):
        try:
            stamp = path.stat().st_mtime
            age = max(0.0, now - stamp)
            return {
                "state": "working" if age < QUIET_SECONDS else "idle",
                "source": "cursor_transcript",
                "last_event_at": stamp,
                "detail": "Cursor 原生记录写入时间",
            }
        except OSError:
            continue
    return {"state": "unknown"}


def _probe_claude_session(project: Path, session_id: str, now: float) -> dict[str, Any]:
    if not session_id or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session_id):
        return {"state": "unknown"}
    slug = re.sub(r"[^a-zA-Z0-9-]+", "-", str(project.resolve())).strip("-")
    base = Path.home() / ".claude" / "projects"
    candidates = [base / slug / f"{session_id}.jsonl", base / f"-{slug}" / f"{session_id}.jsonl"]
    for path in candidates:
        try:
            stat = path.stat()
            stamp = stat.st_mtime
            age = max(0.0, now - stamp)
            detected_model = ""
            with path.open("rb") as stream:
                stream.seek(max(0, stat.st_size - 16384))
                tail = stream.read(16384).decode("utf-8", errors="replace")
            for line in reversed(tail.splitlines()):
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    evt = json.loads(line)
                    msg = evt.get("message") if isinstance(evt, dict) else None
                    if isinstance(msg, dict) and isinstance(msg.get("model"), str):
                        detected_model = msg["model"]
                        break
                except ValueError:
                    continue
            result: dict[str, Any] = {
                "state": "working" if age < QUIET_SECONDS else "idle",
                "source": "claude_transcript",
                "last_event_at": stamp,
                "detail": "Claude Code 会话记录",
            }
            if detected_model:
                result["detected_model"] = detected_model
            return result
        except OSError:
            continue
    return {"state": "unknown"}


def probe_native_session(host: str, project: Path, session_id: str, now: float) -> dict[str, Any]:
    host = (host or "").strip().lower()
    if host == "codex":
        raw = native_codex_status(project, session_id, now=now)
        return {
            "state": raw.get("state", "unknown"),
            "source": raw.get("runtime_source", "unavailable"),
            "last_event_at": raw.get("last_native_event_at"),
            "detail": raw.get("runtime_detail", ""),
        }
    if host == "antigravity":
        return _probe_antigravity_session(project, session_id)
    if host == "cursor":
        return _probe_cursor_session(project, session_id, now)
    if host == "claude":
        return _probe_claude_session(project, session_id, now)
    return {"state": "unknown"}


def _inspect_logs(stdout_path: str, stderr_path: str) -> tuple[float, int, bool]:
    last_output = 0.0
    total_bytes = 0
    repeating = False
    for raw_path in (stdout_path, stderr_path):
        if not raw_path:
            continue
        path = Path(raw_path)
        try:
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                if stat.st_size == 0:
                    continue
                total_bytes += stat.st_size
                last_output = max(last_output, stat.st_mtime)
                stream.seek(max(0, stat.st_size - 8192))
                lines = [ln for ln in stream.read(8192).strip().splitlines() if ln.strip()][-16:]
                if len(lines) == 16 and any(lines[p:] == lines[:-p] for p in (1, 2, 3, 4)):
                    repeating = True
        except OSError:
            continue
    return last_output, total_bytes, repeating


class ActiveProbe:
    """Continuously probes both controller (dispatcher) and executor (CLI/MCP) liveness & progress."""

    def __init__(self, store: BridgeStore, *, interval: float = DEFAULT_INTERVAL):
        self.store = store
        self.interval = max(0.5, float(interval))
        self.path = store.root / "probe.json"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._missing_counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._cached: dict[str, Any] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="bridge-active-probe", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def latest(self) -> dict[str, Any]:
        with self._lock:
            if self._cached:
                return dict(self._cached)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return self.sample()

    def _probe_task(self, task: dict[str, Any], workers_by_id: dict[str, dict[str, Any]], now: float) -> dict[str, Any]:
        task_id = task["task_id"]
        mode = task["executor_mode"]
        host = task["executor_host"]
        status = task["status"]
        base: dict[str, Any] = {
            "task_id": task_id,
            "title": task["title"],
            "status": status,
            "mode": mode,
            "executor_host": host,
            "executor_model": task["executor_model"],
            "caller_host": task["caller_host"],
            "caller_model": task["caller_model"],
            "health": "queued" if status == "queued" else "active",
            "detail": task.get("progress_text") or "",
            "last_activity_at": task.get("updated_at"),
            "output_bytes": 0,
            "pid": task.get("pid"),
            "worker_id": task.get("worker_id") or "",
        }

        if mode == "mcp":
            if status == "queued":
                online = any(
                    w["host"] == host and (now - w["last_seen"]) < WORKER_STALE_SECONDS
                    for w in workers_by_id.values()
                )
                base["health"] = "awaiting_worker" if online else "worker_offline"
                base["detail"] = f"等待 {host} MCP 执行端认领" if online else f"未检测到在线的 {host} MCP 执行端"
                return base
            worker = workers_by_id.get(task["worker_id"] or "")
            if worker:
                age = max(0.0, now - worker["last_seen"])
                base["last_activity_at"] = max(worker["last_seen"], task["updated_at"])
                if age >= WORKER_STALE_SECONDS:
                    base["health"] = "worker_offline"
                    base["detail"] = f"MCP 执行端心跳超时 ({int(age)}s)"
                elif now - task["updated_at"] >= QUIET_SECONDS:
                    base["health"] = "quiet"
                    base["detail"] = f"已 {int(now - task['updated_at'])}s 无新进度上报"
                else:
                    base["health"] = "active"
                    base["detail"] = task["progress_text"] or "MCP 执行端活跃运行中"
                if worker.get("session_id"):
                    base["native"] = probe_native_session(host, self.store.project_path, worker["session_id"], now)
            else:
                base["health"] = "quiet"
                base["detail"] = task["progress_text"] or "MCP 执行中（等待心跳）"
            return base

        # CLI mode probing
        if status == "queued":
            base["health"] = "queued"
            base["detail"] = task.get("progress_text") or f"等待启动 {host} CLI"
            return base
        pid = task.get("pid")
        started_at = float(task.get("started_at") or task.get("created_at") or 0.0)
        proc = process_state(pid, started_at) if pid else "unknown"
        last_output, total_bytes, repeating = _inspect_logs(task.get("stdout_path", ""), task.get("stderr_path", ""))
        base["process_state"] = proc
        base["output_bytes"] = total_bytes
        if last_output:
            base["last_activity_at"] = max(last_output, started_at)
        latest_line = extract_latest_progress(task.get("stdout_path", ""), task.get("stderr_path", ""))
        if latest_line:
            base["latest_output"] = latest_line
            if status == "running" and latest_line != task.get("progress_text"):
                self.store.update_task(task_id, progress_text=latest_line)
                base["detail"] = latest_line

        if proc == "exited" and status == "running":
            if read_exit_record(task) is not None:
                reconciled = reconcile_task(self.store, task, result_extractor=extract_result_text)
                self._missing_counts.pop(task_id, None)
                base["status"] = reconciled.get("status", status)
                base["health"] = "done"
                base["detail"] = reconciled.get("progress_text") or "已通过退出记录对账"
                return base

            count = self._missing_counts.get(task_id, 0) + 1
            self._missing_counts[task_id] = count
            base["health"] = "exited"
            base["detail"] = f"CLI 进程 (PID {pid}) 已退出"
            # Give watcher thread 2 probe cycles before reconciling orphaned processes
            if count >= 2:
                latest_task = self.store.get_task(task_id)
                if latest_task and latest_task["status"] == "running":
                    if read_exit_record(latest_task) is not None:
                        reconciled = reconcile_task(self.store, latest_task, result_extractor=extract_result_text)
                        self._missing_counts.pop(task_id, None)
                        base["status"] = reconciled.get("status", status)
                        base["health"] = "done"
                        base["detail"] = reconciled.get("progress_text") or "已通过退出记录对账"
                        return base
                    owner_pid = latest_task.get("owner_pid")
                    if (
                        latest_task.get("lifecycle") == "attached"
                        and owner_pid
                        and process_state(int(owner_pid)) == "exited"
                    ):
                        self.store.update_task(
                            task_id,
                            status="cancelled",
                            progress_text="所属调用方已退出，任务随之终止",
                            finished_at=now,
                        )
                        base["status"] = "cancelled"
                        base["health"] = "done"
                        base["detail"] = "所属调用方已退出，任务随之终止"
                        return base
                    stdout_p = Path(latest_task["stdout_path"])
                    stderr_p = Path(latest_task["stderr_path"])
                    out_t = stdout_p.read_text(encoding="utf-8", errors="replace") if stdout_p.is_file() else ""
                    err_t = stderr_p.read_text(encoding="utf-8", errors="replace") if stderr_p.is_file() else ""
                    self.store.update_task(
                        task_id,
                        status="failed",
                        result_text=extract_result_text(out_t, err_t),
                        error_text=err_t.strip()[-2000:] or f"探针检测到 CLI 进程 (PID {pid}) 已异常退出",
                        progress_text="进程已退出（探针回收）",
                        finished_at=now,
                    )
            return base

        self._missing_counts.pop(task_id, None)
        if repeating:
            base["health"] = "looping"
            base["detail"] = "疑似输出死循环（最近 16 行重复）"
        elif last_output and (now - last_output) >= QUIET_SECONDS:
            base["health"] = "quiet"
            base["detail"] = f"进程存活但已静默 {int(now - last_output)}s"
        elif not last_output and started_at and (now - started_at) >= QUIET_SECONDS:
            base["health"] = "quiet"
            base["detail"] = f"进程已运行 {int(now - started_at)}s，尚无输出"
        else:
            base["health"] = "active"
            if not base["detail"]:
                base["detail"] = f"CLI 活跃运行中 (PID {pid})" if pid else "CLI 运行中"
        return base

    def sample(self) -> dict[str, Any]:
        now = time.time()
        all_agents = self.store.list_agents()
        workers_by_id = {a["agent_id"]: a for a in all_agents if a["role"] == "worker"}

        controllers: list[dict[str, Any]] = []
        seen_controllers: set[str] = set()
        for agent in all_agents:
            if agent["role"] != "controller":
                continue
            seen_controllers.add(agent["agent_id"])
            age = max(0.0, now - agent["last_seen"])
            native = probe_native_session(agent["host"], self.store.project_path, agent["session_id"], now)
            state = native.get("state", "unknown")
            if state == "unknown":
                state = "active" if age < QUIET_SECONDS else "idle"
            model = agent["model"] or native.get("detected_model", "")
            controllers.append({
                "agent_id": agent["agent_id"],
                "host": agent["host"],
                "model": model,
                "session_id": agent["session_id"],
                "state": state,
                "last_seen": agent["last_seen"],
                "age_seconds": round(age, 1),
                "native": native,
            })

        workers: list[dict[str, Any]] = []
        for agent in workers_by_id.values():
            age = max(0.0, now - agent["last_seen"])
            workers.append({
                "agent_id": agent["agent_id"],
                "host": agent["host"],
                "model": agent["model"],
                "session_id": agent["session_id"],
                "online": age < WORKER_STALE_SECONDS,
                "state": "online" if age < WORKER_STALE_SECONDS else "offline",
                "current_task_id": agent["current_task_id"],
                "last_seen": agent["last_seen"],
                "age_seconds": round(age, 1),
            })

        active_tasks = self.store.active_tasks()
        executors: dict[str, dict[str, Any]] = {}
        for task in active_tasks:
            try:
                executors[task["task_id"]] = self._probe_task(task, workers_by_id, now)
            except Exception:
                logging.exception("Probe failed for task %s", task["task_id"])
                executors[task["task_id"]] = {
                    "task_id": task["task_id"],
                    "health": "unknown",
                    "detail": "探针采样异常",
                }

        # Prune missing counters for finished tasks
        active_ids = set(executors)
        self._missing_counts = {k: v for k, v in self._missing_counts.items() if k in active_ids}

        cli_bins = {host: bool(resolve_cli_binary(host)) for host in SUPPORTED_HOSTS}
        report = {
            "checked_at": now,
            "interval_seconds": self.interval,
            "controllers": controllers,
            "workers": workers,
            "executors": executors,
            "cli_available": cli_bins,
            "summary": {
                "controllers_count": len(controllers),
                "workers_online": sum(1 for w in workers if w["online"]),
                "active_tasks": len(executors),
                "healthy_tasks": sum(1 for e in executors.values() if e.get("health") == "active"),
                "attention_tasks": sum(
                    1 for e in executors.values() if e.get("health") in {"quiet", "looping", "exited", "worker_offline"}
                ),
            },
        }
        with self._lock:
            self._cached = report
        self._persist(report)
        return report

    def _persist(self, report: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
        finally:
            tmp.unlink(missing_ok=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:
                logging.exception("ActiveProbe cycle failed")
            self._stop.wait(self.interval)
