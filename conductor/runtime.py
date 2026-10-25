"""Project-scoped restart signals; no task, approval, or budget mutations."""
from pathlib import Path
import json
import os
import tempfile
import uuid

from conductor.models import check_request_id, utcnow
from conductor.idempotency import IdempotencyStore
from conductor.ledger import Ledger


RUNTIME_TOOLS = [
    ("conductor_restart", "重启当前 Conductor 工作进程并重新加载代码，保留 MCP 连接、项目/主控身份及账本；不取消或重派原生任务。相同 request_id 不重复重启。", {
        "request_id": {"type": "string"}}, ["request_id"]),
    ("conductor_runtime_tools", "读取当前工作进程的最新工具目录；重启后用于发现新增工具，无须依赖宿主缓存刷新。", {}, []),
    ("conductor_runtime_call", "按最新运行时 schema 调用指定 Conductor 业务工具；用于宿主尚未刷新目录的新增工具。保留原工具的参数校验、项目绑定、所有权、审批和幂等规则。", {
        "name": {"type": "string"}, "arguments": {"type": "object"}}, ["name", "arguments"]),
]
RUNTIME_NAMES = {item[0] for item in RUNTIME_TOOLS}


def restart_generation(project) -> str:
    if not project:
        return ""
    path = Path(project) / ".conductor/runtime-restart.json"
    try:
        if path.is_symlink() or path.stat().st_size > 16384:
            return ""
        value = json.loads(path.read_text(encoding="utf-8"))["generation"]
        return value if isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value) else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def request_project_restart(project, request_id: str) -> dict:
    check_request_id(request_id)
    ledger = Ledger(project)
    def publish():
        value = {"request_id": request_id, "generation": uuid.uuid4().hex, "created_at": utcnow(), "requested_by_pid": os.getpid()}
        fd, temporary = tempfile.mkstemp(prefix=".runtime-restart-", dir=ledger.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, ledger.root / "runtime-restart.json")
        finally:
            Path(temporary).unlink(missing_ok=True)
        return value
    try:
        return IdempotencyStore(ledger, "runtime-restart").run("restart", request_id, {}, publish)
    finally:
        ledger.close()
