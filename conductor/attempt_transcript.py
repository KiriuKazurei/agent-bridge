"""Read user-visible conversation associated with one durable execution attempt."""
from __future__ import annotations

from contextlib import closing
import json
import re
import sqlite3

from conductor.errors import ConductorError
from conductor.native_sessions import _GENERATION, _home, _path, _read_head

_FILE_LIMIT = 64 * 1024 * 1024
_LINE_LIMIT = 2 * 1024 * 1024
_DSH_PREFIX = "主控已完成计划，并将在执行结束后独立验收。请执行本次任务，保留原生工具和审批，不重复派发规划/审查流程。\n\n"
_CODEX_TOOLS = {"conductor_dispatch", "conductor_delivery_get", "conductor_worker_claim", "conductor_worker_complete"}


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _rows(stream):
    remaining = _FILE_LIMIT
    while remaining > 0:
        line = stream.readline(min(remaining, _LINE_LIMIT) + 1)
        remaining -= len(line)
        if not line:
            return
        if not line.endswith(b"\n") or len(line) > _LINE_LIMIT or remaining < 0:
            return
        row = _object(line.decode("utf-8-sig", errors="replace"))
        if row:
            yield row


def _content(value):
    if isinstance(value, str):
        return value
    return "\n".join(part["text"] for part in (value if isinstance(value, list) else [])
                     if isinstance(part, dict) and part.get("type") in {"text", "input_text", "output_text"}
                     and isinstance(part.get("text"), str))


def _dsh_rows(session_id, workspace):
    if not isinstance(session_id, str) or not re.fullmatch(r"[\w.-]{1,128}", session_id) or session_id in {".", ".."}:
        return
    home = _home("dsh")
    for folder in (home / "sessions").glob("*/" + session_id):
        try:
            candidates = sorted(((int(match[1] or 0), path.stat().st_mtime_ns, path) for path in folder.iterdir()
                                 if (match := _GENERATION.fullmatch(path.name))), reverse=True)
            for _, _, path in candidates:
                if not path.resolve().is_relative_to(home):
                    continue
                with _read_head(path) as stream:
                    rows = _rows(stream)
                    header = next(rows, {})
                    if (header.get("type") == "session" and header.get("version") == 4
                            and header.get("id") == session_id and header.get("cwd")
                            and _path(header["cwd"]) == workspace):
                        yield from rows
                        return
        except (OSError, ValueError, RuntimeError):
            continue


def _dsh_messages(session_id, workspace, prompt):
    if not prompt:
        return []
    messages, dispatched, turn = [], False, None
    for row in _dsh_rows(session_id, workspace):
        kind, data = row.get("type"), _object(row.get("data"))
        if kind == "user/message":
            if dispatched:
                break
            dispatched = _content(data.get("content")) in {prompt, _DSH_PREFIX + prompt}
        if not dispatched:
            continue
        if kind in {"turn/start", "assistant/message", "turn/end"} and data.get("turn") is not None:
            if turn is None:
                turn = data["turn"]
            elif turn != data["turn"]:
                break
        if kind == "assistant/message":
            body = _content(_object(data.get("message")).get("content"))
            if body:
                messages.append(_message("intermediate", "DSH", body, row.get("time")))
        elif kind == "turn/end":
            if messages and _object(data.get("reason")).get("kind") == "completed":
                messages[-1]["kind"] = "final"
            break
    return messages


def _codex_rollout(session_id, workspace):
    if not isinstance(session_id, str) or not session_id:
        return
    home = _home("codex")
    for index in sorted(home.glob("state_*.sqlite"), key=lambda p: int(p.stem.split("_")[-1])
                        if p.stem.split("_")[-1].isdigit() else -1, reverse=True)[:3]:
        try:
            with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                row = db.execute("SELECT rollout_path, cwd FROM threads WHERE id=?", (session_id,)).fetchone()
            if not row or _path(row[1]) != workspace:
                continue
            path = _path(row[0])
            if not path.is_relative_to(home):
                continue
            with path.open("rb") as stream:
                rows = _rows(stream)
                header = next(rows, {})
                meta = _object(header.get("payload"))
                if (header.get("type") == "session_meta" and meta.get("id") == session_id
                        and meta.get("cwd") and _path(meta["cwd"]) == workspace):
                    yield from rows
                    return
        except (OSError, ValueError, sqlite3.Error):
            continue


