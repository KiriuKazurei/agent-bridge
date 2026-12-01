"""Read-only workbench projection. Agent delegation and task dependencies stay distinct."""
from __future__ import annotations

import json
from pathlib import Path

ACTIVE = {"dispatched", "running", "blocked", "cancelling"}
PHASES = ["计划", "派发", "执行", "交付", "验收"]

NEXT_ACTION = {
    "pending": "dependencies", "ready": "controller_dispatch",
    "dispatched": "executor", "running": "executor", "cancelling": "executor_cancel",
    "blocked": "controller_check", "failed": "controller_check",
    "completed": "controller_review", "in_review": "controller_review",
    "rework": "controller_rework", "accepted": "done", "cancelled": "done",
}


def phase(status, has_attempt, runtime=None, reason=None):
    index, label, tone = {
        "pending": (1, "等待上游验收", "muted"), "ready": (1, "就绪 · 等待派发", "info"),
        "dispatched": (1, "已派发 · 等待执行", "info"), "running": (2, "原生执行中", "info"),
        "blocked": (2, "执行阻塞 · 需要关注", "warning"), "cancelling": (2, "正在取消", "warning"),
        "completed": (4, "交付完成 · 等待验收", "warning"), "in_review": (4, "主控审查中", "info"),
        "rework": (1, "审查退回 · 等待整改", "warning"), "accepted": (5, "主控已验收", "success"),
        "failed": (2 if has_attempt else 1, "执行失败", "danger"),
        "cancelled": (2 if has_attempt else 0, "已取消", "muted"),
    }.get(status, (0, "状态未知", "muted"))
    if status == "blocked" and "delivery" in (reason or ""):
        index, label, tone = 3, "交付异常 · 等待核查", "warning"
    elif status == "blocked" and (runtime or {}).get("dispatch_state") in {"sending", "unknown"}:
        index, label, tone = 1, "派发结果未知 · 等待核查", "warning"
    elif status == "failed" and (runtime or {}).get("dispatch_state") == "not_delivered":
        index, label, tone = 1, "派发前准备失败", "danger"
    return {"index": index, "label": label, "tone": tone, "steps": PHASES,
            "kind": "workflow_stage", "percent": None}


def _native_binding(gateway, attempt):
    runtime = json.loads(attempt.get("runtime_json") or "{}")
    parent = runtime.get("native_parent_session_id")
    # Older attempts have no parent snapshot. Use their own durable native request,
    # never today's configuration (which may point at a different parent).
    if not parent and attempt["executor_ref"] == "dsh:desktop":
        root = Path(gateway.config.dsh_exchange_dir) if gateway.config.dsh_exchange_dir else gateway.ledger.root / "dsh"
        for suffix in (".running.json", ".request.json"):
            file = root / (attempt["attempt_id"] + suffix)
            try:
                if file.stat().st_size > 2 * 1024 * 1024:
                    continue
                request = json.loads(file.read_text(encoding="utf-8"))
                if request.get("attempt_id") == attempt["attempt_id"]:
                    parent = request.get("parent_session_id")
                    break
            except (OSError, ValueError):
                pass
    return runtime, parent


