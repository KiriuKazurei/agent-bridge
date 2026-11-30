"""Local bridge control plane for the DSH Conductor plugin (`/api/bridge/v1/*`).

`plugins/conductor-dsh/src/control.js` is the client half of this protocol; this
module is the server half that did not exist yet, so the plugin had to report
`control_unavailable` forever.

Rules the tests pin down:

* a connection is online only while its last observed contact is inside the
  stale window — a discovery file or a leftover snapshot is not liveness;
* an event batch is acknowledged only after its contiguous sequence has been
  written down;
* a failed call always uses the shared control error envelope, never 200.

Snapshots stay in memory: they are re-published by the plugin on every
heartbeat, and persisting a 1 MiB catalog four times a second would be waste.
Everything that must survive a restart (connections, acked sequences, commands,
receipts, operations) is persisted atomically under `.conductor/bridge/`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from conductor import __version__

PROTOCOL = "conductor-dsh-control"
CONTROL_VERSION = 1
API_VERSION = "bridge-control/1"

HEARTBEAT_SECONDS = 2.0
STALE_AFTER_SECONDS = 10.0
MAX_BODY_BYTES = 64 * 1024
MAX_SNAPSHOT_BYTES = 1024 * 1024
MAX_EVENTS = 100
MAX_COMMAND_WAIT = 20.0
DISCOVERY_TTL_SECONDS = 24 * 60 * 60

# Capabilities this server can actually honour. `approvals.v1` is deliberately
# absent: approval bridging still runs on the legacy approval v1 channel, and
# accepting a capability we do not implement would be a lie.
SUPPORTED_CAPABILITIES = (
    "sessions.v1",
    "models.v1",
    "execution.mailbox.v1",
    "mcp.lifecycle.v1",
    "control.v1",
)
OPERATION_TYPES = (
    "catalog.refresh",
    "mcp.status",
    "mcp.ensure",
    "mcp.refresh_tools",
    "mcp.reconnect",
    "mcp.stop",
    "runtime.restart",
    "plugin.prepare_reload",
)
OPERATION_CAPABILITIES = {
    "catalog.refresh": "models.v1",
    "mcp.ensure": "mcp.lifecycle.v1",
    "mcp.refresh_tools": "mcp.lifecycle.v1",
    "mcp.reconnect": "mcp.lifecycle.v1",
    "mcp.stop": "mcp.lifecycle.v1",
    "runtime.restart": "mcp.lifecycle.v1",
}
RECEIPT_STATUSES = ("received", "running", "succeeded", "failed", "unknown")
# Older plugin builds sent their operation-ledger words verbatim. Normalizing
# them at the server boundary keeps those installations dockable while the
# wire contract and every stored/echoed receipt stay in the canonical
# vocabulary. `accepted` means "persisted, not finished" — exactly `received`.
RECEIPT_ALIASES = {"accepted": "received", "completed": "succeeded",
                   "blocked": "failed", "cancelled": "failed"}
_OPERATION_STATUS = {"received": "accepted", "running": "running", "succeeded": "succeeded",
                     "failed": "failed", "unknown": "unknown"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


class BridgeRejection(Exception):
    """A refusal that already knows its HTTP status and control error code."""

    def __init__(self, status: int, code: str, message: str, *, details=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.retryable = retryable


def failure(status: int, code: str, message: str, *, request_id=None, details=None, retryable=False):
    return status, {"ok": False, "request_id": request_id, "error": {
        "code": code, "message": message, "source": "conductor",
        "retryable": bool(retryable), "retry_at": None, "details": details}}


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _now_seconds(clock=time.time) -> float:
    return float(clock())


class BridgeControl:
    """Server state for one Conductor project."""

    def __init__(self, gateway, *, plugin_token: str | None = None, clock=time.time,
                 instance_id: str | None = None):
        self.gateway = gateway
        self.project_id = gateway.ledger.project_id
        self.root = gateway.ledger.root / "bridge"
        self.state_path = self.root / "state.json"
        self.discovery_path = gateway.ledger.root / "bridge-control.json"
        self.instance_id = instance_id or f"control-{uuid.uuid4().hex[:16]}"
        self.plugin_token = plugin_token
        self.clock = clock
        self.started_at = _now_seconds(clock)
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._snapshots: dict[str, dict[str, dict]] = {}
        self._state = self._load()

    # ------------------------------------------------------------------ state
    def _empty_state(self) -> dict:
        return {"version": 1, "connections": {}, "instances": {}, "commands": [],
                "receipts": {}, "operations": {}, "requests": {}, "next_command_seq": 0}

    def _load(self) -> dict:
        state = self._empty_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return state
        for key, default in state.items():
            value = raw.get(key)
            if isinstance(value, type(default)):
                state[key] = value
        return state

    def _persist(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.state_path.with_name(f"{self.state_path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(self._state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(temp, self.state_path)

    # --------------------------------------------------------------- discovery
    def publish_discovery(self, base_url: str, *, ttl_seconds: int = DISCOVERY_TTL_SECONDS, now=None) -> dict:
        """Publish the plugin-scoped discovery file. Never clobbers a live instance."""
        now = _now_seconds(self.clock) if now is None else now
        if not self.plugin_token:
            return {"published": False, "reason": "no_plugin_token"}
        if self.discovery_path.exists():
            try:
                previous = json.loads(self.discovery_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = {}
            if (isinstance(previous, dict) and previous.get("instance_id") != self.instance_id
                    and _process_running(previous.get("pid"))):
                return {"published": False, "reason": "live_instance",
                        "instance_id": previous.get("instance_id")}
        descriptor = {"version": 1, "instance_id": self.instance_id, "pid": os.getpid(),
                      "base_url": base_url, "api_version": API_VERSION, "project_id": self.project_id,
                      "plugin_token": self.plugin_token, "expires_at": now + ttl_seconds}
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.discovery_path.with_name(f"{self.discovery_path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(descriptor, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.discovery_path)
        return {"published": True, "path": str(self.discovery_path), "expires_at": descriptor["expires_at"]}

    def remove_discovery(self) -> bool:
        try:
            current = json.loads(self.discovery_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(current, dict) or current.get("instance_id") != self.instance_id:
            return False
        try:
            self.discovery_path.unlink()
            return True
        except OSError:
            return False

    # ------------------------------------------------------------- HTTP: read
    def body_limit(self, path: str) -> int:
        if path.endswith("/snapshots") or path.endswith("/events/batch"):
            return MAX_SNAPSHOT_BYTES
        return MAX_BODY_BYTES

    def handle_get(self, path: str, query: dict, role: str | None):
        if role is None:
            return failure(401, "unauthorized", "缺少有效令牌")
        now = _now_seconds(self.clock)
        try:
            if path == "/api/bridge/v1/commands":
                if role != "plugin":
                    return failure(403, "unauthorized", "只有插件令牌可以拉取命令")
                return self._commands(query, now)
            if path == "/api/bridge/v1/health":
                return 200, self._health(now)
            if path == "/api/bridge/v1/models":
                return 200, self._models(now)
            if path == "/api/bridge/v1/sessions":
                return 200, self._sessions(now)
            if path == "/api/bridge/v1/mcp":
                return 200, self._mcp(now)
            if path.startswith("/api/bridge/v1/operations/"):
                operation_id = path[len("/api/bridge/v1/operations/"):]
                return self._operation_get(operation_id)
            return None
        except BridgeRejection as exc:
            return failure(exc.status, exc.code, exc.message, details=exc.details, retryable=exc.retryable)

    # ------------------------------------------------------------ HTTP: write
    def handle_post(self, path: str, raw: bytes, role: str | None):
        if role is None:
            return failure(401, "unauthorized", "缺少有效令牌")
        try:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeError, ValueError):
                raise BridgeRejection(400, "invalid_args", "请求体必须是 JSON 对象")
            if not isinstance(body, dict):
                raise BridgeRejection(400, "invalid_args", "请求体必须是 JSON 对象")
            now = _now_seconds(self.clock)
            if path == "/api/bridge/v1/register":
                self._require_role(role, "plugin")
                return self._register(body, now)
            if path == "/api/bridge/v1/snapshots":
                self._require_role(role, "plugin")
                return self._snapshot(body, now)
            if path == "/api/bridge/v1/events/batch":
                self._require_role(role, "plugin")
                return self._events(body, now)
            match = re.fullmatch(r"/api/bridge/v1/commands/([^/]+)/result", path)
            if match:
                self._require_role(role, "plugin")
                return self._command_result(body, match.group(1), now)
            if path == "/api/bridge/v1/operations":
                self._require_role(role, "human")
                return self._operation_request(body, now)
            if path == "/api/bridge/v1/routes":
                self._require_role(role, "human")
                return self._routes(body, now)
            return None
        except BridgeRejection as exc:
            return failure(exc.status, exc.code, exc.message, details=exc.details, retryable=exc.retryable)

    def _require_role(self, role: str, expected: str) -> None:
        if role != expected:
            raise BridgeRejection(403, "not_owner",
                                  "插件令牌只能注册、上报、拉取命令与回执；管理动作需要人工令牌")

    # ------------------------------------------------------------- envelopes
    def _envelope(self, body: dict, expected: set[str]) -> None:
        if body.get("protocol") != PROTOCOL:
            raise BridgeRejection(422, "unsupported_version", f"协议必须是 {PROTOCOL}")
        if body.get("version") != CONTROL_VERSION:
            raise BridgeRejection(422, "unsupported_version", f"只接受控制协议版本 {CONTROL_VERSION}")
        if body.get("project_id") != self.project_id:
            raise BridgeRejection(403, "not_owner", "project_id 与服务绑定项目不一致")
        for field in ("message_id", "plugin_instance_id"):
            if not isinstance(body.get(field), str) or not body[field]:
                raise BridgeRejection(400, "invalid_args", f"信封缺少 {field}")
        if body.get("type") not in expected:
            raise BridgeRejection(400, "invalid_args",
                                  f"type 必须是 {'/'.join(sorted(expected))}")
        if not isinstance(body.get("payload"), dict):
            raise BridgeRejection(400, "invalid_args", "payload 必须是对象")

    def _connection(self, body: dict, now: float) -> dict:
        instance = body.get("plugin_instance_id")
        connection_id = body.get("connection_id")
        conn = self._state["connections"].get(connection_id) if isinstance(connection_id, str) else None
        if conn is None:
            record = self._state["instances"].get(instance) if isinstance(instance, str) else None
            if isinstance(record, dict):
                conn = self._state["connections"].get(record.get("connection_id"))
        if conn is None:
            raise BridgeRejection(403, "not_owner", "该插件实例尚未注册控制面连接")
        if conn.get("plugin_instance_id") != instance:
            raise BridgeRejection(403, "not_owner", "连接不属于该插件实例")
        return conn

    # -------------------------------------------------------------- register
    def _register(self, body: dict, now: float):
        self._envelope(body, {"register"})
        payload = body["payload"]
        supported = payload.get("supported_versions")
        if not isinstance(supported, list) or CONTROL_VERSION not in supported:
            raise BridgeRejection(422, "unsupported_version", "插件没有声明可用的控制协议版本")
        profile_id = body.get("profile_id")
        if not isinstance(profile_id, str) or not profile_id:
            raise BridgeRejection(400, "invalid_args", "register 缺少 profile_id")
        mode = payload.get("mode")
        if mode not in {"executor", "controller", "hybrid"}:
            raise BridgeRejection(400, "invalid_args", "mode 必须是 executor/controller/hybrid")
        project_path = payload.get("project_path")
        if isinstance(project_path, str) and project_path:
            if os.path.normcase(str(Path(project_path).resolve())) != os.path.normcase(str(self.gateway.context.project_path)):
                raise BridgeRejection(403, "not_owner", "project_path 与绑定项目不一致")
        instance = body["plugin_instance_id"]
        capabilities = payload.get("capabilities", [])
        if not isinstance(capabilities, list) or any(not isinstance(item, str) for item in capabilities):
            raise BridgeRejection(400, "invalid_args", "capabilities 必须是字符串数组")
        accepted = [name for name in SUPPORTED_CAPABILITIES if name in capabilities]
        if "control.v1" not in accepted:
            accepted.append("control.v1")
        with self._changed:
            record = self._state["instances"].get(instance)
            if isinstance(record, dict):
                existing = self._state["connections"].get(record.get("connection_id"))
                if isinstance(existing, dict):
                    if existing.get("profile_id") != profile_id:
                        raise BridgeRejection(403, "not_owner", "已注册实例不能更换 profile_id")
                    # Refresh live capabilities while retaining durable command/event identity.
                    existing.update(accepted_capabilities=accepted, mode=mode,
                                    plugin=payload.get("plugin"), dsh=payload.get("dsh"),
                                    owner=payload.get("owner"))
                    existing["last_seen"] = now
                    existing["last_seen_source"] = "register"
                    self._persist()
                    self._changed.notify_all()
                    return 200, self._register_response(existing, now)
            connection_id = "connection-" + hashlib.sha256(
                f"{self.project_id}|{profile_id}|{instance}".encode("utf-8")).hexdigest()[:16]
            connection = {
                "connection_id": connection_id, "project_id": self.project_id,
                "profile_id": profile_id, "plugin_instance_id": instance,
                "accepted_version": CONTROL_VERSION, "accepted_capabilities": accepted,
                "mode": mode, "plugin": payload.get("plugin"), "dsh": payload.get("dsh"),
                "owner": payload.get("owner"), "registered_at": now,
                "last_seen": now, "last_seen_source": "register",
                "last_heartbeat_at": None, "heartbeat": None, "events": {},
            }
            self._state["connections"][connection_id] = connection
            self._state["instances"][instance] = {
                "connection_id": connection_id, "acked_seq": 0, "seen": {}}
            self._persist()
            self._changed.notify_all()
        return 200, self._register_response(connection, now)

    def _register_response(self, connection: dict, now: float) -> dict:
        return {"ok": True, "connection_id": connection["connection_id"],
                "accepted_version": CONTROL_VERSION,
                "accepted_capabilities": list(connection["accepted_capabilities"]),
                "heartbeat_seconds": HEARTBEAT_SECONDS, "stale_after_seconds": STALE_AFTER_SECONDS,
                "server_instance_id": self.instance_id, "protocol": PROTOCOL,
                "api_version": API_VERSION, "project_id": self.project_id,
                "registered_at": connection["registered_at"]}

    # -------------------------------------------------------------- snapshots
    def _snapshot(self, body: dict, now: float):
        self._envelope(body, {"sessions.snapshot", "catalog.snapshot"})
        connection = self._connection(body, now)
        kind = body["type"]
        payload = body["payload"]
        revision_key = "revision" if kind == "sessions.snapshot" else "catalog_revision"
        revision = payload.get(revision_key)
        if not isinstance(revision, str) or not revision:
            raise BridgeRejection(400, "invalid_args", f"{kind} 缺少 {revision_key}")
        size = len(_canonical(payload).encode("utf-8"))
        if size > MAX_SNAPSHOT_BYTES:
            raise BridgeRejection(413, "invalid_args", f"{kind} 超过 {MAX_SNAPSHOT_BYTES} 字节",
                                  details={"bytes": size, "limit": MAX_SNAPSHOT_BYTES})
        with self._changed:
            self._snapshots.setdefault(connection["connection_id"], {})[kind] = {
                "revision": revision, "stored_at": now, "payload": payload, "bytes": size}
            connection["last_seen"] = now
            connection["last_seen_source"] = kind
            self._changed.notify_all()
        return 200, {"ok": True, "connection_id": connection["connection_id"], "type": kind,
                     "revision": revision, "bytes": size, "stored_at": now}

    # ----------------------------------------------------------------- events
    def _events(self, body: dict, now: float):
        self._envelope(body, {"events.batch"})
        connection = self._connection(body, now)
        events = body["payload"].get("events")
        if not isinstance(events, list) or not events or len(events) > MAX_EVENTS:
            raise BridgeRejection(400, "invalid_args", f"events 必须是 1..{MAX_EVENTS} 项的数组")
        instance = body["plugin_instance_id"]
        with self._changed:
            # Validate and apply to staged facts. A rejected later event must not
            # leak earlier facts into views or a subsequent unrelated persist.
            previous_connection = self._state["connections"][connection["connection_id"]]
            previous_record = self._state["instances"][instance]
            connection = copy.deepcopy(previous_connection)
            record = copy.deepcopy(previous_record)
            acked = int(record.get("acked_seq") or 0)
            seen = record.setdefault("seen", {})
            gap_from = None
            accepted = 0
            for item in events:
                if not isinstance(item, dict):
                    raise BridgeRejection(400, "invalid_args", "事件必须是对象")
                seq = item.get("seq")
                if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                    raise BridgeRejection(400, "invalid_args", "事件 seq 必须是正整数")
                for field in ("event_id", "type"):
                    if not isinstance(item.get(field), str) or not item[field]:
                        raise BridgeRejection(400, "invalid_args", f"事件缺少 {field}")
                if not isinstance(item.get("data"), dict):
                    raise BridgeRejection(400, "invalid_args", "事件 data 必须是对象")
                digest = _digest({key: item.get(key) for key in
                                  ("seq", "event_id", "occurred_at", "type", "entity", "data")})
                if seq <= acked:
                    if seen.get(str(seq)) != digest:
                        raise BridgeRejection(409, "event_conflict",
                                              f"事件 {seq} 与已接收内容冲突", details={"seq": seq})
                    continue
                if seq != acked + 1:
                    gap_from = acked + 1
                    break
                seen[str(seq)] = digest
                acked = seq
                accepted += 1
                self._apply_event(connection, item, now)
            record["acked_seq"] = acked
            for key in [key for key in seen if int(key) <= acked - 256]:
                seen.pop(key, None)
            connection["last_seen"] = now
            connection["last_seen_source"] = "events.batch"
            # Persist before acknowledging: an ack the server cannot prove after a
            # restart would let the plugin drop an event it never delivered.
            self._state["connections"][connection["connection_id"]] = connection
            self._state["instances"][instance] = record
            try:
                self._persist()
            except OSError:
                self._state["connections"][connection["connection_id"]] = previous_connection
                self._state["instances"][instance] = previous_record
                raise
            self._changed.notify_all()
        response = {"ok": True, "ack_seq": acked, "received": accepted}
        if gap_from is not None:
            response["gap_from"] = gap_from
        return 200, response

    def _apply_event(self, connection: dict, item: dict, now: float) -> None:
        kind = item["type"]
        data = item["data"]
        if kind == "plugin.heartbeat":
            connection["last_heartbeat_at"] = now
            connection["heartbeat"] = {key: data.get(key) for key in
                                       ("owner", "active_attempts", "pending_approvals", "catalog_revision")}
        summary = {}
        for key in ("state", "server_name", "tool_count", "tools_revision", "connection_key",
                    "pending_approvals", "owner", "active_attempts", "catalog_revision"):
            if key in data and isinstance(data[key], (str, int, float, bool, list)) \
                    and len(json.dumps(data[key], ensure_ascii=False)) <= 512:
                summary[key] = data[key]
        events = connection.setdefault("events", {})
        events[kind] = {"at": now, "entity": item.get("entity"), "data": summary}
        if len(events) > 12:
            oldest = sorted(events.items(), key=lambda pair: pair[1].get("at") or 0)[0][0]
            events.pop(oldest, None)

    # --------------------------------------------------------------- commands
    def _commands(self, query: dict, now: float):
        connection_id = (query.get("connection_id") or [""])[0]
        try:
            after = int((query.get("after_seq") or ["0"])[0] or 0)
            wait = float((query.get("wait_seconds") or ["0"])[0] or 0)
        except (TypeError, ValueError):
            raise BridgeRejection(400, "invalid_args", "after_seq/wait_seconds 必须是数字")
        wait = min(max(wait, 0.0), MAX_COMMAND_WAIT)
        deadline = time.monotonic() + wait
        with self._changed:
            connection = self._state["connections"].get(connection_id)
            if connection is None:
                raise BridgeRejection(404, "plugin_offline", "该 connection_id 未注册")
            connection["last_seen"] = now
            connection["last_seen_source"] = "commands"
            while True:
                rows = [command for command in self._state["commands"]
                        if command.get("connection_id") == connection_id
                        and int(command.get("command_seq") or 0) > after
                        and command.get("status") == "queued"]
                rows.sort(key=lambda item: item["command_seq"])
                if rows or time.monotonic() >= deadline:
                    break
                self._changed.wait(min(0.5, max(0.0, deadline - time.monotonic())))
            # A long poll is liveness too: stamp the time the request finished,
            # not the time it arrived, or a 20 s poll would look 20 s stale.
            connection["last_seen"] = _now_seconds(self.clock)
            connection["last_seen_source"] = "commands"
            self._persist()
        cursor = rows[-1]["command_seq"] if rows else after
        return 200, {"ok": True, "commands": [self._public_command(item) for item in rows], "cursor": cursor}

    @staticmethod
    def _public_command(command: dict) -> dict:
        public = {key: command.get(key) for key in
                  ("command_id", "command_seq", "operation_id", "type", "target", "parameters",
                   "created_at", "expires_at")}
        # Optional CAS field: emit only a real revision. `null` and absence are
        # the same "not specified" and must not become a null placeholder the
        # plugin's validator has to guess about.
        if isinstance(command.get("expected_revision"), str):
            public["expected_revision"] = command["expected_revision"]
        return public

    def _command_result(self, body: dict, command_id: str, now: float):
        self._envelope(body, {"command.result"})
        connection = self._connection(body, now)
        payload = body["payload"]
        if payload.get("command_id") != command_id:
            raise BridgeRejection(400, "invalid_args", "payload.command_id 与路径不一致")
        reported_status = payload.get("status")
        status = RECEIPT_ALIASES.get(reported_status, reported_status)
        if status not in RECEIPT_STATUSES:
            raise BridgeRejection(400, "invalid_args", f"status 必须是 {'/'.join(RECEIPT_STATUSES)}")
        # Normalize before hashing: a retry that switches between a legacy word
        # and the canonical one is the same logical receipt, not a conflict.
        normalized = {**payload, "status": status}
        digest = _digest(normalized)
        with self._changed:
            existing = self._state["receipts"].get(command_id)
            if isinstance(existing, dict):
                if existing.get("hash") != digest:
                    raise BridgeRejection(409, "revision_conflict",
                                          "同一 command_id 已用不同内容回执", details={"command_id": command_id})
                return 200, existing["response"]
            command = next((item for item in self._state["commands"]
                            if item.get("command_id") == command_id), None)
            if command is None:
                raise BridgeRejection(409, "operation_unknown", "没有这条命令", details={"command_id": command_id})
            if command.get("connection_id") != connection["connection_id"]:
                raise BridgeRejection(403, "not_owner", "命令不属于该连接")
            operation_id = payload.get("operation_id")
            if operation_id is not None and operation_id != command.get("operation_id"):
                raise BridgeRejection(400, "invalid_args", "payload.operation_id 与命令不一致",
                                      details={"command_id": command_id})
            response = {"ok": True, "command_id": command_id, "status": status,
                        "operation_id": command.get("operation_id"), "recorded_at": now}
            self._state["receipts"][command_id] = {"hash": digest, "response": response}
            command["status"] = status
            command["receipt"] = {"status": status, "observed_revision": payload.get("observed_revision"),
                                  "result": payload.get("result"), "error": payload.get("error"),
                                  "recorded_at": now}
            operation = self._state["operations"].get(command.get("operation_id"))
            if isinstance(operation, dict):
                operation["status"] = _OPERATION_STATUS.get(status, operation.get("status"))
                operation["updated_at"] = now
                operation["result"] = payload.get("result")
                operation["error"] = payload.get("error")
                operation["observed_revision"] = payload.get("observed_revision")
            connection["last_seen"] = now
            connection["last_seen_source"] = "command.result"
            self._trim()
            self._persist()
            self._changed.notify_all()
        return 200, response

    # ------------------------------------------------------------- operations
    def _operation_request(self, body: dict, now: float):
        self._envelope(body, {"operation.request"})
        request = body["payload"]
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
            raise BridgeRejection(400, "invalid_args", "request_id 格式无效")
        kind = request.get("type")
        if kind not in OPERATION_TYPES:
            raise BridgeRejection(400, "invalid_args", f"不支持的操作类型 {kind}")
        target = request.get("target")
        if not isinstance(target, dict) or target.get("host") not in {"dsh", "codex", "cursor"}:
            raise BridgeRejection(400, "invalid_args", "target.host 必须是 dsh/codex/cursor")
        parameters = request.get("parameters") if isinstance(request.get("parameters"), dict) else {}
        if kind == "catalog.refresh":
            if set(parameters) - {"provider_ids", "allow_provider_network"}:
                raise BridgeRejection(400, "invalid_args", "catalog.refresh 参数只接受 provider_ids/allow_provider_network")
        elif parameters:
            raise BridgeRejection(400, "invalid_args", f"{kind} 的空参数必须是 {{}}")
        expected_revision = request.get("expected_revision")
        if expected_revision is not None and not isinstance(expected_revision, str):
            raise BridgeRejection(400, "invalid_args", "expected_revision 必须是字符串")
        # `expected_revision` is optional: `null` and an omitted field are the
        # same protocol fact (no CAS requested). Normalize before hashing so a
        # retry in either spelling replays the original outcome instead of
        # reporting a content conflict, and enqueue the canonical omitted form.
        canonical_request = dict(request)
        if canonical_request.get("expected_revision") is None:
            canonical_request.pop("expected_revision", None)
        digest = _digest(canonical_request)
        with self._changed:
            saved = self._state["requests"].get(request_id)
            if isinstance(saved, dict):
                if saved.get("hash") != digest:
                    raise BridgeRejection(409, "revision_conflict",
                                          "同一 request_id 已用不同内容提交", details={"request_id": request_id})
                # Replay the original outcome, including a failed status: a
                # business failure must never come back as 200 on retry.
                return int(saved.get("status") or 200), saved["response"]
            connection = self._target_connection(target)
            required = OPERATION_CAPABILITIES.get(kind) if target.get("host") == "dsh" else None
            unavailable = connection is not None and required is not None and required not in (
                connection.get("accepted_capabilities") or [])
            if connection is None or unavailable:
                code = "capability_unavailable" if unavailable else "plugin_offline"
                message = f"目标插件未协商能力 {required}" if unavailable else "目标插件实例不在线或不唯一"
                operation_id = "operation-" + uuid.uuid4().hex[:16]
                self._state["operations"][operation_id] = {
                    "operation_id": operation_id, "request_id": request_id, "type": kind,
                    "target": target, "status": "blocked", "created_at": now, "updated_at": now,
                    "command_id": None, "result": None,
                    "error": {"code": code, "message": message}}
                response = failure(503, code, message,
                                   request_id=request_id, retryable=not unavailable,
                                   details={"operation_id": operation_id})
                self._state["requests"][request_id] = {"hash": digest, "status": response[0],
                                                       "response": response[1]}
                self._trim()
                self._persist()
                return response
            operation_id = "operation-" + uuid.uuid4().hex[:16]
            command = self._enqueue_command(connection, operation_id, kind, target,
                                            parameters, expected_revision, now)
            operation = {"operation_id": operation_id, "request_id": request_id, "type": kind,
                         "target": target, "status": "accepted", "created_at": now, "updated_at": now,
                         "command_id": command["command_id"], "result": None, "error": None}
            self._state["operations"][operation_id] = operation
            response = {"ok": True, "operation_id": operation_id, "status": "accepted",
                        "command_id": command["command_id"],
                        "connection_id": connection["connection_id"], "created_at": now}
            self._state["requests"][request_id] = {"hash": digest, "status": 200, "response": response}
            self._trim()
            self._persist()
            self._changed.notify_all()
        return 200, response

    def _target_connection(self, target: dict) -> dict | None:
        profile = target.get("profile_id")
        connections = [connection for connection in self._state["connections"].values()
                       if not profile or connection.get("profile_id") == profile]
        key = target.get("connection_key")
        if isinstance(key, str) and key:
            for connection in connections:
                if key in {connection.get("connection_id"), connection.get("plugin_instance_id")}:
                    return connection if self._online(connection) else None
            return None
        candidates = [connection for connection in connections
                      if self._online(connection)]
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _enqueue_command(self, connection: dict, operation_id: str, kind: str, target: dict,
                         parameters: dict, expected_revision, now: float) -> dict:
        self._state["next_command_seq"] = int(self._state.get("next_command_seq") or 0) + 1
        command = {"command_id": "command-" + uuid.uuid4().hex[:16],
                   "command_seq": self._state["next_command_seq"],
                   "connection_id": connection["connection_id"], "operation_id": operation_id,
                   "type": kind, "target": target, "parameters": parameters,
                   "created_at": now, "expires_at": now + 300, "status": "queued"}
        if isinstance(expected_revision, str):
            command["expected_revision"] = expected_revision
        self._state["commands"].append(command)
        return command

    def _operation_get(self, operation_id: str):
        operation = self._state["operations"].get(operation_id)
        if operation is None:
            return failure(404, "operation_unknown", "没有这个操作", details={"operation_id": operation_id})
        return 200, {"ok": True, "operation": operation}

    # ----------------------------------------------------------------- routes
    def _routes(self, body: dict, now: float):
        self._envelope(body, {"route.save"})
        payload = body["payload"]
        expected = payload.get("expected_configuration_revision")
        actual = self.gateway.config.revision
        if expected is not None and expected != actual:
            raise BridgeRejection(409, "revision_conflict", "配置已变化，请重新读取后确认选择",
                                  details={"expected_revision": expected, "actual_revision": actual})
        expected_catalog = payload.get("expected_catalog_revision")
        catalog = self._latest_snapshot("catalog.snapshot")
        if expected_catalog is not None:
            if catalog is None:
                raise BridgeRejection(409, "catalog_stale", "尚无模型目录快照，不能保存路由")
            if catalog["revision"] != expected_catalog:
                raise BridgeRejection(409, "catalog_stale", "模型目录已变化，请重新读取",
                                      details={"expected_revision": expected_catalog,
                                               "actual_revision": catalog["revision"]})
        for field in ("parent_session_id", "provider", "model"):
            if not isinstance(payload.get(field), str) or not payload[field]:
                raise BridgeRejection(400, "invalid_args", f"route.save 缺少 {field}")
        sessions = self._latest_snapshot("sessions.snapshot")
        if sessions is not None and not any(
                item.get("session_id") == payload["parent_session_id"]
                for item in sessions["payload"].get("sessions") or []):
            raise BridgeRejection(409, "route_not_found", "父会话不在最近的会话快照中",
                                  details={"parent_session_id": payload["parent_session_id"]})
        values = {"dsh_session_id": payload["parent_session_id"],
                  "dsh_provider": payload["provider"], "dsh_model": payload["model"]}
        options = payload.get("execution_options")
        if isinstance(options, dict) and "reasoning_effort" in options:
            values["dsh_reasoning_effort"] = options["reasoning_effort"]
        from conductor.errors import ConductorError
        try:
            described = self.gateway.configure(values)
        except ConductorError as exc:
            status = 403 if exc.code in {"read_only", "not_owner"} else 409
            raise BridgeRejection(status, exc.code, exc.message)
        configuration = described.get("configuration", {})
        return 200, {"ok": True, "applies_to": "future_attempts",
                     "selected_route": {"parent_session_id": payload["parent_session_id"],
                                        "provider": payload["provider"], "model": payload["model"],
                                        "execution_options": options if isinstance(options, dict) else {}},
                     "persisted_revision": configuration.get("effective_revision"),
                     "effective_revision": configuration.get("effective_revision"),
                     "configuration": configuration,
                     "validation": {"session_in_snapshot": sessions is not None,
                                    "catalog_revision": catalog["revision"] if catalog else None}}

    # ------------------------------------------------------------------ views
    def _online(self, connection: dict, now: float | None = None) -> bool:
        now = _now_seconds(self.clock) if now is None else now
        last_seen = connection.get("last_seen")
        if not isinstance(last_seen, (int, float)) or isinstance(last_seen, bool):
            return False
        return (now - float(last_seen)) <= STALE_AFTER_SECONDS

    def _latest_snapshot(self, kind: str) -> dict | None:
        best = None
        for connection_id, snapshots in self._snapshots.items():
            item = snapshots.get(kind)
            if item is None:
                continue
            if best is None or item["stored_at"] > best["stored_at"]:
                best = {**item, "connection_id": connection_id}
        return best

    def _health(self, now: float) -> dict:
        connections = []
        degraded = []
        for connection in self._state["connections"].values():
            age = max(0.0, now - float(connection.get("last_seen") or 0))
            online = self._online(connection, now)
            if not online:
                degraded.append(f"connection {connection['connection_id']} 已过期 {round(age, 1)}s")
            snapshots = {}
            for kind, item in (self._snapshots.get(connection["connection_id"]) or {}).items():
                snap_age = max(0.0, now - item["stored_at"])
                ttl = 10.0
                expires = item["payload"].get("expires_at") if kind == "catalog.snapshot" else None
                if isinstance(expires, (int, float)) and not isinstance(expires, bool):
                    ttl = max(0.0, float(expires) - item["stored_at"])
                snapshots[kind] = {"revision": item["revision"], "stored_at": item["stored_at"],
                                   "age_seconds": round(snap_age, 1), "stale": snap_age > ttl}
            connections.append({
                "connection_id": connection["connection_id"],
                "plugin_instance_id": connection.get("plugin_instance_id"),
                "profile_id": connection.get("profile_id"), "mode": connection.get("mode"),
                "state": "online" if online else "stale",
                "last_seen": connection.get("last_seen"),
                "last_seen_source": connection.get("last_seen_source"),
                "age_seconds": round(age, 1),
                "last_heartbeat_at": connection.get("last_heartbeat_at"),
                "accepted_capabilities": list(connection.get("accepted_capabilities") or []),
                "heartbeat": connection.get("heartbeat"), "snapshots": snapshots,
                "queued_commands": sum(1 for command in self._state["commands"]
                                       if command.get("connection_id") == connection["connection_id"]
                                       and command.get("status") == "queued"),
            })
        operations = {}
        for operation in self._state["operations"].values():
            key = operation.get("status") or "unknown"
            operations[key] = operations.get(key, 0) + 1
        return {"ok": True,
                "server": {"instance_id": self.instance_id, "pid": os.getpid(),
                           "version": __version__, "api_version": API_VERSION,
                           "protocol": PROTOCOL, "started_at": self.started_at,
                           "uptime_seconds": round(max(0.0, now - self.started_at), 1),
                           "heartbeat_seconds": HEARTBEAT_SECONDS,
                           "stale_after_seconds": STALE_AFTER_SECONDS},
                "project": {"project_id": self.project_id,
                            "path": str(self.gateway.context.project_path),
                            "configuration_revision": self.gateway.config.revision},
                "connections": connections, "operations": operations,
                "degraded": degraded}

    def _models(self, now: float) -> dict:
        catalog = self._latest_snapshot("catalog.snapshot")
        if catalog is None:
            return {"ok": True, "catalog": None, "reason": "no_catalog_snapshot",
                    "note": "插件尚未发布模型目录快照；这不代表目录为空"}
        age = max(0.0, now - catalog["stored_at"])
        ttl = 300.0
        expires = catalog["payload"].get("expires_at")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool):
            ttl = max(0.0, float(expires) - catalog["stored_at"])
        return {"ok": True, "catalog": catalog["payload"], "revision": catalog["revision"],
                "stored_at": catalog["stored_at"], "age_seconds": round(age, 1),
                "stale": age > ttl, "connection_id": catalog["connection_id"]}

    def _sessions(self, now: float) -> dict:
        snapshot = self._latest_snapshot("sessions.snapshot")
        parent = self.gateway.config.dsh_session_id
        if snapshot is None:
            return {"ok": True, "sessions": [], "revision": None, "stale": True,
                    "reason": "no_sessions_snapshot", "configured_parent_session_id": parent,
                    "route_ready": False}
        age = max(0.0, now - snapshot["stored_at"])
        sessions = snapshot["payload"].get("sessions") or []
        present = any(item.get("session_id") == parent for item in sessions)
        return {"ok": True, "sessions": sessions, "revision": snapshot["revision"],
                "stored_at": snapshot["stored_at"], "age_seconds": round(age, 1),
                "stale": age > 10.0, "configured_parent_session_id": parent,
                "route_ready": present and age <= 10.0}

    def _mcp(self, now: float) -> dict:
        rows = []
        for connection in self._state["connections"].values():
            event = (connection.get("events") or {}).get("mcp.state_changed")
            if not event:
                continue
            data = event.get("data") or {}
            rows.append({"connection_id": connection["connection_id"],
                         "profile_id": connection.get("profile_id"),
                         "state": data.get("state"), "server_name": data.get("server_name"),
                         "tool_count": data.get("tool_count"), "tools_revision": data.get("tools_revision"),
                         "observed_at": event.get("at"),
                         "age_seconds": round(max(0.0, now - float(event.get("at") or now)), 1)})
        return {"ok": True, "connections": rows,
                "note": None if rows else "尚未观察到 mcp.state_changed 事件；不推断 MCP 状态"}

    def _trim(self) -> None:
        commands = self._state["commands"]
        if len(commands) > 200:
            pending = [item for item in commands if item.get("status") == "queued"]
            done = [item for item in commands if item.get("status") != "queued"]
            self._state["commands"] = (pending[-100:] + done[-100:])
        for key, limit in (("receipts", 200), ("operations", 200), ("requests", 500)):
            table = self._state[key]
            if len(table) > limit:
                for stale_key in list(table)[:len(table) - limit]:
                    table.pop(stale_key, None)


def _process_running(pid) -> bool:
    """True when the pid is still alive; unknown/denied is not proof of exit."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        from conductor.panel import _process_running as running
    except Exception:
        return False
    return bool(running(pid))
