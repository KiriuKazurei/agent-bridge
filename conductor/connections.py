"""Read-only connection evidence. Never dispatches work or changes a native session."""
from __future__ import annotations

import json
import math
import os
import time
from conductor.workbench import _native_binding
from conductor.controller_presence import read_controller_presence
from conductor.codex_status import native_codex_status
from conductor.native_sessions import discover_sessions

HEARTBEAT_TTL = 10


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value):
    return value[:256] if isinstance(value, str) else ""


def _dsh_connection(gateway, now):
    config = gateway.config
    route = {"parent_session_id": config.dsh_session_id, "provider": config.dsh_provider,
             "model": config.dsh_model, "ready": False, "status": "offline", "detail": "等待插件连接"}
    result = {"id": "dsh:desktop", "label": "DSH Desktop", "kind": "executor", "status": "offline",
              "detail": "尚未收到此项目的插件心跳", "source": "plugin_heartbeat", "last_seen": None,
              "age_seconds": None, "sessions": [], "route": route, "probe_supported": True}
    path = gateway.registry.desktop.root / "presence.json"
    try:
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("oversized presence")
        presence = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(presence, dict) or not _number(presence.get("updated_at")):
            raise ValueError("invalid heartbeat time")
        sessions = presence.get("sessions", [])
        if not isinstance(sessions, list) or any(not isinstance(item, dict) or not isinstance(item.get("session_id"), str) for item in sessions):
            raise ValueError("invalid session list")
    except FileNotFoundError:
        return result
    except (OSError, ValueError, UnicodeError):
        result.update(status="invalid", detail="插件心跳不可读或格式无效；不据此确认在线")
        return result
    stamp = presence["updated_at"]
    age = now - stamp
    result.update(last_seen=stamp if stamp > 0 else None, age_seconds=round(max(0, age), 1) if stamp > 0 else None,
                  plugin_instance_id=_text(presence.get("plugin_instance_id")),
                  plugin_revision=_text(presence.get("plugin_revision")), profile_id=_text(presence.get("profile_id")),
                  sessions=[{"session_id": _text(item["session_id"]), "bound": item["session_id"] == config.dsh_session_id,
                             "cwd": item.get("cwd", "")[:2048] if isinstance(item.get("cwd", ""), str) else "",
                             "state": _text(item.get("state")), "title": _text(item.get("title")),
                             "native_parent_session_id": _text(item.get("native_parent_session_id")),
                             "active_attempt_ids": item.get('active_attempt_ids', []),
                             "dispatch_source": None,
                             "source": "plugin_heartbeat", "last_seen": stamp, "tasks": []}
                            for item in sessions[:200]])
    if presence.get("stopping"):
        result.update(status="stopping", detail="插件已上报停止")
    elif age < -1:
        result.update(status="clock_skew", detail="心跳时间在未来，请检查系统时钟")
    elif stamp <= 0 or age >= HEARTBEAT_TTL:
        result.update(status="stale", detail="心跳已过期，当前在线情况无法确认")
    else:
        result.update(status="connected", detail="已收到当前项目的有效插件心跳")
    if result["status"] != "connected":
        route.update(status="offline", detail="插件在线情况未确认")
    elif not (config.dsh_session_id and config.dsh_provider and config.dsh_model):
        route.update(status="unconfigured", detail="尚未完整指定父会话、provider 和 model")
    elif not any(item["session_id"] == config.dsh_session_id for item in sessions):
        route.update(status="session_missing", detail="插件在线，但绑定的父会话未上报")
    else:
        cooldowns = presence.get("cooldowns", [])
        cooldown = next((item for item in cooldowns if isinstance(item, dict)
                         and item.get("provider") == config.dsh_provider and item.get("model") == config.dsh_model
                         and _number(item.get("retry_at")) and item["retry_at"] > now), None) if isinstance(cooldowns, list) else None
        if cooldown:
            route.update(status="cooldown", detail="绑定模型处于退避，连接仍在线", retry_at=cooldown["retry_at"])
        else:
            route.update(status="ready", ready=True, detail="父会话已上报且路由已配置；模型请求未实测")
    return result


