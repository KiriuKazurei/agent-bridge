"""SQLite ledger. One database per project under .conductor/ledger.db."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from conductor.errors import ConductorError
from conductor.models import dumps, utcnow
from conductor.planner import find_cycle
from conductor.state_machine import transition

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS brain_contexts (
  brain_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  host TEXT NOT NULL,
  owner TEXT NOT NULL,
  role TEXT NOT NULL,
  session_binding TEXT NOT NULL,
  session_id TEXT,
  access TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS requirements (
  requirement_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  parent_id TEXT,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  priority TEXT NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  owner_brain_id TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  scope TEXT NOT NULL,
  out_of_scope TEXT NOT NULL,
  acceptance_criteria TEXT NOT NULL,
  executor TEXT NOT NULL,
  reviewer TEXT NOT NULL,
  status TEXT NOT NULL,
  rework_count INTEGER NOT NULL DEFAULT 0,
  rework_limit INTEGER NOT NULL,
  plan_revision TEXT,
  dispatch_claim TEXT,
  blocked_reason TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_requirements (
  task_id TEXT NOT NULL,
  requirement_id TEXT NOT NULL,
  PRIMARY KEY (task_id, requirement_id)
);
CREATE TABLE IF NOT EXISTS task_edges (
  edge_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  from_task TEXT NOT NULL,
  to_task TEXT NOT NULL,
  edge_type TEXT NOT NULL,
  UNIQUE(from_task, to_task, edge_type)
);
CREATE TABLE IF NOT EXISTS attempts (
  attempt_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  request_id TEXT,
  executor_ref TEXT NOT NULL,
  prompt_snapshot TEXT NOT NULL,
  agent_name TEXT,
  pane_id TEXT,
  status TEXT NOT NULL,
  dispatch_ref TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(task_id, seq)
);
CREATE TABLE IF NOT EXISTS deliveries (
  delivery_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL UNIQUE,
  summary TEXT NOT NULL,
  files_json TEXT NOT NULL,
  diff_stat TEXT NOT NULL,
  command_refs_json TEXT NOT NULL,
  checklist_json TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
  review_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  reviewer_ref TEXT NOT NULL,
  status TEXT NOT NULL,
  findings_json TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  draft_text TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS brain_requests (
  owner_scope TEXT NOT NULL,
  request_id TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  tool TEXT NOT NULL,
  result_json TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (owner_scope, request_id)
);
CREATE TABLE IF NOT EXISTS handoffs (
  handoff_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  from_brain_id TEXT NOT NULL,
  to_brain_id TEXT NOT NULL,
  task_id TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_mirrors (
  task_id TEXT PRIMARY KEY,
  herdr_status TEXT,
  reason TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_edges_to ON task_edges(to_task);
CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id, seq);
CREATE TABLE IF NOT EXISTS retry_authorizations (
  authorization_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, brain_id TEXT NOT NULL,
  additional_attempts INTEGER NOT NULL, user_reply TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rework_authorizations (
  authorization_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, brain_id TEXT NOT NULL,
  additional_attempts INTEGER NOT NULL, user_reply TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failure_assessments (
  assessment_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
  brain_id TEXT NOT NULL, assessment_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dependency_changes (
  change_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, brain_id TEXT NOT NULL,
  change_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS resume_records (
  resume_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, brain_id TEXT NOT NULL,
  record_json TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


def _order_requirements(items: list[dict]) -> list[dict]:
    by_id = {item["requirement_id"]: item for item in items}
    ordered: list[dict] = []
    seen: set[str] = set()

    def visit(item: dict, stack: set[str]) -> None:
        requirement_id = item["requirement_id"]
        if requirement_id in seen:
            return
        if requirement_id in stack:
            raise ConductorError("cycle_detected", "需求父子关系形成环")
        stack.add(requirement_id)
        parent_id = item.get("parent_id")
        if parent_id and parent_id in by_id:
            visit(by_id[parent_id], stack)
        stack.remove(requirement_id)
        seen.add(requirement_id)
        ordered.append(item)

    for item in items:
        visit(item, set())
    return ordered


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return dict(row)


class Ledger:
    def __init__(self, project_path: Path):
        self.project_path = Path(project_path).resolve()
        self.root = self.project_path / ".conductor"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "artifacts").mkdir(exist_ok=True)
        (self.root / "plans").mkdir(exist_ok=True)
        self.db_path = self.root / "ledger.db"
        self._lock = threading.RLock()
        self._inflight: set[tuple[str, str]] = set()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        # Additive migration: preserve all existing tasks, attempts and reviews.
        for table, column in (("attempts", "runtime_json"), ("reviews", "source_snapshot")):
            columns = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
        for column in ("infra_retry_count", "infra_retry_limit"):
            if column not in {row[1] for row in self._conn.execute("PRAGMA table_info(tasks)")}:
                # Existing tasks receive no additional execution authorization.
                self._conn.execute(f"ALTER TABLE tasks ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        task_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tasks)")}
        for column, ddl in (
            ("task_type", "TEXT NOT NULL DEFAULT 'code'"),
            ("inputs_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("media_spec_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if column not in task_columns:
                self._conn.execute(f"ALTER TABLE tasks ADD COLUMN {column} {ddl}")
        delivery_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(deliveries)")}
        if "artifacts_json" not in delivery_columns:
            self._conn.execute("ALTER TABLE deliveries ADD COLUMN artifacts_json TEXT NOT NULL DEFAULT '[]'")
        now = utcnow()
        from conductor.context import project_id_for

        self.project_id = project_id_for(self.project_path)
        self._conn.execute(
            "INSERT OR IGNORE INTO projects(project_id, path, created_at) VALUES (?, ?, ?)",
            (self.project_id, str(self.project_path), now),
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def register_brain(self, brain: dict) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO brain_contexts(
                  brain_id, project_id, host, owner, role, session_binding, session_id, access, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    brain["brain_id"],
                    brain["project_id"],
                    brain["host"],
                    brain["owner"],
                    brain["role"],
                    brain["session_binding"],
                    brain["session_id"],
                    brain["access"],
                    utcnow(),
                ),
            )
            self._conn.commit()

    def list_brains(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM brain_contexts WHERE project_id=? ORDER BY created_at",
                (self.project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def reserve_request(self, owner_scope: str, request_id: str, digest: str, tool: str) -> dict:
        key = (owner_scope, request_id)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM brain_requests WHERE owner_scope=? AND request_id=?",
                    (owner_scope, request_id),
                ).fetchone()
                if row is None:
                    now = utcnow()
                    self._conn.execute(
                        """
                        INSERT INTO brain_requests(
                          owner_scope, request_id, payload_hash, tool, result_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, NULL, ?, ?)
                        """,
                        (owner_scope, request_id, digest, tool, now, now),
                    )
                    self._inflight.add(key)
                    self._conn.commit()
                    return {"mode": "execute"}
                if row["payload_hash"] != digest:
                    self._conn.rollback()
                    raise ConductorError("idempotency_conflict", "同一 request_id 的内容与已记录请求不一致")
                if row["result_json"]:
                    self._conn.rollback()
                    return {"mode": "replay", "stored": json.loads(row["result_json"])}
                self._conn.rollback()
                if key in self._inflight:
                    return {"mode": "wait"}
                raise ConductorError("effect_unknown", "该 request_id 已占用但结果未知，不会自动重放")
            except ConductorError:
                raise
            except Exception:
                self._conn.rollback()
                raise

    def finish_request(self, owner_scope: str, request_id: str, stored: dict) -> None:
        key = (owner_scope, request_id)
        with self._lock:
            now = utcnow()
            self._conn.execute(
                """
                UPDATE brain_requests SET result_json=?, updated_at=?
                WHERE owner_scope=? AND request_id=?
                """,
                (dumps(stored), now, owner_scope, request_id),
            )
            self._conn.commit()
            self._inflight.discard(key)

    def wait_result(self, owner_scope: str, request_id: str, timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                row = self._conn.execute(
                    "SELECT result_json, payload_hash FROM brain_requests WHERE owner_scope=? AND request_id=?",
                    (owner_scope, request_id),
                ).fetchone()
                if row and row["result_json"]:
                    return json.loads(row["result_json"])
            time.sleep(0.01)
        raise ConductorError("effect_unknown", "等待同 request_id 的结果超时，不会自动重放")

    def get_request(self, owner_scope: str, request_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM brain_requests WHERE owner_scope=? AND request_id=?",
                (owner_scope, request_id),
            ).fetchone()
        return _row(row)

    def insert_pending_request_for_test(self, owner_scope: str, request_id: str, digest: str, tool: str) -> None:
        """Test hook: a crashed caller left a pending row with no in-process owner."""
        with self._lock:
            now = utcnow()
            self._conn.execute(
                """
                INSERT INTO brain_requests(
                  owner_scope, request_id, payload_hash, tool, result_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?)
                """,
                (owner_scope, request_id, digest, tool, now, now),
            )
            self._conn.commit()

    def _tasks_unlocked(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM tasks WHERE project_id=? ORDER BY created_at, task_id",
            (self.project_id,),
        ).fetchall()
        return [self._task_from_row(row) for row in rows]

    def _edges_unlocked(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM task_edges WHERE project_id=? ORDER BY edge_id",
            (self.project_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _task_from_row(self, row: sqlite3.Row) -> dict:
        data = dict(row)
        data["acceptance_criteria"] = json.loads(data["acceptance_criteria"])
        data["task_type"] = data.get("task_type") or "code"
        data["inputs"] = json.loads(data.get("inputs_json") or "[]")
        data["media_spec"] = json.loads(data.get("media_spec_json") or "{}")
        return data

    def list_tasks(self) -> list[dict]:
        with self._lock:
            return self._tasks_unlocked()

    def probe_attempts(self):
        with self._lock:
            return [dict(row) for row in self._conn.execute("""
                SELECT a.task_id, a.attempt_id, a.runtime_json, a.executor_ref, a.agent_name, a.pane_id,
                       t.status AS task_status, t.owner_brain_id FROM tasks t
                JOIN attempts a ON a.task_id=t.task_id AND a.seq=(
                    SELECT MAX(seq) FROM attempts WHERE task_id=t.task_id)
                WHERE t.project_id=? AND t.status IN ('running','dispatched','blocked','cancelling')
            """, (self.project_id,))]

    def record_executor_exit(self, attempt, pid):
        """Settle only the still-current attempt whose native receipt was lost."""
        with self.configuration_guard():
            active = self.latest_attempt(attempt["task_id"])
            task = self.get_task(attempt["task_id"])
            if (not active or active["attempt_id"] != attempt["attempt_id"]
                    or task["status"] != attempt["task_status"]
                    or active["runtime_json"] != attempt["runtime_json"]):
                return
            runtime = json.loads(active["runtime_json"] or "{}")
            if runtime.get("dispatch_state") in {"sending", "unknown"}:
                return
            status = "cancelled" if task["status"] == "cancelling" else "failed"
            runtime.update(probe_exit_pid=pid, drained=False, failure_reason="executor_exited_without_receipt")
            now = utcnow()
            self._conn.execute("UPDATE attempts SET status=?,runtime_json=?,updated_at=? WHERE attempt_id=?",
                               (status, dumps(runtime), now, active["attempt_id"]))
            self._conn.execute("UPDATE tasks SET status=?,blocked_reason=?,dispatch_claim=NULL,updated_at=? WHERE task_id=?",
                               (status, runtime["failure_reason"], now, task["task_id"]))

    def list_edges(self) -> list[dict]:
        with self._lock:
            return self._edges_unlocked()

    def get_task(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None or row["project_id"] != self.project_id:
            return None
        return self._task_from_row(row)

    def list_requirements(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM requirements WHERE project_id=? ORDER BY requirement_id",
                (self.project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_requirement(self, requirement_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM requirements WHERE requirement_id=?",
                (requirement_id,),
            ).fetchone()
        if row is None or row["project_id"] != self.project_id:
            return None
        return dict(row)

    def linked_requirements(self, task_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT requirement_id FROM task_requirements WHERE task_id=? ORDER BY requirement_id",
                (task_id,),
            ).fetchall()
        return [row["requirement_id"] for row in rows]

    def linked_tasks(self, requirement_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT task_id FROM task_requirements WHERE requirement_id=? ORDER BY task_id",
                (requirement_id,),
            ).fetchall()
        return [row["task_id"] for row in rows]

    def _require_requirement_graph(self, requirement_id: str, parent_id: str | None) -> None:
        seen = set()
        cursor = parent_id
        while cursor:
            if cursor == requirement_id or cursor in seen:
                raise ConductorError("cycle_detected", "需求父子关系形成环")
            seen.add(cursor)
            row = self._conn.execute(
                "SELECT parent_id FROM requirements WHERE requirement_id=? AND project_id=?",
                (cursor, self.project_id),
            ).fetchone()
            if row is None:
                raise ConductorError("not_found", f"父需求不存在: {cursor}")
            cursor = row["parent_id"]

    def upsert_requirement(self, fields: dict) -> dict:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                saved = self._upsert_requirement_unlocked(fields)
                self._conn.commit()
                return saved
            except Exception:
                self._conn.rollback()
                raise

    def _upsert_requirement_unlocked(self, fields: dict) -> dict:
        now = utcnow()
        self._require_requirement_graph(fields["requirement_id"], fields.get("parent_id"))
        if fields["status"] == "done":
            self._assert_requirement_done_unlocked(fields["requirement_id"])
        existing = self._conn.execute(
            "SELECT * FROM requirements WHERE requirement_id=?",
            (fields["requirement_id"],),
        ).fetchone()
        if existing and existing["project_id"] != self.project_id:
            raise ConductorError("invalid_args", "requirement_id 已被其他项目占用")
        if existing is None:
            self._conn.execute(
                """
                INSERT INTO requirements(
                  requirement_id, project_id, parent_id, title, description, priority, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fields["requirement_id"],
                    self.project_id,
                    fields.get("parent_id"),
                    fields["title"],
                    fields["description"],
                    fields["priority"],
                    fields["status"],
                    now,
                    now,
                ),
            )
        else:
            self._conn.execute(
                """
                UPDATE requirements
                SET parent_id=?, title=?, description=?, priority=?, status=?, updated_at=?
                WHERE requirement_id=?
                """,
                (
                    fields.get("parent_id"),
                    fields["title"],
                    fields["description"],
                    fields["priority"],
                    fields["status"],
                    now,
                    fields["requirement_id"],
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM requirements WHERE requirement_id=?",
            (fields["requirement_id"],),
        ).fetchone()
        return dict(row)

    def _assert_requirement_done_unlocked(self, requirement_id: str) -> None:
        rows = self._conn.execute(
            """
            SELECT t.status FROM task_requirements tr
            JOIN tasks t ON t.task_id = tr.task_id
            WHERE tr.requirement_id=?
            """,
            (requirement_id,),
        ).fetchall()
        if not rows or any(row["status"] != "accepted" for row in rows):
            raise ConductorError("requirement_open_tasks", "仍有任务未 accepted，不能把需求标为 done")

    def link_task(self, requirement_id: str, task_id: str) -> None:
        with self._lock:
            req = self._conn.execute(
                "SELECT project_id FROM requirements WHERE requirement_id=?",
                (requirement_id,),
            ).fetchone()
            task = self._conn.execute("SELECT project_id FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if req is None or req["project_id"] != self.project_id:
                raise ConductorError("not_found", f"需求不存在: {requirement_id}")
            if task is None or task["project_id"] != self.project_id:
                raise ConductorError("not_found", f"任务不存在: {task_id}")
            self._conn.execute(
                "INSERT OR IGNORE INTO task_requirements(task_id, requirement_id) VALUES (?, ?)",
                (task_id, requirement_id),
            )
            self._conn.commit()

    def _task_signature(self, task: dict) -> dict:
        return {
            "title": task["title"],
            "description": task["description"],
            "scope": task["scope"],
            "out_of_scope": task["out_of_scope"],
            "acceptance_criteria": task["acceptance_criteria"],
            "executor": task["executor"],
            "reviewer": task["reviewer"],
            "task_type": task.get("task_type") or "code",
            "inputs": task.get("inputs") or [],
            "media_spec": task.get("media_spec") or {},
        }

    def apply_plan(
        self,
        *,
        owner_brain_id: str,
        plan_revision: str,
        requirements: list[dict],
        tasks: list[dict],
        edges: list[dict],
        rework_limit: int,
        infra_retry_limit: int = 2,
    ) -> dict:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for requirement in _order_requirements(requirements):
                    self._upsert_requirement_unlocked(requirement)
                for task in tasks:
                    new = self.get_task(task["task_id"]) is None
                    self._upsert_task_unlocked(task, owner_brain_id, plan_revision, rework_limit)
                    if new:
                        self._conn.execute("UPDATE tasks SET infra_retry_limit=? WHERE task_id=?", (infra_retry_limit, task["task_id"]))
                for task in tasks:
                    self._replace_links_unlocked(task)
                for edge in edges:
                    for task_id in (edge["from_task"], edge["to_task"]):
                        task = self.get_task(task_id)
                        if task and task["owner_brain_id"] != owner_brain_id:
                            raise ConductorError("not_owner", "修改依赖需要任务所有权")
                    self._insert_edge_unlocked(edge)
                node_ids = [row["task_id"] for row in self._tasks_unlocked()]
                pairs = [(edge["from_task"], edge["to_task"]) for edge in self._edges_unlocked()]
                cycle = find_cycle(node_ids, pairs)
                if cycle:
                    raise ConductorError("cycle_detected", "任务依赖形成环: " + " -> ".join(cycle))
                ready = self._promote_ready_unlocked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return {
            "plan_revision": plan_revision,
            "requirement_ids": [item["requirement_id"] for item in requirements],
            "task_ids": [item["task_id"] for item in tasks],
            "ready": ready,
        }

    def _upsert_task_unlocked(self, task: dict, owner_brain_id: str, plan_revision: str, rework_limit: int) -> None:
        now = utcnow()
        existing = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task["task_id"],)).fetchone()
        signature = self._task_signature(task)
        if existing is None:
            self._conn.execute(
                """
                INSERT INTO tasks(
                  task_id, project_id, owner_brain_id, title, description, scope, out_of_scope,
                  acceptance_criteria, executor, reviewer, status, rework_count, rework_limit,
                  plan_revision, dispatch_claim, blocked_reason, task_type, inputs_json, media_spec_json,
                  created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, NULL, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    task["task_id"],
                    self.project_id,
                    owner_brain_id,
                    signature["title"],
                    signature["description"],
                    signature["scope"],
                    signature["out_of_scope"],
                    dumps(signature["acceptance_criteria"]),
                    signature["executor"],
                    signature["reviewer"],
                    rework_limit,
                    plan_revision,
                    signature["task_type"],
                    dumps(signature["inputs"]),
                    dumps(signature["media_spec"]),
                    now,
                    now,
                ),
            )
            return
        if existing["project_id"] != self.project_id:
            raise ConductorError("invalid_args", "task_id 已被其他项目占用")
        current = self._task_from_row(existing)
        if current["owner_brain_id"] != owner_brain_id and not self.has_handoff(owner_brain_id, task["task_id"]):
            raise ConductorError("not_owner", "修改计划需要任务所有权或交接")
        current_sig = self._task_signature(current)
        if current_sig != signature:
            if current["status"] not in {"pending", "ready"}:
                raise ConductorError("plan_drift", f"任务 {task['task_id']} 已离开 pending/ready，业务范围和验收标准已冻结；执行选项请使用配置接口")
            self._conn.execute(
                """
                UPDATE tasks
                SET title=?, description=?, scope=?, out_of_scope=?, acceptance_criteria=?,
                    executor=?, reviewer=?, plan_revision=?, task_type=?, inputs_json=?, media_spec_json=?, updated_at=?
                WHERE task_id=?
                """,
                (
                    signature["title"],
                    signature["description"],
                    signature["scope"],
                    signature["out_of_scope"],
                    dumps(signature["acceptance_criteria"]),
                    signature["executor"],
                    signature["reviewer"],
                    plan_revision,
                    signature["task_type"],
                    dumps(signature["inputs"]),
                    dumps(signature["media_spec"]),
                    now,
                    task["task_id"],
                ),
            )

    def _replace_links_unlocked(self, task: dict) -> None:
        existing = self._conn.execute("SELECT status FROM tasks WHERE task_id=?", (task["task_id"],)).fetchone()
        current_links = [
            row["requirement_id"]
            for row in self._conn.execute(
                "SELECT requirement_id FROM task_requirements WHERE task_id=? ORDER BY requirement_id",
                (task["task_id"],),
            ).fetchall()
        ]
        desired = sorted(set(task["requirement_ids"]))
        if existing["status"] not in {"pending", "ready"} and current_links != desired:
            raise ConductorError("plan_drift", f"任务 {task['task_id']} 已离开 pending，不能修改需求关联")
        if existing["status"] not in {"pending", "ready"} and current_links == desired:
            return
        for requirement_id in desired:
            row = self._conn.execute(
                "SELECT project_id FROM requirements WHERE requirement_id=?",
                (requirement_id,),
            ).fetchone()
            if row is None or row["project_id"] != self.project_id:
                raise ConductorError("not_found", f"需求不存在: {requirement_id}")
        self._conn.execute("DELETE FROM task_requirements WHERE task_id=?", (task["task_id"],))
        for requirement_id in desired:
            self._conn.execute(
                "INSERT INTO task_requirements(task_id, requirement_id) VALUES (?, ?)",
                (task["task_id"], requirement_id),
            )

    def _insert_edge_unlocked(self, edge: dict) -> None:
        if edge["from_task"] == edge["to_task"]:
            raise ConductorError("invalid_args", "依赖不能指向自身")
        for task_id in (edge["from_task"], edge["to_task"]):
            row = self._conn.execute("SELECT status, project_id FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None or row["project_id"] != self.project_id:
                raise ConductorError("not_found", f"任务不存在: {task_id}")
        existing = self._conn.execute(
            """
            SELECT edge_id FROM task_edges
            WHERE from_task=? AND to_task=? AND edge_type=?
            """,
            (edge["from_task"], edge["to_task"], edge["edge_type"]),
        ).fetchone()
        if existing:
            return
        for task_id in (edge["from_task"], edge["to_task"]):
            status = self._conn.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()["status"]
            if status not in {"pending", "ready"}:
                raise ConductorError("plan_drift", f"任务 {task_id} 已离开 pending，不能新增依赖")
        edge_id = f"e-{edge['from_task']}-{edge['to_task']}-{edge['edge_type']}"
        self._conn.execute(
            """
            INSERT INTO task_edges(edge_id, project_id, from_task, to_task, edge_type)
            VALUES (?, ?, ?, ?, ?)
            """,
            (edge_id, self.project_id, edge["from_task"], edge["to_task"], edge["edge_type"]),
        )

    def update_dependencies(self, task_id: str, expected_blockers: list[str], blockers: list[str],
                            brain_id: str, reason: str, precondition) -> dict:
        """Replace one unstarted task's hard dependencies, retaining an append-only audit."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            task = self.get_task(task_id)
            if not task:
                raise ConductorError("not_found", f"任务不存在: {task_id}")
            if task["status"] not in {"pending", "ready"} or task["dispatch_claim"] or self.latest_attempt(task_id):
                raise ConductorError("dependency_frozen", "只能调整从未派发且未占位的 pending/ready 任务依赖；保留已有尝试")
            current = sorted(edge["from_task"] for edge in self._edges_unlocked()
                             if edge["to_task"] == task_id and edge["edge_type"] == "blocks")
            if current != expected_blockers:
                raise ConductorError("dependency_conflict", "依赖已变化；重新读取 graph 后使用新的 request_id，不覆盖其他主控更新")
            precondition(current)
            for source in blockers:
                if source == task_id:
                    raise ConductorError("invalid_args", "依赖不能指向自身")
                upstream = self.get_task(source)
                if not upstream:
                    raise ConductorError("not_found", f"任务不存在: {source}")
                if upstream["status"] in {"cancelled", "cancelling"} and source not in current:
                    raise ConductorError("dependency_cancelled", "不能新增已取消或取消中的前置任务")
            self._conn.execute("DELETE FROM task_edges WHERE project_id=? AND to_task=? AND edge_type='blocks'",
                               (self.project_id, task_id))
            for source in blockers:
                self._conn.execute("INSERT INTO task_edges VALUES (?, ?, ?, ?, 'blocks')",
                    (f"e-{source}-{task_id}-blocks", self.project_id, source, task_id))
            cycle = find_cycle([row["task_id"] for row in self._tasks_unlocked()],
                               [(edge["from_task"], edge["to_task"]) for edge in self._edges_unlocked()])
            if cycle:
                raise ConductorError("cycle_detected", "任务依赖形成环: " + " -> ".join(cycle))
            self._promote_ready_unlocked()
            change = {"change_id": uuid.uuid4().hex, "task_id": task_id, "brain_id": brain_id,
                      "before": current, "after": blockers, "reason": reason, "created_at": utcnow(),
                      "status": self.get_task(task_id)["status"]}
            self._conn.execute("INSERT INTO dependency_changes VALUES (?, ?, ?, ?, ?)",
                (change["change_id"], task_id, brain_id, dumps(change), change["created_at"]))
            return change

    def dependency_changes(self) -> list[dict]:
        with self._lock:
            return [json.loads(row[0]) for row in self._conn.execute(
                "SELECT change_json FROM dependency_changes ORDER BY rowid")]

    def promote_ready(self) -> list[str]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                ready = self._promote_ready_unlocked()
                self._conn.commit()
                return ready
            except Exception:
                self._conn.rollback()
                raise

    def _promote_ready_unlocked(self) -> list[str]:
        tasks = self._tasks_unlocked()
        edges = self._edges_unlocked()
        accepted = {task["task_id"] for task in tasks if task["status"] == "accepted"}
        promoted: list[str] = []
        now = utcnow()
        for task in tasks:
            if task["status"] != "pending":
                if task["status"] == "ready":
                    sources = [
                        edge["from_task"]
                        for edge in edges
                        if edge["to_task"] == task["task_id"] and edge["edge_type"] == "blocks"
                    ]
                    if all(source in accepted for source in sources):
                        promoted.append(task["task_id"])
                    else:
                        self._conn.execute("UPDATE tasks SET status='pending', updated_at=? WHERE task_id=?", (now, task["task_id"]))
                continue
            sources = [
                edge["from_task"]
                for edge in edges
                if edge["to_task"] == task["task_id"] and edge["edge_type"] == "blocks"
            ]
            if all(source in accepted for source in sources):
                transition(task["status"], "ready")
                self._conn.execute(
                    "UPDATE tasks SET status='ready', updated_at=? WHERE task_id=?",
                    (now, task["task_id"]),
                )
                promoted.append(task["task_id"])
        return promoted

    @contextmanager
    def configuration_guard(self):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            yield

    def try_claim(self, task_id: str, token: str, single_worker: bool, max_workers: int = 4, *, executor_ref: str = "", request_id: str = "", precondition=None) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if precondition:
                    precondition()
                row = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
                if row is None or row["project_id"] != self.project_id:
                    raise ConductorError("not_found", f"任务不存在: {task_id}")
                if row["status"] != "ready":
                    raise ConductorError("not_ready", f"任务 {task_id} 当前是 {row['status']}，不能派发")
                if row["dispatch_claim"]:
                    raise ConductorError("worker_busy", "任务正在派发")
                busy = self._conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM tasks
                    WHERE project_id=? AND status IN ('dispatched', 'running', 'blocked', 'cancelling')
                    """,
                    (self.project_id,),
                ).fetchone()["c"]
                if busy >= (1 if single_worker else max_workers):
                    raise ConductorError("worker_busy", "执行槽位已满")
                updated = self._conn.execute(
                    """
                    UPDATE tasks SET dispatch_claim=?, status='dispatched', updated_at=?
                    WHERE task_id=? AND status='ready' AND dispatch_claim IS NULL
                    """,
                    (token, utcnow(), task_id),
                )
                if updated.rowcount != 1:
                    raise ConductorError("worker_busy", "任务正在派发")
                latest = self._conn.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
                if not latest or latest["status"] != "queued":
                    seq = (latest["seq"] if latest else 0) + 1
                    self._conn.execute("INSERT INTO attempts(attempt_id, task_id, seq, request_id, executor_ref, prompt_snapshot, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '', 'prepared', ?, ?)",
                                       (f"{task_id}-a{seq}", task_id, seq, request_id, executor_ref or row["executor"], utcnow(), utcnow()))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def release_claim(self, task_id: str, token: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET dispatch_claim=NULL, updated_at=? WHERE task_id=? AND dispatch_claim=?",
                (utcnow(), task_id, token),
            )
            self._conn.commit()

    def next_seq(self, task_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM attempts WHERE task_id=?",
                (task_id,),
            ).fetchone()
        return int(row["seq"]) + 1

    def authorize_retry(self, task_id: str, brain_id: str, additional: int, user_reply: str) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("UPDATE tasks SET infra_retry_limit=infra_retry_limit+?, updated_at=? WHERE task_id=?",
                               (additional, utcnow(), task_id))
            self._conn.execute("INSERT INTO retry_authorizations VALUES (?, ?, ?, ?, ?, ?)",
                               (uuid.uuid4().hex, task_id, brain_id, additional, user_reply, utcnow()))
        task = self.get_task(task_id)
        return {key: task[key] for key in ("task_id", "infra_retry_count", "infra_retry_limit")}

    def retry_authorizations(self, task_id: str) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute("SELECT * FROM retry_authorizations WHERE task_id=? ORDER BY created_at", (task_id,))]

    def authorize_rework(self, task_id: str, brain_id: str, additional: int, user_reply: str, precondition) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            precondition()
            self._conn.execute("UPDATE tasks SET rework_limit=rework_limit+?, updated_at=? WHERE task_id=?",
                               (additional, utcnow(), task_id))
            authorization_id = uuid.uuid4().hex
            self._conn.execute("INSERT INTO rework_authorizations VALUES (?, ?, ?, ?, ?, ?)",
                               (authorization_id, task_id, brain_id, additional, user_reply, utcnow()))
            task = self.get_task(task_id)
            return {"authorization_id": authorization_id, **{key: task[key] for key in ("task_id", "rework_count", "rework_limit")}}

    def rework_authorizations(self, task_id: str) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute("SELECT * FROM rework_authorizations WHERE task_id=? ORDER BY created_at", (task_id,))]

    def append_failure_assessment(self, task_id: str, attempt_id: str, brain_id: str, assessment: dict, precondition) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            precondition()
            task = self.get_task(task_id)
            latest = self.latest_attempt(task_id)
            if task["status"] != "failed" or not latest or latest["attempt_id"] != attempt_id:
                raise ConductorError("assessment_state", "任务或尝试已变化，不能重评估历史执行")
            result = {**assessment, "assessment_id": uuid.uuid4().hex, "task_id": task_id,
                      "attempt_id": attempt_id, "brain_id": brain_id, "created_at": utcnow()}
            self._conn.execute("INSERT INTO failure_assessments VALUES (?, ?, ?, ?, ?, ?)",
                (result["assessment_id"], task_id, attempt_id, brain_id, dumps(result), result["created_at"]))
            return result

    def latest_failure_assessment(self, attempt_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT assessment_json FROM failure_assessments WHERE attempt_id=? ORDER BY rowid DESC LIMIT 1", (attempt_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def enqueue_rework(self, task_id: str, expected_attempt: str, request_id: str, runtime: dict, precondition) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            task, old = self.get_task(task_id), self.latest_attempt(task_id)
            if task["status"] not in {"rework", "failed", "blocked"} or not old or old["attempt_id"] != expected_attempt:
                raise ConductorError("review_state", "任务或尝试已变化，不能重复创建整改")
            precondition()
            if task["rework_count"] >= task["rework_limit"]:
                raise ConductorError("rework_limit", "已达到整改次数上限")
            seq, now = old["seq"] + 1, utcnow()
            attempt_id = f"{task_id}-a{seq}"
            self._conn.execute("UPDATE attempts SET runtime_json=?,status=?,updated_at=? WHERE attempt_id=?",
                (dumps(runtime), "failed" if task["status"] == "blocked" else old["status"], now, expected_attempt))
            self._conn.execute("INSERT INTO attempts(attempt_id,task_id,seq,request_id,executor_ref,prompt_snapshot,status,created_at,updated_at) VALUES (?,?,?,?,?,'','queued',?,?)",
                (attempt_id, task_id, seq, request_id, task["executor"], now, now))
            self._conn.execute("UPDATE tasks SET status='ready',rework_count=rework_count+1,dispatch_claim=NULL,blocked_reason=NULL,updated_at=? WHERE task_id=?", (now, task_id))
            return {"task_id": task_id, "attempt_id": attempt_id, "status": "ready", "rework_count": task["rework_count"]+1}

    def enqueue_infra_retry(self, task_id: str, expected_attempt: str, request_id: str, *, precondition=None) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if precondition:
                precondition()
            task = self.get_task(task_id)
            old = self.latest_attempt(task_id)
            if task["status"] != "failed" or not old or old["attempt_id"] != expected_attempt:
                raise ConductorError("retry_state", "任务或尝试已变化，不能重复创建基础设施重试")
            if task["infra_retry_count"] >= task["infra_retry_limit"]:
                raise ConductorError("infra_retry_limit", "基础设施重试额度已用完；需要用户明确追加授权，不可复用整改额度")
            seq = old["seq"] + 1
            attempt_id = f"{task_id}-a{seq}"
            now = utcnow()
            self._conn.execute("INSERT INTO attempts(attempt_id,task_id,seq,request_id,executor_ref,prompt_snapshot,status,created_at,updated_at) VALUES (?,?,?,?,?,'','queued',?,?)",
                (attempt_id, task_id, seq, request_id, task["executor"], now, now))
            self._conn.execute("UPDATE tasks SET status='ready',infra_retry_count=infra_retry_count+1,dispatch_claim=NULL,blocked_reason=NULL,updated_at=? WHERE task_id=?", (now, task_id))
            return {"task_id": task_id, "attempt_id": attempt_id, "status": "ready", "infra_retry_count": task["infra_retry_count"]+1,
                    "infra_retry_limit": task["infra_retry_limit"], "rework_count": task["rework_count"]}

    def request_cancel(self, task_id: str, precondition) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            task = self.get_task(task_id)
            precondition(task)
            if task["status"] == "accepted":
                raise ConductorError("illegal_transition", "已验收任务不能取消")
            if task["status"] in {"cancelled", "cancelling"}:
                return task
            target = "cancelling" if task["status"] in {"dispatched", "running", "blocked"} else "cancelled"
            transition(task["status"], target)
            now = utcnow()
            self._conn.execute("UPDATE tasks SET status=?,updated_at=? WHERE task_id=?", (target, now, task_id))
            attempt = self.latest_attempt(task_id)
            if target == "cancelled" and attempt and attempt["status"] == "queued":
                runtime = json.loads(attempt["runtime_json"] or "{}")
                runtime.update(dispatch_state="not_delivered", cancelled_before_dispatch=True, drained=True,
                    native_tool_calls=0, pending_approval_ids=[], pending_approvals=[])
                self._conn.execute("UPDATE attempts SET status='cancelled',runtime_json=?,updated_at=? WHERE attempt_id=?",
                    (dumps(runtime), now, attempt["attempt_id"]))
            return self.get_task(task_id)

    def enqueue_resume(self, task_id: str, expected_attempt: str | None, request_id: str, record: dict, *, precondition=None) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if precondition:
                precondition()
            task = self.get_task(task_id)
            old = self.latest_attempt(task_id)
            if not task or task["status"] != "cancelled":
                raise ConductorError("resume_state", "任务已不再是取消状态，不能重复恢复")
            if expected_attempt:
                if not old or old["attempt_id"] != expected_attempt:
                    raise ConductorError("resume_state", "原尝试已变化，不能按该 attempt 恢复")
            elif old:
                raise ConductorError("resume_state", "已有尝试时必须提供 expected_attempt_id")
            now = utcnow()
            attempt_id = None
            if old:
                seq = old["seq"] + 1
                attempt_id = f"{task_id}-a{seq}"
                self._conn.execute("INSERT INTO attempts(attempt_id,task_id,seq,request_id,executor_ref,prompt_snapshot,status,created_at,updated_at) VALUES (?,?,?,?,?,'','queued',?,?)",
                    (attempt_id, task_id, seq, request_id, task["executor"], now, now))
                runtime = {"dispatch_state": "not_delivered", "frozen_execution_options": record["frozen_execution_options"],
                           "resumed_from": old["attempt_id"]}
                self._conn.execute("UPDATE attempts SET runtime_json=? WHERE attempt_id=?", (dumps(runtime), attempt_id))
            transition(task["status"], "ready")
            self._conn.execute("UPDATE tasks SET status='ready', dispatch_claim=NULL, blocked_reason=NULL, updated_at=? WHERE task_id=?", (now, task_id))
            self._promote_ready_unlocked()
            saved = self.get_task(task_id)
            resume_id = uuid.uuid4().hex
            stored = {**record, "resume_id": resume_id, "task_id": task_id, "from_attempt_id": old["attempt_id"] if old else None,
                      "to_attempt_id": attempt_id, "status": saved["status"],
                      "infra_retry_count": saved["infra_retry_count"], "infra_retry_limit": saved["infra_retry_limit"],
                      "rework_count": saved["rework_count"], "rework_limit": saved["rework_limit"]}
            self._conn.execute("INSERT INTO resume_records VALUES (?, ?, ?, ?, ?)",
                               (resume_id, task_id, record["brain_id"], dumps(stored), now))
            return stored

    def resume_records(self, task_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT record_json FROM resume_records WHERE task_id=? ORDER BY created_at", (task_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def latest_attempt(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM attempts WHERE task_id=? ORDER BY seq DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return _row(row)

    def get_attempt(self, attempt_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        return _row(row)

    def list_attempts(self, task_id: str | None = None) -> list[dict]:
        with self._lock:
            if task_id:
                rows = self._conn.execute(
                    "SELECT * FROM attempts WHERE task_id=? ORDER BY seq",
                    (task_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT a.* FROM attempts a
                    JOIN tasks t ON t.task_id=a.task_id
                    WHERE t.project_id=?
                    ORDER BY a.created_at
                    """,
                    (self.project_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def insert_attempt(self, fields: dict) -> dict:
        with self._lock:
            now = utcnow()
            self._conn.execute(
                """
                INSERT INTO attempts(
                  attempt_id, task_id, seq, request_id, executor_ref, prompt_snapshot,
                  agent_name, pane_id, status, dispatch_ref, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fields["attempt_id"],
                    fields["task_id"],
                    fields["seq"],
                    fields.get("request_id"),
                    fields["executor_ref"],
                    fields.get("prompt_snapshot", ""),
                    fields.get("agent_name"),
                    fields.get("pane_id"),
                    fields["status"],
                    fields.get("dispatch_ref"),
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_attempt(fields["attempt_id"])

    def update_attempt(self, attempt_id: str, **fields) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{key}=?" for key in fields)
        values = list(fields.values()) + [utcnow(), attempt_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE attempts SET {assignments}, updated_at=? WHERE attempt_id=?",
                values,
            )
            self._conn.commit()

    def set_task_status(self, task_id: str, new_status: str, **extra) -> dict:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
                if current is None:
                    raise ConductorError("not_found", f"任务不存在: {task_id}")
                transition(current["status"], new_status)
                extra["status"] = new_status
                extra["updated_at"] = utcnow()
                assignments = ", ".join(f"{key}=?" for key in extra)
                values = list(extra.values()) + [task_id]
                self._conn.execute(f"UPDATE tasks SET {assignments} WHERE task_id=?", values)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        task = self.get_task(task_id)
        assert task is not None
        return task

    def commit_running(
        self,
        task_id: str,
        token: str,
        attempt: dict,
    ) -> dict:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
                if current is None or current["dispatch_claim"] != token:
                    raise ConductorError("worker_busy", "派发锁已失效")
                transition(current["status"], "running")
                now = utcnow()
                existing = self._conn.execute(
                    "SELECT attempt_id FROM attempts WHERE attempt_id=?",
                    (attempt["attempt_id"],),
                ).fetchone()
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO attempts(
                          attempt_id, task_id, seq, request_id, executor_ref, prompt_snapshot,
                          agent_name, pane_id, status, dispatch_ref, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)
                        """,
                        (
                            attempt["attempt_id"],
                            task_id,
                            attempt["seq"],
                            attempt.get("request_id"),
                            attempt["executor_ref"],
                            attempt["prompt_snapshot"],
                            attempt.get("agent_name"),
                            attempt.get("pane_id"),
                            attempt.get("dispatch_ref"),
                            now,
                            now,
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE attempts
                        SET status='running', prompt_snapshot=?, agent_name=?, pane_id=?,
                            dispatch_ref=?, executor_ref=?, request_id=?, updated_at=?
                        WHERE attempt_id=?
                        """,
                        (
                            attempt["prompt_snapshot"],
                            attempt.get("agent_name"),
                            attempt.get("pane_id"),
                            attempt.get("dispatch_ref"),
                            attempt["executor_ref"],
                            attempt.get("request_id"),
                            now,
                            attempt["attempt_id"],
                        ),
                    )
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET status='running', dispatch_claim=NULL, blocked_reason=NULL, updated_at=?
                    WHERE task_id=?
                    """,
                    (now, task_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        task = self.get_task(task_id)
        assert task is not None
        return task

    def save_delivery(self, attempt_id: str, delivery: dict) -> str:
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if row is None:
                raise ConductorError("not_found", "attempt 不存在")
            task = self._conn.execute("SELECT status FROM tasks WHERE task_id=?", (row["task_id"],)).fetchone()
            latest = self.latest_attempt(row["task_id"])
            if latest["attempt_id"] != attempt_id or task["status"] not in {"running", "blocked", "dispatched"}:
                raise ConductorError("stale_delivery", "任务已停止或交付不属于当前尝试")
            self._conn.execute("INSERT OR IGNORE INTO deliveries(delivery_id, attempt_id, summary, files_json, diff_stat, command_refs_json, checklist_json, artifacts_json, raw_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("del-"+attempt_id, attempt_id, delivery["summary"], dumps(delivery["files"]), delivery["diff_stat"], dumps(delivery["commands"]), dumps(delivery["checklist"]), dumps(delivery.get("artifacts", [])), dumps(delivery), utcnow()))
            self._conn.execute("UPDATE attempts SET status='completed', updated_at=? WHERE attempt_id=?", (utcnow(), attempt_id))
            self._conn.execute("UPDATE tasks SET status='completed', dispatch_claim=NULL, blocked_reason=NULL, updated_at=? WHERE task_id=?", (utcnow(), row["task_id"]))
        return "del-" + attempt_id

    def get_delivery_by_attempt(self, attempt_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deliveries WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["raw_json"])

    def latest_delivery(self, task_id: str) -> tuple[dict, dict] | None:
        attempt = self.latest_attempt(task_id)
        if attempt is None:
            return None
        delivery = self.get_delivery_by_attempt(attempt["attempt_id"])
        if delivery is None:
            return None
        return attempt, delivery

    def list_task_deliveries(self, task_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT a.attempt_id, a.seq, d.created_at AS received_at, d.raw_json
                   FROM attempts a JOIN deliveries d ON d.attempt_id = a.attempt_id
                   WHERE a.task_id = ? ORDER BY a.seq DESC""", (task_id,),
            ).fetchall()
        return [{"attempt_id": r["attempt_id"], "seq": r["seq"], "received_at": r["received_at"],
                 "delivery": json.loads(r["raw_json"])} for r in rows]

    def latest_delivery_receipt(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT a.task_id, a.attempt_id, a.seq, d.created_at AS received_at,
                          substr(d.summary, 1, 240) AS summary
                   FROM deliveries d JOIN attempts a ON a.attempt_id = d.attempt_id
                   JOIN tasks t ON t.task_id = a.task_id
                   WHERE t.project_id = ?
                   ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1""", (self.project_id,),
            ).fetchone()
        return dict(row) if row else None

    def insert_review(self, fields: dict) -> dict:
        now = utcnow()
        with self._lock, self._conn:
            changed = self._conn.execute("UPDATE tasks SET status='in_review', updated_at=? WHERE task_id=? AND status='completed'", (now, fields["task_id"]))
            if changed.rowcount != 1:
                raise ConductorError("review_state", "任务已不在 completed 状态")
            self._conn.execute("INSERT INTO reviews(review_id, task_id, attempt_id, reviewer_ref, status, findings_json, evidence_json, draft_text, source_snapshot, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '[]', '[]', ?, ?, ?, ?)",
                (fields["review_id"], fields["task_id"], fields["attempt_id"], fields["reviewer_ref"], fields["status"], fields.get("draft_text"), fields["source_snapshot"], now, now))
        return self.get_review(fields["review_id"])

    def get_review(self, review_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM reviews WHERE review_id=?", (review_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["findings"] = json.loads(data.pop("findings_json"))
        data["evidence"] = json.loads(data.pop("evidence_json"))
        return data

    def latest_review(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT review_id FROM reviews WHERE task_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return self.get_review(row["review_id"])

    def list_reviews(self, task_id: str | None = None) -> list[dict]:
        with self._lock:
            if task_id:
                rows = self._conn.execute(
                    "SELECT review_id FROM reviews WHERE task_id=? ORDER BY created_at",
                    (task_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT r.review_id FROM reviews r
                    JOIN tasks t ON t.task_id=r.task_id
                    WHERE t.project_id=?
                    ORDER BY r.created_at
                    """,
                    (self.project_id,),
                ).fetchall()
        return [self.get_review(row["review_id"]) for row in rows]

    def finish_review(self, review_id: str, status: str, findings: list, evidence: list) -> dict:
        with self._lock, self._conn:
            review = self.get_review(review_id)
            if not review or review["status"] != "pending":
                raise ConductorError("review_state", "没有待提交的验收记录")
            target = {"passed": "accepted", "failed": "rework", "stale": "completed"}[status]
            changed = self._conn.execute("UPDATE tasks SET status=?, blocked_reason=NULL, updated_at=? WHERE task_id=? AND status='in_review'", (target, utcnow(), review["task_id"]))
            if changed.rowcount != 1:
                raise ConductorError("review_state", "任务状态已变化")
            self._conn.execute("UPDATE reviews SET status=?, findings_json=?, evidence_json=?, updated_at=? WHERE review_id=? AND status='pending'", (status, dumps(findings), dumps(evidence), utcnow(), review_id))
        return self.get_review(review_id)

    def add_handoff(self, from_brain_id: str, to_brain_id: str, task_id: str | None) -> dict:
        handoff_id = "h-" + uuid.uuid4().hex[:12]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO handoffs(handoff_id, project_id, from_brain_id, to_brain_id, task_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (handoff_id, self.project_id, from_brain_id, to_brain_id, task_id, utcnow()),
            )
            if task_id:
                self._conn.execute("UPDATE tasks SET owner_brain_id=? WHERE task_id=?", (to_brain_id, task_id))
            else:
                self._conn.execute("UPDATE tasks SET owner_brain_id=? WHERE project_id=?", (to_brain_id, self.project_id))
            self._conn.commit()
        return {
            "handoff_id": handoff_id,
            "from_brain_id": from_brain_id,
            "to_brain_id": to_brain_id,
            "task_id": task_id,
        }

    def has_handoff(self, to_brain_id: str, task_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT handoff_id FROM handoffs
                WHERE project_id=? AND to_brain_id=? AND (task_id IS NULL OR task_id=?)
                AND ? = (SELECT owner_brain_id FROM tasks WHERE task_id=?)
                LIMIT 1
                """,
                (self.project_id, to_brain_id, task_id, to_brain_id, task_id),
            ).fetchone()
        return row is not None

    def list_handoffs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM handoffs WHERE project_id=? ORDER BY created_at",
                (self.project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_mirror(self, task_id: str, herdr_status: str, reason: str | None) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runtime_mirrors(task_id, herdr_status, reason, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                  herdr_status=excluded.herdr_status,
                  reason=excluded.reason,
                  updated_at=excluded.updated_at
                """,
                (task_id, herdr_status, reason, utcnow()),
            )
            self._conn.commit()

    def get_mirror(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runtime_mirrors WHERE task_id=?",
                (task_id,),
            ).fetchone()
        return _row(row)

    def set_blocked_reason(self, task_id: str, reason: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET blocked_reason=?, updated_at=? WHERE task_id=?",
                (reason, utcnow(), task_id),
            )
            self._conn.commit()

    def archive_plan(self, plan_revision: str, payload: dict) -> str:
        from conductor.models import payload_hash

        name = f"{plan_revision}-{payload_hash(payload)[:12]}.json"
        path = self.root / "plans" / name
        path.write_text(dumps(payload), encoding="utf-8")
        return str(path)
