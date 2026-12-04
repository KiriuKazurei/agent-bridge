"""Local loopback HTTP API server for the Agent Bridge Qt/Rust desktop app."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from conductor import __version__
from conductor.errors import BridgeError
from conductor.executors import ExecutorManager
from conductor.mcp_deploy import install_mcp_host, mcp_status, probe_mcp_server, uninstall_mcp_host
from conductor.probe import ActiveProbe
from conductor.progress import output_events
from conductor.projects import list_recent_projects, record_project
from conductor.store import BridgeStore
from conductor.version_manager import VersionManager


class BridgeBackend:
    """In-process backend wiring SQLite store, executors, active probe, MCP deployment, and version management."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        probe_interval: float = 3.0,
        cli_runner=None,
        mcp_overrides=None,
        version_manager: VersionManager | None = None,
    ):
        self.project_path = Path(project_path).resolve()
        record_project(self.project_path, source="desktop")
        self.store = BridgeStore(self.project_path)
        self.executors = ExecutorManager(self.store, cli_runner=cli_runner)
        self.probe = ActiveProbe(self.store, interval=probe_interval)
        self.mcp_overrides = mcp_overrides
        self.versions = version_manager or VersionManager()
        self._cleanup_stop = threading.Event()
        self._cleanup_thread: threading.Thread | None = None

    def start(self) -> None:
        self.probe.sample()
        self.probe.start()
        self.versions.cleanup_expired_backups()
        if self._cleanup_thread is None or not self._cleanup_thread.is_alive():
            self._cleanup_stop.clear()
            self._cleanup_thread = threading.Thread(
                target=self._cleanup_loop,
                name="version-backup-cleanup",
                daemon=True,
            )
            self._cleanup_thread.start()

    def _cleanup_loop(self) -> None:
        while not self._cleanup_stop.wait(1800.0):
            try:
                self.versions.cleanup_expired_backups()
            except Exception:
                pass

    def close(self) -> None:
        self._cleanup_stop.set()
        self.probe.close()

    def state_payload(self) -> dict[str, Any]:
        probe = self.probe.latest()
        tasks = self.store.list_tasks(limit=200)
        return {
            "project": str(self.project_path),
            "recent_projects": list_recent_projects(),
            "service": {
                "pid": os.getpid(),
                "version": __version__,
                "timestamp": time.time(),
            },
            "tasks": tasks,
            "probe": probe,
            "routes": self.store.build_routes(limit=150),
            "defaults": self.store.get_executor_defaults(),
            "executors": self.executors.availability(),
            "mcp": mcp_status(self.mcp_overrides),
        }

    def handle_get(self, path: str, qs: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        if path == "/api/state":
            return 200, self.state_payload()
        if path == "/api/task/logs":
            task_id = (qs.get("id") or [""])[0]
            tail = int((qs.get("tail") or ["400"])[0] or 400)
            logs = self.executors.read_logs(task_id, tail_lines=tail)
            logs["events"] = output_events(logs["stdout"])
            probe = self.probe.latest()
            logs["probe"] = probe.get("executors", {}).get(task_id)
            return 200, logs
        if path == "/api/models":
            host = (qs.get("host") or [""])[0]
            provider = (qs.get("provider") or [""])[0]
            include_hidden = (qs.get("include_hidden") or ["0"])[0] in {"1", "true", "yes"}
            fetch_remote = (qs.get("fetch_remote") or ["0"])[0] in {"1", "true", "yes"}
            return 200, self.executors.list_models(
                host=host,
                provider=provider,
                include_hidden=include_hidden,
                fetch_remote=fetch_remote,
            )
        if path == "/api/mcp/status":
            return 200, mcp_status(self.mcp_overrides)
        if path == "/api/versions":
            return 200, self.versions.snapshot(ensure_local=True)
        if path == "/api/health":
            return 200, {"ok": True, "pid": os.getpid(), "version": __version__}
        return 404, {"error": "not_found", "message": f"未知接口: {path}"}

    def handle_post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path == "/api/tasks/dispatch":
            record_project(self.project_path, source="panel_dispatch")
            task = self.executors.dispatch(
                prompt=str(body.get("prompt", "")),
                executor_host=str(body.get("executor", "")),
                title=str(body.get("title", "")),
                mode=str(body.get("mode", "auto")),
                model=str(body.get("model", "")),
                provider=str(body.get("provider", "")),
                reasoning_effort=str(body.get("reasoning_effort", "")),
                sandbox=str(body.get("sandbox", "")),
                cwd=str(body.get("cwd", "")),
                caller_host=str(body.get("caller_host", "gui")),
                caller_model=str(body.get("caller_model", "Desktop GUI")),
                caller_session_id=str(body.get("caller_session_id", "")),
                lifecycle=str(body.get("lifecycle") or "detached"),
            )
            return 200, {"ok": True, "task": task}
        if path == "/api/tasks/cancel":
            task = self.executors.cancel(str(body.get("task_id", "")))
            self.probe.sample()
            return 200, {"ok": True, "task": task}
        if path == "/api/tasks/rerun":
            task = self.executors.rerun(
                str(body.get("task_id", "")),
                executor_host=body.get("executor_host") or None,
                mode=body.get("mode") or None,
                model=body.get("model"),
                provider=body.get("provider"),
                reasoning_effort=body.get("reasoning_effort"),
                lifecycle=str(body.get("lifecycle") or "detached"),
            )
            return 200, {"ok": True, "task": task}
        if path == "/api/tasks/delete":
            removed = self.store.delete_task(str(body.get("task_id", "")))
            return 200, {"ok": True, "removed": removed}
        if path == "/api/probe/refresh":
            return 200, {"ok": True, "probe": self.probe.sample()}
        if path == "/api/routing/defaults":
            host = str(body.get("host", "")).strip().lower()
            if host not in {"antigravity", "cursor", "codex", "claude"}:
                raise BridgeError("invalid_args", f"不支持的执行端: {host}")
            saved = self.store.set_executor_default(
                host,
                model=str(body.get("model", "")),
                provider=str(body.get("provider", "")),
                reasoning_effort=str(body.get("reasoning_effort", "")),
                mode=str(body.get("mode", "auto")),
            )
            return 200, {"ok": True, "saved": saved, "defaults": self.store.get_executor_defaults()}
        if path == "/api/mcp/install":
            receipt = install_mcp_host(str(body.get("host", "")), overrides=self.mcp_overrides)
            return 200, {"ok": True, "receipt": receipt, "mcp": mcp_status(self.mcp_overrides)}
        if path == "/api/mcp/uninstall":
            receipt = uninstall_mcp_host(str(body.get("host", "")), overrides=self.mcp_overrides)
            return 200, {"ok": True, "receipt": receipt, "mcp": mcp_status(self.mcp_overrides)}
        if path == "/api/mcp/probe":
            return 200, {"ok": True, "probe": probe_mcp_server()}
        if path == "/api/versions/check":
            check_remote = bool(body.get("check_remote", True))
            return 200, {"ok": True, "versions": self.versions.start_async_check(check_remote=check_remote)}
        if path == "/api/versions/update":
            job = self.versions.start_update(str(body.get("id", "")))
            return 200, {"ok": True, "job": job, "versions": self.versions.snapshot()}
        if path == "/api/versions/rollback":
            job = self.versions.start_rollback(str(body.get("id", "")))
            return 200, {"ok": True, "job": job, "versions": self.versions.snapshot()}
        if path == "/api/versions/cleanup":
            result = self.versions.cleanup_expired_backups()
            return 200, {"ok": True, "cleanup": result, "versions": self.versions.snapshot()}
        return 404, {"error": "not_found", "message": f"未知接口: {path}"}


def make_http_server(
    backend: BridgeBackend,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str | None = None,
) -> tuple[ThreadingHTTPServer, str]:
    auth_token = token or secrets.token_hex(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            return header == f"Bearer {auth_token}"

        def do_GET(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized", "message": "缺少或无效的访问令牌"})
                return
            parsed = urlparse(self.path)
            try:
                status, payload = backend.handle_get(parsed.path, parse_qs(parsed.query))
            except BridgeError as exc:
                status, payload = 400, {"error": exc.code, "message": exc.message}
            except Exception as exc:
                status, payload = 500, {"error": "internal_error", "message": str(exc)}
            self._send_json(status, payload)

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized", "message": "缺少或无效的访问令牌"})
                return
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(min(length, 1024 * 1024)) if length > 0 else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
                if not isinstance(body, dict):
                    raise BridgeError("invalid_args", "请求体必须是 JSON 对象")
                status, payload = backend.handle_post(parsed.path, body)
            except BridgeError as exc:
                status, payload = 400, {"error": exc.code, "message": exc.message}
            except ValueError as exc:
                status, payload = 400, {"error": "invalid_json", "message": f"JSON 解析失败: {exc}"}
            except Exception as exc:
                status, payload = 500, {"error": "internal_error", "message": str(exc)}
            self._send_json(status, payload)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server, auth_token


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Agent Bridge v2 Local Panel API Server")
    parser.add_argument("--project", default=os.getcwd(), help="Project directory")
    parser.add_argument("--port", type=int, default=0, help="Port to bind (0 for ephemeral)")
    parser.add_argument("--desktop", action="store_true", help="Enable desktop parent stdin lifecycle handshake")
    args = parser.parse_args(argv)

    backend = BridgeBackend(args.project)
    backend.start()
    server, token = make_http_server(backend, port=args.port)
    actual_port = server.server_address[1]

    # Exact two-line handshake expected by desktop/src/lib.rs
    sys.stdout.write(f"http://127.0.0.1:{actual_port}\n{token}\n")
    sys.stdout.flush()

    if args.desktop:
        def _watch_parent():
            try:
                sys.stdin.read()
            except Exception:
                pass
            server.shutdown()

        threading.Thread(target=_watch_parent, name="stdin-watcher", daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        backend.close()


if __name__ == "__main__":
    main()
