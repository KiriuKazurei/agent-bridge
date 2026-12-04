"""Lightweight SQLite store for tasks, model routes, and agent heartbeats."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

ACTIVE_TASK_STATUSES = frozenset({"queued", "running"})
TERMINAL_TASK_STATUSES = frozenset({"completed", "failed", "cancelled"})
ALL_TASK_STATUSES = ACTIVE_TASK_STATUSES | TERMINAL_TASK_STATUSES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    cwd TEXT NOT NULL,
    caller_host TEXT NOT NULL DEFAULT 'unknown',
    caller_model TEXT NOT NULL DEFAULT '',
    caller_session_id TEXT NOT NULL DEFAULT '',
    executor_host TEXT NOT NULL,
    executor_mode TEXT NOT NULL,
    executor_model TEXT NOT NULL DEFAULT '',
    executor_provider TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    progress_text TEXT NOT NULL DEFAULT '',
    result_text TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    worker_id TEXT NOT NULL DEFAULT '',
    stdout_path TEXT NOT NULL DEFAULT '',
    stderr_path TEXT NOT NULL DEFAULT '',
    cancel_marker TEXT NOT NULL DEFAULT '',
    exit_code INTEGER,
    lifecycle TEXT NOT NULL DEFAULT 'detached',
    owner_pid INTEGER,
    owner_instance TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    started_at REAL,
    updated_at REAL NOT NULL,
    finished_at REAL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    host TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    current_task_id TEXT NOT NULL DEFAULT '',
    last_seen REAL NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_agents_role_host ON agents(role, host);

CREATE TABLE IF NOT EXISTS executor_defaults (
    host TEXT PRIMARY KEY,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'auto',
    updated_at REAL NOT NULL
);
"""

_UPDATABLE_TASK_FIELDS = frozenset({
    "title",
    "caller_host",
    "caller_model",
    "caller_session_id",
    "executor_host",
    "executor_mode",
    "executor_model",
    "executor_provider",
    "reasoning_effort",
    "status",
    "progress_text",
    "result_text",
    "error_text",
    "pid",
    "worker_id",
    "stdout_path",
    "stderr_path",
    "cancel_marker",
    "exit_code",
    "lifecycle",
    "owner_pid",
    "owner_instance",
    "started_at",
    "updated_at",
    "finished_at",
})


def make_task_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    return f"t-{stamp}-{uuid.uuid4().hex[:6]}"