def _session_history(gateway, dsh, tasks):
    sessions = {item["session_id"]: item for item in dsh["sessions"]}
    for item in sessions.values():
        item["connection_status"] = dsh["status"]
    for task in tasks:
        for attempt in gateway.ledger.list_attempts(task["task_id"])[-20:]:
            if attempt["executor_ref"] != "dsh:desktop":
                continue
            runtime, parent = _native_binding(gateway, attempt)
            session_id = runtime.get("native_session_id")
            if not session_id:
                matches = [item['session_id'] for item in sessions.values()
                           if attempt['attempt_id'] in item.get('active_attempt_ids', [])]
                session_id = matches[0] if len(matches) == 1 else None
            if not isinstance(session_id, str) or not session_id or (session_id not in sessions and len(sessions) >= 200):
                continue
            if session_id not in sessions:
                sessions[session_id] = {"session_id": session_id, "bound": False, "cwd": _text(runtime.get("cwd")),
                    "state": "", "title": "", "native_parent_session_id": parent,
                    "source": "ledger_history", "last_seen": None, "connection_status": "unverified", "tasks": []}
            sessions[session_id]["tasks"].append({"task_id": task["task_id"], "title": task["title"], "status": task["status"],
                                                   "attempt_id": attempt["attempt_id"], "attempt_status": attempt["status"]})
            # Dispatch-time identity, not today's owner after a handoff. Old attempts stay unknown.
            if isinstance(runtime.get('dispatch_source'), dict):
                sessions[session_id]['dispatch_source'] = runtime['dispatch_source']
    dsh["sessions"] = list(sessions.values())


def _executor_connection(executor_id: str, label: str, harness: str, avail: dict, now: float) -> dict:
    available = bool(avail.get("available"))
    return {
        "id": executor_id,
        "label": label,
        "kind": "executor",
        "harness": harness,
        "status": "connected" if available else "offline",
        "detail": avail.get("reason") or ("执行器已就绪（支持代码/图片/视频多模态任务）" if available else "执行器未就绪"),
        "source": "adapter_probe",
        "last_seen": now if available else None,
        "age_seconds": 0 if available else None,
        "sessions": [],
        "capabilities": avail.get("capabilities", {}),
        "probe_supported": False,
    }


def connection_snapshot(gateway, *, now=None, use_cache: bool = False, ttl: float = 2.0):
    if use_cache and now is None:
        cached = getattr(gateway, "_connection_snapshot_cache", None)
        if cached is not None and time.monotonic() - cached[0] < ttl:
            return cached[1]
    now_value = time.time() if now is None else now
    result = _build_connection_snapshot(gateway, now_value)
    if now is None:
        gateway._connection_snapshot_cache = (time.monotonic(), result)
    return result


