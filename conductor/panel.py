"""Loopback task panel and optional native desktop approval service."""
from __future__ import annotations

import argparse
import hmac
import json
import secrets
import sys
import os
import threading
import re
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlparse, parse_qs

from conductor.context import BrainContext
from conductor.gateway import build_gateway
from conductor.errors import ConductorError
from conductor.workbench import build_workbench
from conductor.mcp_reload import host_homes, reload_registered_mcp
from conductor.runtime import request_project_restart
from conductor.session_transfer import read_session, inspect_transfer, export_transfer, TransferError
from conductor.connections import connection_snapshot, probe_connection
from conductor.native_sessions import discover_sessions, queue_import, queue_bridge, operation_status, reconcile_session_operations


def _session_transfer(gateway, operation, data):
    required = {"source_path", "target"}
    allowed = required | {"harness", "leaf_id"}
    if operation == "export":
        required |= {"expected_sha256", "request_id"}
        allowed |= required
    if not required <= set(data) or set(data) - allowed:
        raise ValueError("invalid session transfer fields")
    if not isinstance(data["source_path"], str) or not Path(data["source_path"]).is_absolute():
        raise ValueError("source_path must be an explicitly selected absolute file")
    if data.get("leaf_id") is not None and not isinstance(data["leaf_id"], str):
        raise ValueError("leaf_id must be a string")
    try:
        bundle = read_session(data["source_path"], harness=data.get("harness", "auto"), leaf_id=data.get("leaf_id") or None)
        report = inspect_transfer(bundle, data["target"])
        if operation == "inspect":
            preview = [{**node, "text": node["text"][:4000], "preview_truncated": len(node["text"]) > 4000}
                       for node in bundle["messages"][:40]]
            return {"report": report, "messages": preview,
                    "preview_limited": len(bundle["messages"]) > 40 or any(n["preview_truncated"] for n in preview)}
        if bundle["source"]["sha256"] != data["expected_sha256"]:
            raise ConductorError("source_changed", "源会话已变化，请重新检查预览后导出")
        request_id = data["request_id"]
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", request_id):
            raise ValueError("invalid transfer request_id")
        root = gateway.ledger.root / "session-transfers"
        output = root / request_id
        if root.is_symlink() or output.is_symlink() or not output.resolve().is_relative_to(gateway.ledger.root.resolve()):
            raise ConductorError("transfer_path_rejected", "交接包目录不能重定向到项目账本以外")
        if output.exists():
            saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
            if saved.get("source") != report["source"] or saved.get("target") != report["target"]:
                raise ConductorError("transfer_conflict", "同一操作 ID 不能导出不同源或目标")
            report = saved
        else:
            report = export_transfer(bundle, output, target=data["target"])
        return {"report": report, "output_path": str(output)}
    except (TransferError, OSError) as exc:
        raise ConductorError("session_transfer_invalid", str(exc)) from exc


def _process_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE; no mutation.
        if not handle:
            return ctypes.get_last_error() != 87  # Unknown/access denied is not proof of exit.
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _publish_desktop(ledger, descriptor, value):
    # Reuse the ledger's cross-process transaction to serialize competing starts.
    with ledger.configuration_guard():
        if descriptor.exists():
            previous = json.loads(descriptor.read_text(encoding="utf-8"))
            if _process_running(previous["pid"]):
                raise ConductorError("desktop_running", "该项目已有桌面服务，不能接管仍在运行的实例")
            descriptor.replace(descriptor.with_name("approval-bridge.stale.json"))
        with descriptor.open("x", encoding="utf-8") as stream:
            json.dump(value, stream)


