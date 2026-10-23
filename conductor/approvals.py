"""Durable, single-action approval broker shared by desktop, plugin and parent MCP.

This is a same-user application boundary, not an OS authorization boundary.
Only the native Harness can apply a decision and commit its native audit event.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from contextlib import contextmanager

from conductor.errors import ConductorError
from conductor.models import check_id, dumps, payload_hash

ACTIVE = {"dispatched", "running", "blocked"}
OUTCOMES = {"allowed-once", "rejected", "cancelled", "unavailable"}


class ApprovalBroker:
    def __init__(self, gateway):
        self.gateway = gateway
        self.ledger = gateway.ledger
        with self.ledger._lock, self.ledger._conn:
            self.ledger._conn.execute("""CREATE TABLE IF NOT EXISTS approval_requests (
                approval_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
                request_json TEXT NOT NULL, fingerprint TEXT NOT NULL,
                parent_brain_id TEXT NOT NULL, parent_json TEXT NOT NULL,
                status TEXT NOT NULL, expires_at REAL NOT NULL,
                decision_json TEXT, native_json TEXT, created_at REAL NOT NULL)""")

    @contextmanager
    def _transaction(self):
        with self.ledger._lock:
            self.ledger._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.ledger._conn.commit()
            except Exception:
                self.ledger._conn.rollback()
                raise

    def _binding(self, task_id, attempt_id, native_session_id, native_approval_id=None):
        task = self.gateway._require_task(task_id)
        attempt = self.ledger.latest_attempt(task_id)
        if not attempt or attempt["attempt_id"] != attempt_id or task["status"] not in ACTIVE:
            raise ConductorError("approval_stale", "任务或尝试已结束/已被替换")
        if attempt["executor_ref"] != "dsh:desktop":
            raise ConductorError("approval_binding", "当前审批协议只接受 DSH Desktop")
        runtime = json.loads(attempt.get("runtime_json") or "{}")
        adapter = self.gateway.registry.executor_for("dsh:desktop")
        if not adapter.availability()["available"]:
            raise ConductorError("approval_stale", "原生 DSH 已离线，不能复用历史允许")
        try:
            state = json.loads((adapter.root / (attempt_id + ".state.json")).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ConductorError("approval_binding", "原生执行状态尚未发布")
        if state.get("attempt_id") != attempt_id or state.get("status") not in {"working", "blocked"}:
            raise ConductorError("approval_stale", "原生执行已结束或未知")
        native = state.get("native_session_id")
        if not native or native != native_session_id:
            raise ConductorError("approval_binding", "原生会话尚未确认或与执行尝试不符")
        if native_approval_id and native_approval_id not in state.get("pending_approval_ids", []):
            raise ConductorError("approval_binding", "原生审批事件尚未发布或已经结束")
        return task, runtime

    def submit(self, request):
        required = {"version", "approval_id", "task_id", "attempt_id", "native_session_id", "native_approval_id",
                    "tool_name", "call_id", "reason", "action", "expires_at"}
        if not isinstance(request, dict) or set(request) != required or type(request["version"]) is not int or request["version"] != 1:
            raise ConductorError("invalid_args", "approval v1 字段不完整或含未知字段")
        for key in required - {"version", "action", "expires_at"}:
            if not isinstance(request[key], str) or not request[key] or len(request[key]) > 8192:
                raise ConductorError("invalid_args", f"审批字段无效: {key}")
        for key in ("approval_id", "task_id", "attempt_id"):
            check_id(request[key], key)
        try:
            json.dumps(request, allow_nan=False)
        except (TypeError, ValueError):
            raise ConductorError("invalid_args", "审批必须是有效的有限值 JSON")
        if not isinstance(request["action"], dict) or not request["action"] or len(dumps(request).encode()) > 65536:
            raise ConductorError("invalid_args", "action 必须是非空对象；请求不超过 64 KiB")
        expiry = request["expires_at"]
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not time.time() < expiry <= time.time() + 900:
            raise ConductorError("approval_expired", "审批有效期须为未来 15 分钟以内")
        fingerprint = payload_hash(request)
        with self._transaction():
            task, runtime = self._binding(request["task_id"], request["attempt_id"], request["native_session_id"], request["native_approval_id"])
            cwd = request["action"].get("cwd")
            if not isinstance(cwd, str) or not Path(cwd).is_absolute() or os.path.normcase(str(Path(cwd).resolve())) != os.path.normcase(str(Path(runtime.get("cwd", "")).resolve())):
                raise ConductorError("approval_binding", "审批动作目录必须匹配原生执行工作区")
            parent = next((b for b in self.ledger.list_brains() if b["brain_id"] == task["owner_brain_id"]), None)
            if not parent:
                raise ConductorError("approval_binding", "任务主控聊天未注册")
            old = self.ledger._conn.execute("SELECT * FROM approval_requests WHERE approval_id=?", (request["approval_id"],)).fetchone()
            if old and old["fingerprint"] != fingerprint:
                raise ConductorError("approval_conflict", "相同 ID 不能修改动作或绑定")
            if not old:
                same = self.ledger._conn.execute("""SELECT approval_id FROM approval_requests
                    WHERE json_extract(request_json,'$.native_session_id')=? AND json_extract(request_json,'$.native_approval_id')=?""",
                    (request["native_session_id"], request["native_approval_id"])).fetchone()
                if same:
                    raise ConductorError("approval_conflict", "同一原生审批不能使用不同桥接 ID 重复提交")
                self.ledger._conn.execute("""INSERT INTO approval_requests VALUES (?,?,?,?,?,?,?,'pending',?,NULL,NULL,?)""",
                    (request["approval_id"], request["task_id"], request["attempt_id"], dumps(request), fingerprint,
                     parent["brain_id"], dumps({k: parent[k] for k in ("host", "session_id", "owner", "brain_id")}), expiry, time.time()))
        return self.get(request["approval_id"])

    def context(self, native_session_id):
        """Resolve a native child without asking plugins to open the business database."""
        for task in self.ledger.list_tasks():
            attempt = self.ledger.latest_attempt(task["task_id"])
            if task["status"] not in ACTIVE or not attempt or attempt["executor_ref"] != "dsh:desktop":
                continue
            try:
                _, runtime = self._binding(task["task_id"], attempt["attempt_id"], native_session_id)
            except ConductorError:
                continue
            parent = next((b for b in self.ledger.list_brains() if b["brain_id"] == task["owner_brain_id"]), {})
            return {"version": 1, "project_id": self.gateway.context.project_id,
                "task_id": task["task_id"], "attempt_id": attempt["attempt_id"],
                "native_session_id": native_session_id, "cwd": runtime.get("cwd"),
                "parent": {k: parent.get(k) for k in ("host", "session_id", "owner", "brain_id")}}
        raise ConductorError("approval_binding", "未找到该原生会话对应的活跃执行尝试")

    def _expire(self):
        with self._transaction():
            rows = self.ledger._conn.execute("SELECT * FROM approval_requests WHERE status IN ('pending','decided')").fetchall()
            for row in rows:
                state = "expired" if row["expires_at"] <= time.time() else None
                if not state:
                    req = json.loads(row["request_json"])
                    try:
                        task, _ = self._binding(row["task_id"], row["attempt_id"], req["native_session_id"],
                            req["native_approval_id"] if row["status"] == "pending" else None)
                        if task["owner_brain_id"] != row["parent_brain_id"]:
                            state = "cancelled"
                    except ConductorError:
                        state = "cancelled"
                if state:
                    self.ledger._conn.execute("UPDATE approval_requests SET status=? WHERE approval_id=?", (state, row["approval_id"]))

    @staticmethod
    def _public(row):
        return {**json.loads(row["request_json"]), "fingerprint": row["fingerprint"], "status": row["status"],
                "parent": json.loads(row["parent_json"]),
                "decision": json.loads(row["decision_json"]) if row["decision_json"] else None,
                "native_ack": json.loads(row["native_json"]) if row["native_json"] else None}

    def list(self, *, parent_brain_id=None):
        self._expire()
        with self.ledger._lock:
            where = "WHERE parent_brain_id=?" if parent_brain_id else ""
            rows = self.ledger._conn.execute(f"""SELECT * FROM approval_requests {where}
                ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'decided' THEN 1 ELSE 2 END, created_at DESC LIMIT 200""",
                (parent_brain_id,) if parent_brain_id else ()).fetchall()
        return [self._public(r) for r in rows]

    def get(self, approval_id):
        self._expire()
        with self.ledger._lock:
            row = self.ledger._conn.execute("SELECT * FROM approval_requests WHERE approval_id=?", (approval_id,)).fetchone()
        if not row:
            raise ConductorError("not_found", "审批不存在")
        return self._public(row)

    def decide(self, approval_id, fingerprint, outcome, *, actor, parent_brain_id=None):
        if outcome not in {"allowed-once", "rejected"}:
            raise ConductorError("invalid_args", "人工决定只允许 allowed-once / rejected")
        self._expire()
        with self._transaction():
            row = self.ledger._conn.execute("SELECT * FROM approval_requests WHERE approval_id=?", (approval_id,)).fetchone()
            if not row or row["fingerprint"] != fingerprint:
                raise ConductorError("approval_conflict", "审批不存在或动作指纹已变化")
            if parent_brain_id and row["parent_brain_id"] != parent_brain_id:
                raise ConductorError("not_owner", "只能回复当前主控聊天的审批")
            previous = json.loads(row["decision_json"]) if row["decision_json"] else None
            if row["status"] in {"decided", "resolved"} and previous and previous["outcome"] == outcome:
                return self._public(row)
            if row["status"] != "pending":
                raise ConductorError("approval_stale", "审批已决定、取消或过期")
            request = json.loads(row["request_json"])
            task, _ = self._binding(row["task_id"], row["attempt_id"], request["native_session_id"], request["native_approval_id"])
            if task["owner_brain_id"] != row["parent_brain_id"] or row["expires_at"] <= time.time():
                raise ConductorError("approval_stale", "主控已切换或审批已过期")
            decision = {"outcome": outcome, "actor": actor, "at": time.time()}
            changed = self.ledger._conn.execute("UPDATE approval_requests SET status='decided', decision_json=? WHERE approval_id=? AND status='pending'",
                (dumps(decision), approval_id)).rowcount
            if not changed:
                raise ConductorError("approval_conflict", "其他入口已决定，请刷新")
        return self.get(approval_id)

    def acknowledge(self, approval_id, fingerprint, outcome):
        if outcome not in OUTCOMES:
            raise ConductorError("invalid_args", "原生 outcome 无效")
        item = self.get(approval_id)
        if item["fingerprint"] != fingerprint:
            raise ConductorError("approval_conflict", "动作指纹不匹配")
        if item["status"] == "resolved":
            if item["native_ack"]["outcome"] != outcome:
                raise ConductorError("approval_conflict", "原生回执不可改写")
            return item
        if outcome == "allowed-once" and (item["status"] != "decided" or item["decision"]["outcome"] != outcome):
            raise ConductorError("approval_conflict", "没有有效的单次允许决定")
        if outcome == "rejected" and item["decision"] and item["decision"]["outcome"] != outcome:
            raise ConductorError("approval_conflict", "原生回执与决定不符")
        with self._transaction():
            changed = self.ledger._conn.execute("""UPDATE approval_requests SET status='resolved', native_json=?
                WHERE approval_id=? AND status=? AND native_json IS NULL""",
                (dumps({"outcome": outcome, "at": time.time()}), approval_id, item["status"])).rowcount
            if not changed:
                raise ConductorError("approval_conflict", "审批状态已变化，请重新读取回执")
        return self.get(approval_id)