def _build_connection_snapshot(gateway, now):
    agents = [{"id": "conductor:desktop", "label": "Conductor 桌面服务", "kind": "service", "status": "connected",
               "detail": "本地 API 已响应；不代表外部 Harness 已连接", "source": "local_api", "last_seen": now,
               "age_seconds": 0, "pid": os.getpid(), "probe_supported": False}, _dsh_connection(gateway, now)]
    if hasattr(gateway.registry, "cursor"):
        agents.append(_executor_connection("cursor:agent", "Cursor Agent", "cursor", gateway.registry.cursor.availability(), now))
    if hasattr(gateway.registry, "antigravity"):
        agents.append(_executor_connection("antigravity:executor", "Antigravity (Agy)", "antigravity", gateway.registry.antigravity.availability(), now))
    if hasattr(gateway.registry, "codex"):
        agents.append(_executor_connection("codex:executor", "Codex CLI / Executor", "codex", gateway.registry.codex.availability(), now))
    tasks = gateway.ledger.list_tasks()[:500]
    _session_history(gateway, agents[1], tasks)
    controllers = read_controller_presence(gateway, now)
    for brain in gateway.ledger.list_brains():
        if brain["owner"] == "panel-observer":
            continue
        native = native_codex_status(gateway.context.project_path, brain['session_id'], now=now) if brain['host'] == 'codex' else {
            'state': 'unknown', 'runtime_source': 'unavailable', 'runtime_detail': '此 Harness 尚未接入原生执行状态观察'}
        pulse = controllers.get(brain['brain_id'], {})
        state, source, last_seen = pulse.get('status', 'unverified'), 'mcp_heartbeat' if pulse else 'ledger_registration', pulse.get('last_seen')
        detail = 'MCP 连接心跳有效；模型运行状态单独读取' if state == 'connected' else 'MCP 连接已退出' if state == 'offline' else 'MCP 心跳已过期' if state == 'stale' else '主控已登记，尚无在线证据'
        ttl = 10
        if state != 'connected' and native.get('native_verified'):
            state, source = 'observed', 'codex_native_events'
            detail = native['runtime_detail']
            if native['state'] == 'working':
                state, last_seen, ttl = 'connected', native['last_native_event_at'], 120
        session = {"session_id": brain["session_id"], "title": brain["owner"], "source": source,
                   "connection_status": state, "cwd": str(gateway.context.project_path), "last_seen": last_seen,
                   "bound": False, **native, "bridge_activity": pulse.get('bridge_activity', 'unobserved'),
                   "active_tool": pulse.get('active_tool'), "last_activity_at": pulse.get('last_activity_at'),
                   "evidence_ttl_seconds": ttl, "tasks": [
                       {"task_id": task["task_id"], "title": task["title"], "status": task["status"]}
                       for task in tasks if task["owner_brain_id"] == brain["brain_id"]]}
        agents.append({"id": "brain:" + brain["brain_id"], "label": brain["host"] + " · " + brain["owner"],
                       "kind": "controller", "status": state, "source": source,
                       "last_seen": last_seen, "age_seconds": max(0, now-last_seen) if last_seen else None,
                       "evidence_ttl_seconds": ttl, "probe_supported": True,
                       "harness": brain["host"], "session_id": brain["session_id"],
                       "sessions": [session], "detail": detail})
    # Native discovery does not depend on an MCP registration or a loaded DSH agent.
    cached = getattr(gateway, '_native_session_catalog', None)
    if cached is None or time.monotonic() - cached[0] >= 2:
        cached = (time.monotonic(), discover_sessions(gateway.context.project_path))
        gateway._native_session_catalog = cached
    native_codex = []
    known = {(item.get('harness', 'dsh'), session['session_id'])
             for item in agents for session in item.get('sessions', [])}
    for item in cached[1]['sessions']:
        harness, sid = item['harness'], item['session_id']
        if (harness, sid) in known:
            if harness == 'codex':
                continue  # Its fresh, project-scoped native probe is authoritative.
            for group in agents:
                if group.get('harness', 'dsh') != harness:
                    continue
                for existing in group.get('sessions', []):
                    if existing['session_id'] == sid:
                        existing['native_source'] = item['source']
                        existing['title'] = item['title'] or existing.get('title', '')
                        existing['native_verified'] = True
                        if existing.get('state') in {'', 'unknown', None}:
                            existing['state'] = item['state']
            continue
        session = {**item, 'tasks': [], 'last_seen': None, 'bound': harness == 'dsh' and sid == gateway.config.dsh_session_id,
                   'connection_status': 'unverified', 'native_verified': True}
        session.pop('path', None)  # Detailed source paths live in the explicit picker.
        if harness == 'dsh':
            agents[1]['sessions'].append(session)
        else:
            native_codex.append(session)
    if native_codex:
        agents.append({'id': 'codex:native', 'label': 'Codex', 'kind': 'controller', 'harness': 'codex',
                       'status': 'observed', 'source': 'codex_native_store', 'last_seen': None,
                       'probe_supported': True, 'detail': '已发现原生会话；连接和执行状态按会话证据显示', 'sessions': native_codex})
    probe = gateway.agent_probe.latest()
    if probe and not probe["stale"]:
        for agent in agents:
            brain_id = agent["id"].removeprefix("brain:")
            native = probe["controllers"].get(brain_id, {})
            if native.get("runtime_source") and agent.get("harness") != "codex":
                for session in agent.get("sessions", []):
                    if session["session_id"] == native["session_id"]:
                        session.update({k: native[k] for k in ("state", "runtime_source", "runtime_detail",
                                        "last_native_event_at", "progress") if k in native})
            observed = [item for item in probe["executors"].values() if item.get("harness") == agent.get("harness")]
            if observed and agent["kind"] == "executor":
                names = {"exited": "进程已退出", "present": "进程存在", "repeated_output": "连续重复输出",
                         "no_recent_output": "近两分钟无新输出", "unknown": "状态未知"}
                detail = "，".join(f"{item['task_id']} · {names.get(item['state'], item['state'])}" for item in observed)
                agent["detail"] += "。主动探针：" + detail
    return {"checked_at": now, "heartbeat_ttl_seconds": HEARTBEAT_TTL, "agents": agents, "agent_probe": probe}