def create_server(gateway, port: int = 0, token: str | None = None, *, desktop=False):
    token = token or secrets.token_urlsafe(32)
    lock = threading.RLock()
    plugin_token = secrets.token_urlsafe(32) if desktop else None
    human_token = secrets.token_urlsafe(32) if desktop else None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, status, data, content_type="application/json; charset=utf-8"):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            # Check Host even on HTML to prevent DNS rebinding.
            if self.headers.get("Host") not in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
                return self.send(403, {"error": "host_rejected"})
            parsed = urlparse(self.path)
            if parsed.path == "/":
                return self.send(200, files("conductor").joinpath("web/index.html").read_bytes(), "text/html; charset=utf-8")
            auth = self.headers.get("Authorization", "")
            role = self.role(auth)
            if not role:
                return self.send(401, {"error": "unauthorized"})
            try:
                with lock:
                    if parsed.path == "/api/approval/context":
                        return self.send(200, gateway.approvals.context(parse_qs(parsed.query).get("native_session_id", [""])[0]))
                    if parsed.path == "/api/approval":
                        return self.send(200, gateway.approvals.get(parse_qs(parsed.query).get("id", [""])[0]))
                    if role == "plugin":
                        return self.send(403, {"error": "plugin_scope_only"})
                    if parsed.path == "/api/approvals":
                        return self.send(200, {"approvals": gateway.approvals.list()})
                    if parsed.path == "/api/connections":
                        return self.send(200, connection_snapshot(gateway))
                    if parsed.path == "/api/sessions":
                        result = discover_sessions(gateway.context.project_path, all_projects=parse_qs(parsed.query).get('scope') == ['all'])
                        result['config_revision'] = gateway.config.revision
                        result['route'] = {'provider': gateway.config.dsh_provider, 'model': gateway.config.dsh_model,
                                           'dsh_session_id': gateway.config.dsh_session_id}
                        marker = gateway.ledger.root / 'session-bridge.json'
                        selected = json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {}
                        result['route']['codex_session_id'] = selected.get('codex_session_id', '') if selected.get('native_session_id') == gateway.config.dsh_session_id else ''
                        return self.send(200, result)
                    if parsed.path == "/api/state":
                        graph = gateway.graph_get()
                        approval_items = gateway.approvals.list()
                        return self.send(200, {"graph": graph, "workbench": build_workbench(gateway, graph, approval_items), "capabilities": gateway.describe(),
                            "approvals": approval_items, "project": str(gateway.context.project_path),
                            "service": {"pid": os.getpid()}, "connections": connection_snapshot(gateway),
                            "dsh": {"parent_session_id": gateway.config.dsh_session_id,
                                    "provider": gateway.config.dsh_provider, "model": gateway.config.dsh_model}})
                    if parsed.path == "/api/task":
                        task_id = parse_qs(parsed.query).get("id", [""])[0]
                        gateway.status(task_id)
                        task = gateway._require_task(task_id)
                        latest = gateway.ledger.latest_delivery(task_id)
                        return self.send(200, {"task": task, "runtime": gateway._public_task(task)["runtime"],
                            "attempts": gateway.ledger.list_attempts(task_id),
                            "reviews": gateway.ledger.list_reviews(task_id), "delivery": latest[1] if latest else None})
                return self.send(404, {"error": "not_found"})
            except ConductorError as exc:
                return self.send(409, exc.to_dict())
            except Exception as exc:
                return self.send(503, {"error": "state_unavailable", "message": str(exc)})

        def role(self, auth):
            for name, value in (("read", token), ("plugin", plugin_token), ("human", human_token)):
                if value and hmac.compare_digest(auth, "Bearer " + value):
                    return name
            return None

        def do_POST(self):
            if self.headers.get("Host") not in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
                return self.send(403, {"error": "host_rejected"})
            if self.headers.get("Origin"):
                return self.send(403, {"error": "browser_mutation_rejected"})
            role = self.role(self.headers.get("Authorization", ""))
            route = urlparse(self.path).path
            expected = "human" if route in {"/api/approvals/decide", "/api/runtime/restart", "/api/runtime/reload",
                "/api/session-transfers/inspect", "/api/session-transfers/export", "/api/connections/probe",
                "/api/sessions/import", "/api/sessions/bridge", "/api/sessions/operation"} else "plugin"
            if not desktop or role != expected:
                return self.send(403, {"error": "approval_scope_rejected"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    return self.send(400, {"error": "invalid_body"})
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("body must be an object")
                if route == "/api/connections/probe":
                    if set(data) - {'target', 'session_id'} or data.get('target', 'dsh:desktop') not in {'dsh:desktop', 'codex', 'cursor', 'dsh', 'pi', 'workbuddy'}:
                        raise ValueError("invalid connection probe target")
                    if data.get('session_id') is not None and not isinstance(data['session_id'], str):
                        raise ValueError("session_id must be a string")
                    # Only reads heartbeat files; do not block task/approval observation while waiting.
                    return self.send(200, probe_connection(gateway, target=data.get('target', 'dsh:desktop'), session_id=data.get('session_id')))
                with lock:
                    if route == '/api/sessions/import':
                        if set(data) != {'source_path', 'expected_sha256', 'request_id'}:
                            raise ValueError('expected source_path, expected_sha256 and request_id')
                        result = queue_import(gateway, **data)
                    elif route == '/api/sessions/bridge':
                        if set(data) != {'request_id', 'codex_session_id', 'dsh_session_id', 'provider', 'model', 'expected_revision'}:
                            raise ValueError('invalid bridge selection fields')
                        result = queue_bridge(gateway, **data)
                    elif route == '/api/sessions/operation':
                        if set(data) != {'request_id'}:
                            raise ValueError('expected request_id')
                        result = operation_status(gateway, data['request_id'], apply_bridge=True)
                    elif route in {"/api/session-transfers/inspect", "/api/session-transfers/export"}:
                        result = _session_transfer(gateway, route.rsplit("/", 1)[-1], data)
                    elif route in {"/api/runtime/restart", "/api/runtime/reload"}:
                        if set(data) != {"request_id"}:
                            raise ValueError("expected request_id")
                        if route.endswith("/reload"):
                            cursor_home, codex_home = host_homes()
                            result = reload_registered_mcp(gateway.context.project_path, data["request_id"], cursor_home, codex_home)
                        else:
                            result = request_project_restart(gateway.context.project_path, data["request_id"])
                    elif route == "/api/approvals/request":
                        result = gateway.approvals.submit(data)
                    elif route in {"/api/approvals/ack", "/api/approvals/decide"}:
                        if set(data) != {"approval_id", "fingerprint", "outcome"}:
                            raise ValueError("expected approval_id, fingerprint, outcome")
                        if route.endswith("/decide"):
                            result = gateway.approvals.decide(**data, actor={"kind": "desktop-human"})
                        else:
                            result = gateway.approvals.acknowledge(**data)
                    else:
                        return self.send(404, {"error": "not_found"})
                return self.send(200, result)
            except ConductorError as exc:
                return self.send(409, exc.to_dict())
            except (ValueError, TypeError, KeyError) as exc:
                return self.send(400, {"error": "invalid_body", "message": str(exc)})
            except Exception as exc:
                return self.send(503, {"error": "approval_unavailable", "message": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.plugin_token = plugin_token
    server.human_token = human_token
    return server, token, lock


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args(argv)
    context = BrainContext.create(args.project, host="codex", owner="panel-observer", session_id="panel",
                                  access="project_read_only")
    gateway = build_gateway(context)
    gateway.connect()
    server, token, lock = create_server(gateway, args.port, desktop=args.desktop)
    descriptor = gateway.ledger.root / "approval-bridge.json"
    instance = secrets.token_hex(16)
    if args.desktop:
        # Host discovery for the user's DSH plugin. This token cannot make a human decision.
        _publish_desktop(gateway.ledger, descriptor, {"version": 1, "instance": instance, "pid": os.getpid(),
            "url": f"http://127.0.0.1:{server.server_port}", "token": server.plugin_token})
        # stdin closure means the Rust owner exited; never stop native DSH tasks.
        def owner_closed():
            sys.stdin.buffer.read()
            threading.Thread(target=server.shutdown, daemon=True).start()
        threading.Thread(target=owner_closed, daemon=True).start()
    stop = threading.Event()

    def observe():
        while not stop.wait(1):
            try:
                with lock:
                    gateway._sync_all()
                    reconcile_session_operations(gateway)
            except Exception as exc:
                print(f"observer: {exc}", flush=True)

    observer = threading.Thread(target=observe, daemon=True)
    observer.start()
    print(f"http://127.0.0.1:{server.server_port}/#token={token}", flush=True)
    if args.desktop:
        print(server.human_token, flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()
        observer.join(timeout=3)
        server.server_close()
        gateway.ledger.close()
        if args.desktop:
            try:
                if json.loads(descriptor.read_text(encoding="utf-8"))["instance"] == instance:
                    descriptor.unlink()
            except (OSError, ValueError, KeyError):
                pass


if __name__ == "__main__":
    main()
