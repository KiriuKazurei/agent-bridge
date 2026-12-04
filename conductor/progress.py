"""Readable desktop events projected from the current stdout tail."""

import json


def _text(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, indent=2)


def _row(kind, summary, detail="", status="", key=""):
    detail = _text(detail) or summary
    preview = (summary or detail).strip().split("\n", 1)[0]
    return {"kind": kind, "summary": preview[:240], "detail": detail, "status": status, "id": key}


def _item_event(event, item):
    kind = item.get("type")
    phase = event.get("type")
    status = "完成" if phase == "item.completed" else "进行中"
    key = str(item.get("id") or "")
    if kind == "command_execution":
        command = _text(item.get("command"))
        code = item.get("exit_code")
        if code not in (0, None) or item.get("status") == "failed":
            status = "失败"
        parts = [command, _text(item.get("aggregated_output"))]
        if code is not None:
            parts.append(f"退出码：{code}")
        return _row("命令", command or "执行命令", "\n\n".join(p for p in parts if p), status, key)
    if kind in ("agent_message", "message", "reasoning"):
        body = item.get("text") or _content(item.get("content")) or _text(item)
        return _row("进展" if kind == "reasoning" else "消息", "", _text(body), key=key)
    if kind == "error":
        return _row("错误", "", item.get("message") or item, "失败", key)
    if kind == "mcp_tool_call":
        name = ".".join(str(item[k]) for k in ("server", "tool") if item.get(k))
        return _row("工具", name or "MCP 调用", item, "失败" if item.get("error") else status, key)
    if kind == "file_change":
        return _row("文件", "文件变更", item.get("changes") or item, status, key)
    return _row("事件", _text(kind), item, status, key)


def _content(value):
    if isinstance(value, list):
        return "\n\n".join(_text(part.get("text", part) if isinstance(part, dict) else part) for part in value)
    return _text(value)


def _message_events(event):
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else message
    blocks = content if isinstance(content, list) else [content]
    for block in blocks:
        if isinstance(block, dict):
            kind = block.get("type")
            if kind == "tool_use":
                yield _row("工具", _text(block.get("name")), block.get("input"), "进行中", _text(block.get("id")))
                continue
            if kind == "tool_result":
                status = "失败" if block.get("is_error") else "完成"
                yield _row("工具", "工具结果", _content(block.get("content")), status, _text(block.get("tool_use_id")))
                continue
        yield _row("消息", "", _content([block]) if block is not None else _text(event))


def _events(event):
    kind = event.get("type")
    item = event.get("item")
    if isinstance(item, dict) and kind in ("item.started", "item.updated", "item.completed"):
        yield _item_event(event, item)
    elif kind in ("assistant", "user"):
        yield from _message_events(event)
    elif kind == "tool_call" and isinstance(event.get("tool_call"), dict) and event["tool_call"]:
        name, payload = next(iter(event["tool_call"].items()))
        data = payload if isinstance(payload, dict) else {}
        args = data.get("args")
        summary = args.get("command") if isinstance(args, dict) else None
        result = data.get("result")
        status = "完成" if event.get("subtype") == "completed" else "进行中"
        if isinstance(result, dict) and ("error" in result or "failure" in result):
            status = "失败"
        yield _row("工具", _text(summary) or name, payload, status, _text(event.get("call_id")))
    elif kind == "result":
        body = event.get("result") or event.get("errors") or event
        yield _row("结果", "", body, "失败" if event.get("is_error") else "完成")
    elif kind in ("error", "turn.failed"):
        error = event.get("error")
        body = error.get("message") if isinstance(error, dict) else error
        yield _row("错误", "", body or event.get("message") or event, "失败")
    elif kind in ("thread.started", "turn.started", "turn.completed") or (kind == "system" and event.get("subtype") == "init"):
        title = {"thread.started": "会话开始", "turn.started": "回合开始",
                 "turn.completed": "回合结束", "system": "会话初始化"}[kind]
        yield _row("会话", title, event)
    else:
        yield _row("事件", _text(kind) or "JSON 输出", event)


def output_events(stdout: str) -> list[dict[str, str]]:
    rows = []
    positions = {}
    plain = []

    def flush_plain():
        body = "\n".join(plain).strip("\n")
        if body:
            rows.append(_row("输出", "", body))
        plain.clear()

    for line in stdout.splitlines():
        event = None
        if line.lstrip().startswith("{"):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                pass
        if not isinstance(event, dict):
            plain.append(line)
            continue
        flush_plain()
        for row in _events(event):
            key = row["id"]
            if key and key in positions:
                index = positions[key]
                if row["summary"] == "工具结果":
                    previous = rows[index]
                    row["summary"] = previous["summary"]
                    row["detail"] = previous["detail"] + "\n\n" + row["detail"]
                rows[index] = row
            else:
                if key:
                    positions[key] = len(rows)
                rows.append(row)
    flush_plain()
    return rows