def probe_connection(gateway, *, target='dsh:desktop', session_id=None, timeout=2.5):
    """Observe a heartbeat produced after this check began, not a cached green state."""
    if target != 'dsh:desktop':
        return _probe_controller(gateway, target, session_id, timeout)
    started = time.time()
    before = _dsh_connection(gateway, started)
    baseline = before.get("last_seen") or 0
    confirmed = False
    outcome = "timeout"
    if before["status"] in {"offline", "invalid", "stopping", "clock_skew"}:
        outcome = "unavailable"
    else:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
            current = _dsh_connection(gateway, time.time())
            if current["status"] == "connected" and (current["last_seen"] or 0) > max(baseline, started):
                confirmed = True; outcome = "heartbeat_advanced"; break
    result = connection_snapshot(gateway)
    dsh = next(item for item in result["agents"] if item["id"] == "dsh:desktop")
    # Re-read after waiting: a stopped/replaced source cannot inherit an earlier green observation.
    confirmed = confirmed and dsh["status"] == "connected" and (dsh["last_seen"] or 0) > max(baseline, started)
    result["probe"] = {"target": "dsh:desktop", "started_at": started, "finished_at": result["checked_at"],
                       "confirmed": confirmed, "outcome": outcome if confirmed or outcome != "heartbeat_advanced" else "unavailable",
                       "route_ready": confirmed and dsh["route"]["ready"], "method": "observe_new_heartbeat",
                       "model_request_sent": False}
    return result


def _probe_controller(gateway, target, session_id, timeout):
    started = time.time()
    def matching(snapshot):
        return [{**item, 'session_id': session['session_id'], 'sessions': [session]}
                for item in snapshot['agents'] if item.get('harness') == target
                for session in item.get('sessions', []) if session_id is None or session['session_id'] == session_id]
    before = matching(connection_snapshot(gateway))
    baseline = {item['id']: item.get('last_seen') or 0 for item in before}
    confirmed, method = False, 'observe_controller_heartbeat'
    # A native read can verify a finished/aborted turn without claiming a live connection.
    native = [item for item in before if item['sessions'][0].get('native_verified')
              and item['sessions'][0].get('state') in {'working', 'idle', 'aborted', 'archived'}]
    if native:
        confirmed, method = True, 'codex_native_events'
    elif any(item['status'] == 'connected' and item['source'] == 'mcp_heartbeat' for item in before):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0, deadline-time.monotonic())))
            rows = read_controller_presence(gateway, time.time())
            if any(rows.get(item['id'].removeprefix('brain:'), {}).get('status') == 'connected'
                   and rows[item['id'].removeprefix('brain:')]['last_seen'] > max(started, baseline[item['id']]) for item in before):
                confirmed = True; break
    result = connection_snapshot(gateway)
    result['probe'] = {'target': target, 'session_id': session_id, 'started_at': started, 'finished_at': result['checked_at'],
                       'confirmed': confirmed, 'method': method, 'outcome': 'native_state_read' if confirmed and native else 'heartbeat_advanced' if confirmed else 'unavailable',
                       'checked_sessions': len(matching(result)), 'route_ready': False, 'model_request_sent': False}
    return result
