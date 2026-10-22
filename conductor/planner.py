"""DAG cycle detection and ready-set calculation. Edges point from blocker to blocked."""

from __future__ import annotations


def find_cycle(nodes: list[str], edges: list[tuple[str, str]]) -> list[str] | None:
    adjacent: dict[str, list[str]] = {node: [] for node in nodes}
    for src, dst in edges:
        adjacent.setdefault(src, []).append(dst)
        adjacent.setdefault(dst, [])
    color = {node: 0 for node in adjacent}
    stack: list[str] = []
    found: list[str] = []

    def walk(node: str) -> bool:
        color[node] = 1
        stack.append(node)
        for nxt in adjacent.get(node, []):
            if color.get(nxt, 0) == 0:
                if walk(nxt):
                    return True
            elif color.get(nxt) == 1:
                start = stack.index(nxt)
                found.extend(stack[start:] + [nxt])
                return True
        stack.pop()
        color[node] = 2
        return False

    for node in list(adjacent):
        if color[node] == 0 and walk(node):
            return found
    return None


def blocking_sources(task_id: str, edges: list[dict]) -> list[str]:
    return [
        edge["from_task"]
        for edge in edges
        if edge["to_task"] == task_id and edge["edge_type"] == "blocks"
    ]


def ready_ids(tasks: list[dict], edges: list[dict]) -> list[str]:
    accepted = {task["task_id"] for task in tasks if task["status"] == "accepted"}
    ready: list[str] = []
    for task in tasks:
        if task["status"] not in {"pending", "ready"}:
            continue
        sources = blocking_sources(task["task_id"], edges)
        if all(source in accepted for source in sources):
            ready.append(task["task_id"])
    return ready


def topo_sort(tasks: list[dict], edges: list[dict]) -> list[str]:
    ids = [task["task_id"] for task in tasks]
    incoming = {task_id: 0 for task_id in ids}
    outgoing: dict[str, list[str]] = {task_id: [] for task_id in ids}
    for edge in edges:
        if edge["edge_type"] != "blocks":
            continue
        src, dst = edge["from_task"], edge["to_task"]
        if src not in outgoing or dst not in incoming:
            continue
        outgoing[src].append(dst)
        incoming[dst] += 1
    queue = [task_id for task_id, count in incoming.items() if count == 0]
    ordered: list[str] = []
    while queue:
        node = queue.pop(0)
        ordered.append(node)
        for nxt in outgoing[node]:
            incoming[nxt] -= 1
            if incoming[nxt] == 0:
                queue.append(nxt)
    if len(ordered) != len(ids):
        return ordered
    return ordered