def _row_to_task(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    caller_model = item.get("caller_model") or ""
    exec_model = item.get("executor_model") or ""
    exec_provider = item.get("executor_provider") or ""
    effort = item.get("reasoning_effort") or ""
    exec_display = exec_model
    if exec_provider and exec_model:
        exec_display = f"{exec_provider} / {exec_model}"
    elif exec_provider and not exec_model:
        exec_display = exec_provider
    if effort and exec_display:
        exec_display = f"{exec_display} ({effort})"
    item["caller_label"] = f"{item['caller_host']}{(' · ' + caller_model) if caller_model else ''}"
    item["executor_label"] = f"{item['executor_host']}{(' · ' + exec_display) if exec_display else ''}"
    return item


def _row_to_agent(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        item["meta"] = json.loads(item.pop("meta_json", "{}") or "{}")
    except ValueError:
        item["meta"] = {}
    return item


class BridgeStore:
    """Single-file SQLite persistence under `<project>/.conductor/bridge.db`."""

    def __init__(self, project_path: str | Path):
        self.project_path = Path(project_path).resolve()
        self.root = self.project_path / ".conductor"
        self.logs_dir = self.root / "logs"
        self.db_path = self.root / "bridge.db"
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            self._ensure_migrations(conn)

    @staticmethod
    def _ensure_migrations(conn: sqlite3.Connection) -> None:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        migrations = (
            ("lifecycle", "TEXT NOT NULL DEFAULT 'detached'"),
            ("owner_pid", "INTEGER"),
            ("owner_instance", "TEXT NOT NULL DEFAULT ''"),
        )
        for col, ddl in migrations:
            if col not in columns:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {ddl}")

    @contextmanager
    def _connect(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def create_task(
        self,
        *,
        prompt: str,
        executor_host: str,
        executor_mode: str,
        title: str = "",
        cwd: str = "",
        caller_host: str = "unknown",
        caller_model: str = "",
        caller_session_id: str = "",
        executor_model: str = "",
        executor_provider: str = "",
        reasoning_effort: str = "",
        task_id: str = "",
        lifecycle: str = "detached",
        owner_pid: int | None = None,
        owner_instance: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        tid = task_id.strip() if task_id else make_task_id()
        clean_title = title.strip() or prompt.strip().splitlines()[0][:80]
        resolved_cwd = str(Path(cwd).resolve()) if cwd else str(self.project_path)
        stdout_path = str(self.logs_dir / f"{tid}.stdout.log")
        stderr_path = str(self.logs_dir / f"{tid}.stderr.log")
        cancel_marker = str(self.logs_dir / f"{tid}.cancel")
        clean_lifecycle = (lifecycle or "detached").strip().lower() or "detached"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, title, prompt, cwd,
                    caller_host, caller_model, caller_session_id,
                    executor_host, executor_mode, executor_model, executor_provider, reasoning_effort,
                    status, stdout_path, stderr_path, cancel_marker,
                    lifecycle, owner_pid, owner_instance,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    clean_title,
                    prompt,
                    resolved_cwd,
                    caller_host.strip().lower() or "unknown",
                    caller_model.strip(),
                    caller_session_id.strip(),
                    executor_host.strip().lower(),
                    executor_mode.strip().lower(),
                    executor_model.strip(),
                    executor_provider.strip(),
                    reasoning_effort.strip(),
                    stdout_path,
                    stderr_path,
                    cancel_marker,
                    clean_lifecycle,
                    owner_pid,
                    (owner_instance or "").strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (tid,)).fetchone()
        return _row_to_task(row) or {}

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return _row_to_task(row)

    def list_tasks(self, *, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._connect() as conn:
            if status and status in ALL_TASK_STATUSES:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [_row_to_task(r) for r in rows if r is not None]

    def active_tasks(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status IN ('queued', 'running') ORDER BY created_at DESC"
            ).fetchall()
        return [_row_to_task(r) for r in rows if r is not None]

    def list_owned_active(
        self,
        owner_instance: str,
        *,
        lifecycle: str | None = None,
    ) -> list[dict[str, Any]]:
        owner = (owner_instance or "").strip()
        if not owner:
            return []
        with self._connect() as conn:
            if lifecycle:
                rows = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE owner_instance = ? AND lifecycle = ? AND status IN ('queued', 'running')
                    ORDER BY created_at DESC
                    """,
                    (owner, lifecycle.strip().lower()),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE owner_instance = ? AND status IN ('queued', 'running')
                    ORDER BY created_at DESC
                    """,
                    (owner,),
                ).fetchall()
        return [_row_to_task(r) for r in rows if r is not None]

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any] | None:
        updates = {k: v for k, v in fields.items() if k in _UPDATABLE_TASK_FIELDS}
        if not updates:
            return self.get_task(task_id)
        updates.setdefault("updated_at", time.time())
        columns = ", ".join(f"{k} = ?" for k in updates)
        values = [*updates.values(), task_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE tasks SET {columns} WHERE task_id = ?", values)
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return _row_to_task(row)

    def delete_task(self, task_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
            return cur.rowcount > 0

    def claim_next_mcp_task(
        self,
        executor_host: str,
        worker_id: str,
        *,
        executor_model: str = "",
    ) -> dict[str, Any] | None:
        host = executor_host.strip().lower()
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM tasks
                WHERE executor_host = ? AND executor_mode = 'mcp' AND status = 'queued'
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (host,),
            ).fetchone()
            if row is None:
                return None
            model_to_save = row["executor_model"] or executor_model.strip()
            conn.execute(
                """
                UPDATE tasks
                SET status = 'running',
                    worker_id = ?,
                    executor_model = ?,
                    started_at = COALESCE(started_at, ?),
                    updated_at = ?,
                    progress_text = CASE WHEN progress_text = '' THEN '已被 MCP 执行端认领' ELSE progress_text END
                WHERE task_id = ? AND status = 'queued'
                """,
                (worker_id, model_to_save, now, now, row["task_id"]),
            )
            claimed = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (row["task_id"],)).fetchone()
        return _row_to_task(claimed)

    def list_mcp_queue(self, executor_host: str, *, include_running: bool = False) -> list[dict[str, Any]]:
        host = executor_host.strip().lower()
        statuses = ("queued", "running") if include_running else ("queued",)
        placeholders = ",".join("?" for _ in statuses)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM tasks
                WHERE executor_host = ? AND executor_mode = 'mcp' AND status IN ({placeholders})
                ORDER BY created_at ASC
                """,
                (host, *statuses),
            ).fetchall()
        return [_row_to_task(r) for r in rows if r is not None]

    def upsert_agent(
        self,
        agent_id: str,
        *,
        role: str,
        host: str,
        model: str = "",
        session_id: str = "",
        pid: int | None = None,
        status: str = "active",
        current_task_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agents (
                    agent_id, role, host, model, session_id, pid, status, current_task_id, last_seen, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    role = excluded.role,
                    host = excluded.host,
                    model = CASE WHEN excluded.model != '' THEN excluded.model ELSE agents.model END,
                    session_id = CASE WHEN excluded.session_id != '' THEN excluded.session_id ELSE agents.session_id END,
                    pid = COALESCE(excluded.pid, agents.pid),
                    status = excluded.status,
                    current_task_id = excluded.current_task_id,
                    last_seen = excluded.last_seen,
                    meta_json = excluded.meta_json
                """,
                (
                    agent_id,
                    role.strip().lower(),
                    host.strip().lower(),
                    model.strip(),
                    session_id.strip(),
                    pid,
                    status.strip().lower() or "active",
                    current_task_id.strip(),
                    now,
                    meta_json,
                ),
            )
            row = conn.execute("SELECT * FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
        return _row_to_agent(row)

    def list_agents(self, *, role: str | None = None, max_age: float | None = None) -> list[dict[str, Any]]:
        cutoff = (time.time() - max_age) if max_age is not None else None
        with self._connect() as conn:
            if role and cutoff is not None:
                rows = conn.execute(
                    "SELECT * FROM agents WHERE role = ? AND last_seen >= ? ORDER BY last_seen DESC",
                    (role, cutoff),
                ).fetchall()
            elif role:
                rows = conn.execute(
                    "SELECT * FROM agents WHERE role = ? ORDER BY last_seen DESC",
                    (role,),
                ).fetchall()
            elif cutoff is not None:
                rows = conn.execute(
                    "SELECT * FROM agents WHERE last_seen >= ? ORDER BY last_seen DESC",
                    (cutoff,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM agents ORDER BY last_seen DESC").fetchall()
        return [_row_to_agent(r) for r in rows]

    def get_executor_defaults(self) -> dict[str, dict[str, Any]]:
        hosts = ("antigravity", "cursor", "codex", "claude")
        result = {
            h: {"host": h, "model": "", "provider": "", "reasoning_effort": "", "mode": "auto", "updated_at": 0.0}
            for h in hosts
        }
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM executor_defaults").fetchall()
        for row in rows:
            item = dict(row)
            result[item["host"]] = item
        return result

    def get_executor_default(self, host: str) -> dict[str, Any]:
        h = (host or "").strip().lower()
        return self.get_executor_defaults().get(
            h,
            {"host": h, "model": "", "provider": "", "reasoning_effort": "", "mode": "auto", "updated_at": 0.0},
        )

    def set_executor_default(
        self,
        host: str,
        *,
        model: str = "",
        provider: str = "",
        reasoning_effort: str = "",
        mode: str = "auto",
    ) -> dict[str, Any]:
        h = (host or "").strip().lower()
        clean_mode = (mode or "auto").strip().lower()
        if clean_mode not in {"auto", "cli", "mcp"}:
            clean_mode = "auto"
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO executor_defaults (host, model, provider, reasoning_effort, mode, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(host) DO UPDATE SET
                    model = excluded.model,
                    provider = excluded.provider,
                    reasoning_effort = excluded.reasoning_effort,
                    mode = excluded.mode,
                    updated_at = excluded.updated_at
                """,
                (h, model.strip(), provider.strip(), reasoning_effort.strip(), clean_mode, now),
            )
            row = conn.execute("SELECT * FROM executor_defaults WHERE host = ?", (h,)).fetchone()
        return dict(row)

    def build_routes(self, *, limit: int = 100) -> dict[str, Any]:
        """Build model-to-model routing view data: active edges, matrix summary, and recent history."""
        tasks = self.list_tasks(limit=limit)
        matrix: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        active_routes: list[dict[str, Any]] = []
        recent_routes: list[dict[str, Any]] = []

        for task in tasks:
            caller_host = task["caller_host"] or "unknown"
            caller_model = task["caller_model"] or "未指定模型"
            exec_host = task["executor_host"] or "unknown"
            exec_model = task["executor_model"] or "默认模型"
            exec_provider = task["executor_provider"] or ""
            effort = task["reasoning_effort"] or ""
            mode = task["executor_mode"] or "cli"

            route_item = {
                "task_id": task["task_id"],
                "title": task["title"],
                "status": task["status"],
                "mode": mode,
                "caller_host": caller_host,
                "caller_model": caller_model,
                "caller_session_id": task["caller_session_id"],
                "executor_host": exec_host,
                "executor_model": exec_model,
                "executor_provider": exec_provider,
                "reasoning_effort": effort,
                "progress_text": task["progress_text"],
                "pid": task["pid"],
                "worker_id": task["worker_id"],
                "created_at": task["created_at"],
                "started_at": task["started_at"],
                "updated_at": task["updated_at"],
                "finished_at": task["finished_at"],
            }
            recent_routes.append(route_item)
            if task["status"] in ACTIVE_TASK_STATUSES:
                active_routes.append(route_item)

            key = (caller_host, caller_model, exec_host, exec_model, mode)
            bucket = matrix.get(key)
            if bucket is None:
                bucket = {
                    "caller_host": caller_host,
                    "caller_model": caller_model,
                    "executor_host": exec_host,
                    "executor_model": exec_model,
                    "executor_provider": exec_provider,
                    "mode": mode,
                    "total": 0,
                    "running": 0,
                    "completed": 0,
                    "failed": 0,
                    "cancelled": 0,
                    "last_seen": task["updated_at"],
                }
                matrix[key] = bucket
            bucket["total"] += 1
            if task["status"] in ACTIVE_TASK_STATUSES:
                bucket["running"] += 1
            elif task["status"] == "completed":
                bucket["completed"] += 1
            elif task["status"] == "failed":
                bucket["failed"] += 1
            elif task["status"] == "cancelled":
                bucket["cancelled"] += 1
            bucket["last_seen"] = max(bucket["last_seen"], task["updated_at"])

        pairs = sorted(matrix.values(), key=lambda item: (item["running"] > 0, item["last_seen"]), reverse=True)
        return {
            "totals": {
                "total": len(tasks),
                "active": len(active_routes),
                "completed": sum(1 for t in tasks if t["status"] == "completed"),
                "failed": sum(1 for t in tasks if t["status"] == "failed"),
                "cancelled": sum(1 for t in tasks if t["status"] == "cancelled"),
                "unique_pairs": len(pairs),
            },
            "active": active_routes,
            "pairs": pairs,
            "recent": recent_routes,
        }