def build_workbench(gateway, graph, approval_items=None):
    tasks = {task["task_id"]: task for task in graph["tasks"]}
    brains = {brain["brain_id"]: brain for brain in gateway.ledger.list_brains()}
    agents, projected, routes = {}, [], []
    route_totals = dict(attempts=0, delivered=0, uncertain=0, not_delivered=0)
    pending = gateway.approvals.list() if approval_items is None else approval_items
    for task in tasks.values():
        owner = task["owner_brain_id"]
        brain = brains.get(owner, {})
        controller_id = "controller:" + owner
        if controller_id not in agents:
            agents[controller_id] = {"id": controller_id, "parent_id": None, "kind": "controller",
                "label": (brain.get("host") or "未知主控").capitalize() + " · " + brain.get("owner", owner),
                "host": brain.get("host"), "session_id": brain.get("session_id"), "task_ids": [],
                "relationship": "control", "latest": True}
        agents[controller_id]["task_ids"].append(task["task_id"])
        attempts = gateway.ledger.list_attempts(task["task_id"])
        latest = attempts[-1] if attempts else None
        worker_id = None
        runtime, native_parent = {}, None
        for attempt in attempts:
            runtime, native_parent = _native_binding(gateway, attempt)
            host = attempt["executor_ref"].split(":", 1)[0]
            parent_id = controller_id
            if native_parent:
                parent_id = "native-parent:" + owner + ":" + host + ":" + native_parent
                if parent_id not in agents:
                    agents[parent_id] = {"id": parent_id, "parent_id": controller_id, "kind": "native_parent",
                        "host": host, "session_id": native_parent, "label": host.upper() + " · 执行父会话",
                        "task_ids": [], "relationship": "bridge", "latest": True}
                if task["task_id"] not in agents[parent_id]["task_ids"]:
                    agents[parent_id]["task_ids"].append(task["task_id"])
            current = attempt["attempt_id"] == latest["attempt_id"]
            node_id = "attempt:" + attempt["attempt_id"]
            session = runtime.get("native_session_id")
            source = runtime.get("dispatch_source") or brain
            options = runtime.get("execution_options") or runtime.get("frozen_execution_options") or {}
            dispatch = runtime.get("dispatch_state") or ("delivered" if attempt.get("dispatch_ref") else None)
            route_totals["attempts"] += 1
            if dispatch in {"sending", "unknown"}:
                route_totals["uncertain"] += 1
            elif dispatch in {"delivered", "not_delivered"}:
                route_totals[dispatch] += 1
            routes.append({
                "task_id": task["task_id"], "title": task["title"], "attempt_id": attempt["attempt_id"],
                "seq": attempt["seq"], "source": {k: source.get(k) for k in ("host", "session_id")},
                "executor": attempt["executor_ref"], "requested_executor": runtime.get("requested_executor"),
                "provider": options.get("provider"), "model": options.get("model"),
                "reasoning_effort": options.get("reasoning_effort"),
                "parent_session_id": native_parent or options.get("parent_session_id"),
                "native_session_id": session, "dispatch_state": dispatch,
                "status": task["status"] if current else attempt["status"],
                "created_at": attempt["created_at"], "updated_at": attempt["updated_at"],
            })
            agents[node_id] = {"id": node_id, "parent_id": parent_id, "kind": "worker", "host": host,
                "session_id": session, "label": task["title"], "attempt_id": attempt["attempt_id"],
                "attempt_seq": attempt["seq"], "task_ids": [task["task_id"]], "latest": current,
                "relationship": "native_child" if native_parent else "dispatch",
                "status": task["status"] if current else attempt["status"],
                "session_known": bool(session or attempt.get("pane_id")), "pane_id": attempt.get("pane_id")}
            if current:
                worker_id = node_id
        upstream = [e["from_task"] for e in graph["edges"] if e["to_task"] == task["task_id"] and e["edge_type"] == "blocks"]
        downstream = [e["to_task"] for e in graph["edges"] if e["from_task"] == task["task_id"] and e["edge_type"] == "blocks"]
        latest_delivery = gateway.ledger.get_delivery_by_attempt(latest["attempt_id"]) if latest else None
        artifact_count = len((latest_delivery or {}).get("artifacts") or [])
        live_progress = {key: runtime[key] for key in
                         ("native_progress", "native_tool_calls", "native_tool_results", "drained")
                         if key in runtime}
        pending_count = sum(a["task_id"] == task["task_id"] and a["status"] == "pending" for a in pending)
        projected.append({**task, "controller_id": controller_id, "worker_id": worker_id,
            "controller_label": agents[controller_id]["label"], "native_parent_session_id": native_parent,
            "native_session_id": runtime.get("native_session_id"), "attempt_count": len(attempts),
            "artifact_count": artifact_count, "current_attempt_id": latest["attempt_id"] if latest else None,
            "live_progress": live_progress,
            "phase": phase(task["status"], bool(latest), runtime, task.get("blocked_reason")), "upstream": upstream, "downstream": downstream,
            "upstream_accepted": sum(tasks.get(t, {}).get("status") == "accepted" for t in upstream),
            "pending_approvals": pending_count,
            "next_action": "human_approval" if pending_count else NEXT_ACTION.get(task["status"]),
            "updated_at": latest["updated_at"] if latest else None})
    for node in agents.values():
        related = [tasks[t] for t in node["task_ids"]]
        node["accepted"] = sum(t["status"] == "accepted" for t in related)
        node["active"] = sum(t["status"] in ACTIVE for t in related)
        node["attention"] = sum(t["status"] in {"blocked", "failed", "completed", "in_review", "rework"} for t in related)
        if node["kind"] != "worker":
            node["status"] = "blocked" if node["attention"] else "running" if node["active"] else "idle"
    cancelled = sum(t["status"] == "cancelled" for t in tasks.values())
    routes.sort(key=lambda route: (route["created_at"], route["attempt_id"]), reverse=True)
    latest_dispatch = next((route for route in routes if route["dispatch_state"] == "delivered"), None)
    return {"version": 1, "agents": list(agents.values()), "tasks": projected, "edges": graph["edges"],
        "latest_dispatch": latest_dispatch,
        "latest_delivery": gateway.ledger.latest_delivery_receipt(),
        "routing": {"totals": route_totals, "attempts": routes[:50]},
        "progress": {"accepted": sum(t["status"] == "accepted" for t in tasks.values()),
                     "total": len(tasks) - cancelled, "cancelled": cancelled},
        "legend": "树线表示 Agent 调度/原生父子关系；箭头表示任务依赖。流程阶段不是模型完成百分比。"}