def _receipt(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    if isinstance(value, list):
        value = {"content": value}
    value = _object(value)
    if value.get("isError") is True or value.get("error"):
        return {}
    if isinstance(value.get("content"), list):
        for item in value["content"]:
            if isinstance(item, dict) and item.get("type") == "text":
                receipt = _object(item.get("text"))
                if receipt.get("attempt_id"):
                    return receipt
    return value


def _codex_messages(session_id, workspace, task_id, attempt_id, source):
    messages, replies, attempts, calls, turn = [], [], set(), set(), None

    def finish():
        # A reply after multiple attempts in one shared turn has no unique owner.
        if attempts == {attempt_id}:
            messages.extend(replies)

    for row in _codex_rollout(session_id, workspace):
        data = _object(row.get("payload"))
        kind = data.get("type")
        if row.get("type") == "event_msg" and kind == "task_started" and data.get("turn_id"):
            finish()
            replies, attempts, calls, turn = [], set(), set(), data["turn_id"]
        elif not turn or (data.get("turn_id") and data["turn_id"] != turn):
            continue
        elif row.get("type") == "event_msg" and kind in {"task_complete", "turn_aborted"}:
            finish()
            replies, attempts, calls, turn = [], set(), set(), None
        elif row.get("type") == "response_item":
            if (kind == "function_call" and data.get("call_id")
                    and str(data.get("name", "")).split("__")[-1] in _CODEX_TOOLS):
                calls.add(data["call_id"])
            elif kind == "function_call_output" and data.get("call_id") in calls:
                receipt = _receipt(data.get("output"))
                received = receipt.get("attempt_id")
                if isinstance(received, str) and (received != attempt_id or receipt.get("task_id", task_id) == task_id):
                    attempts.add(received)
            elif kind == "message" and data.get("role") == "assistant" and data.get("phase") != "analysis":
                body = _content(data.get("content"))
                if body:
                    phase = "final" if data.get("phase") == "final_answer" else "intermediate"
                    replies.append(_message(phase, source, body, row.get("timestamp")))
    finish()
    return messages


def _message(kind, source, text, time=None):
    return {"kind": kind, "source": source, "text": text, "time": time}


def _cli_rows(workspace, attempt_id, harness):
    root = workspace / ".conductor" / "artifacts"
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", attempt_id) or attempt_id in {".", ".."}:
        return
    file = root / attempt_id / f"{harness}.stdout.log"
    try:
        if not file.resolve().is_relative_to(workspace):
            return
        with file.open("rb") as stream:
            yield from _rows(stream)
    except OSError:
        pass


def _codex_cli_messages(workspace, attempt_id):
    messages = []
    for row in _cli_rows(workspace, attempt_id, "codex"):
        item = _object(row.get("item"))
        if (row.get("type") == "item.completed" and item.get("type") == "agent_message"
                and isinstance(item.get("text"), str) and item["text"]):
            messages.append(_message("intermediate", "Codex 执行端", item["text"]))
        elif row.get("type") == "turn.completed" and messages:
            messages[-1]["kind"] = "final"
    return messages


def _cursor_cli_messages(workspace, attempt_id):
    messages = []
    for row in _cli_rows(workspace, attempt_id, "cursor"):
        if row.get("type") == "assistant":
            if "timestamp_ms" in row and not row.get("model_call_id"):
                continue  # Raw text delta. Complete assistant events carry the segment.
            body = _content(_object(row.get("message")).get("content"))
            if body:
                messages.append(_message("intermediate", "Cursor 执行端", body, row.get("timestamp_ms")))
        elif row.get("type") == "result" and row.get("subtype") == "success" and not row.get("is_error"):
            body = row.get("result")
            if not isinstance(body, str) or not body:
                continue
            replies = [message["text"] for message in messages]
            if replies and (body == replies[-1] or any(body.strip() == sep.join(replies).strip() for sep in ("", "\n", "\n\n"))):
                messages[-1]["kind"] = "final"
            else:
                messages.append(_message("final", "Cursor 执行端", body))
    return messages


def attempt_transcript(gateway, task_id, attempt_id):
    gateway._require_task(task_id)
    attempt = gateway.ledger.get_attempt(attempt_id)
    if not attempt or attempt["task_id"] != task_id:
        raise ConductorError("not_found", "此任务没有对应的执行尝试")
    runtime = _object(attempt.get("runtime_json"))
    prompt = attempt.get("prompt_snapshot", "")
    route = _object(runtime.get("dispatch_source"))
    executor = attempt["executor_ref"]
    project = _path(gateway.context.project_path)
    workspace = _path(runtime.get("cwd") or project)
    messages = []
    if prompt:
        kind = "dispatch" if runtime.get("dispatch_state") == "delivered" or attempt.get("dispatch_ref") else "prepared"
        messages.append(_message(kind, "Conductor", prompt, attempt["created_at"]))
    if route.get("host") == "codex":
        messages.extend(_codex_messages(route.get("session_id"), project, task_id, attempt_id, "Codex 主控"))
    if executor == "dsh:desktop":
        messages.extend(_dsh_messages(runtime.get("native_session_id"), workspace, prompt))
    elif executor.startswith("cursor:") and runtime.get("mode") != "mailbox":
        messages.extend(_cursor_cli_messages(workspace, attempt_id))
    elif executor.startswith("codex:"):
        if runtime.get("mode") == "cli":
            messages.extend(_codex_cli_messages(workspace, attempt_id))
        elif str(runtime.get("claimed_by", "")).startswith("codex:"):
            session_id = runtime["claimed_by"].split(":", 1)[1]
            messages.extend(_codex_messages(session_id, project, task_id, attempt_id, "Codex 执行端"))
    delivery = gateway.ledger.get_delivery_by_attempt(attempt_id)
    if delivery and delivery.get("summary"):
        messages.append(_message("delivery", "Conductor", delivery["summary"]))
    limited = len(messages) > 300 or any(len(m["text"]) > 100_000 for m in messages)
    first = messages[:1] if prompt else []
    recent = messages[len(first):][-300 + len(first):]
    remaining = 700_000
    for message in first + recent[::-1]:
        text = message["text"]
        message["text"] = text[:min(100_000, remaining)]
        limited |= len(message["text"]) != len(text)
        remaining -= len(message["text"])
    return {"task_id": task_id, "attempt_id": attempt_id,
            "messages": [m for m in first + recent if m["text"]], "limited": limited}
