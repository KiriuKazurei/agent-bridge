"""Loopback task panel and optional native desktop approval service."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from conductor.bridge_control import BridgeControl
from conductor.connections import connection_snapshot
from conductor.context import BrainContext
from conductor.errors import ConductorError
from conductor.gateway import build_gateway
from conductor.mcp_reload import host_homes
from conductor.media import resolve_safe_path
from conductor.native_sessions import reconcile_session_operations
from conductor.panel_routes import (
    HUMAN_POST_ROUTES,
    build_state_payload,
    handle_locked_post,
    handle_unlocked_get,
    handle_unlocked_post,
    session_transfer as _session_transfer,
)
from conductor.state_hub import StateHub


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
    # The plugin token is what the DSH plugin authenticates with. It is scoped to
    # this project and this process, and it is never handed to a model tool.
    plugin_token = secrets.token_urlsafe(32)
    human_token = secrets.token_urlsafe(32) if desktop else None
    bridge = BridgeControl(gateway, plugin_token=plugin_token)
    state_hub = StateHub()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, status, data, content_type="application/json; charset=utf-8", extra_headers=None):
            if status == 304:
                self.send_response(304)
                self.send_header("Cache-Control", "no-store")
                for key, val in (extra_headers or {}).items():
                    self.send_header(key, val)
                self.end_headers()
                return
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            for key, val in (extra_headers or {}).items():
                self.send_header(key, val)
            self.end_headers()
            self.wfile.write(body)

        def _stream_events(self, qs):
            try:
                since = int(qs.get("since_version", ["0"])[0])
            except ValueError:
                since = 0
            once = qs.get("once") == ["1"]
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close" if once else "keep-alive")
            self.end_headers()
            try:
                current = state_hub.version
                init_line = f"event: ready\ndata: {json.dumps({'state_version': current})}\n\n"
                self.wfile.write(init_line.encode("utf-8"))
                self.wfile.flush()
                if once:
                    return
                last_seen = max(since, current)
                while True:
                    new_ver, evt = state_hub.wait_for_change(last_seen, timeout=15.0)
                    if state_hub._closed:
                        break
                    if evt is not None and new_ver > last_seen:
                        last_seen = new_ver
                        chunk = f"event: {evt.get('type', 'state_changed')}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                        self.wfile.write(chunk.encode("utf-8"))
                    else:
                        self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def do_GET(self):
            # Check Host even on HTML to prevent DNS rebinding.
            if self.headers.get("Host") not in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }:
                return self.send(403, {"error": "host_rejected"})
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path == "/":
                return self.send(
                    200,
                    files("conductor").joinpath("web/index.html").read_bytes(),
                    "text/html; charset=utf-8",
                )
            auth = self.headers.get("Authorization", "")
            if not auth and parsed.path == "/api/events" and qs.get("token"):
                auth = "Bearer " + qs["token"][0]
            role = self.role(auth)
            if not role:
                return self.send(401, {"error": "unauthorized"})
            if parsed.path.startswith("/api/bridge/v1/"):
                # Long-polled command reads must not hold the shared panel lock.
                result = bridge.handle_get(parsed.path, qs, role)
                if result is None:
                    return self.send(404, {"error": "not_found"})
                return self.send(result[0], result[1])
            if parsed.path == "/api/events":
                if role == "plugin":
                    return self.send(403, {"error": "plugin_scope_only"})
                return self._stream_events(qs)
            try:
                if role != "plugin":
                    unlocked = handle_unlocked_get(gateway, parsed.path, qs)
                    if unlocked is not None:
                        return self.send(unlocked[0], unlocked[1])
                with lock:
                    if parsed.path == "/api/approval/context":
                        return self.send(200, gateway.approvals.context(qs.get("native_session_id", [""])[0]))
                    if parsed.path == "/api/approval":
                        return self.send(200, gateway.approvals.get(qs.get("id", [""])[0]))
                    if role == "plugin":
                        return self.send(403, {"error": "plugin_scope_only"})
                    if parsed.path == "/api/approvals":
                        return self.send(200, {"approvals": gateway.approvals.list()})
                    if parsed.path == "/api/connections":
                        fresh = qs.get("fresh") == ["1"]
                        return self.send(200, connection_snapshot(gateway, use_cache=not fresh))
                    if parsed.path == "/api/artifact":
                        return self._serve_artifact(qs)
                    if parsed.path == "/api/state":
                        fresh = qs.get("fresh") == ["1"]
                        payload = build_state_payload(gateway, use_connection_cache=not fresh)
                        version, _ = state_hub.observe_payload(payload)
                        etag = f'"v{version}"'
                        inm = (self.headers.get("If-None-Match") or "").strip()
                        if inm and inm == etag:
                            return self.send(304, b"", extra_headers={"ETag": etag})
                        since_raw = qs.get("since_version", [""])[0]
                        if since_raw.isdigit() and int(since_raw) == version:
                            return self.send(
                                200,
                                {"unchanged": True, "state_version": version, "checked_at": time.time(),
                                 "connections": payload["connections"]},
                                extra_headers={"ETag": etag},
                            )
                        payload["state_version"] = version
                        return self.send(200, payload, extra_headers={"ETag": etag})
                    if parsed.path == "/api/task":
                        task_id = qs.get("id", [""])[0]
                        gateway.status(task_id)
                        task = gateway._require_task(task_id)
                        attempts = gateway.ledger.list_attempts(task_id)
                        deliveries = gateway.ledger.list_task_deliveries(task_id)
                        current_delivery = deliveries[0]["delivery"] if (
                            attempts and deliveries and deliveries[0]["attempt_id"] == attempts[-1]["attempt_id"]
                        ) else None
                        return self.send(
                            200,
                            {
                                "task": task,
                                "runtime": gateway._public_task(task)["runtime"],
                                "attempts": attempts,
                                "reviews": gateway.ledger.list_reviews(task_id),
                                "delivery": current_delivery,
                                "deliveries": deliveries,
                            },
                        )
                return self.send(404, {"error": "not_found"})
            except ConductorError as exc:
                return self.send(409, exc.to_dict())
            except Exception as exc:
                return self.send(503, {"error": "state_unavailable", "message": str(exc)})

        def _serve_artifact(self, qs):
            task_id = qs.get("task_id", [""])[0]
            attempt_id = qs.get("attempt_id", [""])[0]
            artifact_id = qs.get("artifact_id", [""])[0]
            if not (task_id and attempt_id and artifact_id):
                return self.send(400, {"error": "invalid_args", "message": "缺少 task_id、attempt_id 或 artifact_id"})
            delivery = gateway.ledger.get_delivery_by_attempt(attempt_id)
            if not delivery or delivery.get("task_id") != task_id:
                return self.send(404, {"error": "not_found"})
            art = next((item for item in delivery.get("artifacts", []) if item.get("artifact_id") == artifact_id), None)
            if art is None:
                return self.send(404, {"error": "not_found"})
            attempt = next((a for a in gateway.ledger.list_attempts(task_id) if a["attempt_id"] == attempt_id), None)
            runtime = json.loads((attempt or {}).get("runtime_json") or "{}")
            roots = [gateway.context.project_path]
            if runtime.get("cwd"):
                roots.append(Path(runtime["cwd"]))
            path = resolve_safe_path(art["path"], roots)
            if not path.is_file():
                return self.send(404, {"error": "artifact_missing"})
            total = path.stat().st_size
            mime = art.get("mime_type") or "application/octet-stream"
            range_header = self.headers.get("Range")
            start, end, status = 0, total - 1, 200
            if range_header and range_header.startswith("bytes="):
                spec = range_header[6:].split(",", 1)[0].strip()
                if "-" in spec:
                    s_part, e_part = spec.split("-", 1)
                    start = int(s_part) if s_part else max(0, total - int(e_part))
                    end = int(e_part) if (s_part and e_part) else total - 1
                    end = min(end, total - 1)
                    if start < 0 or start > end or start >= total:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    status = 206
            length = (end - start + 1) if total > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def role(self, auth):
            for name, value in (("read", token), ("plugin", plugin_token), ("human", human_token)):
                if value and hmac.compare_digest(auth, "Bearer " + value):
                    return name
            return None

        def bridge_post(self, route, role):
            def refuse(status, code, message, details=None):
                return self.send(
                    status,
                    {
                        "ok": False,
                        "request_id": None,
                        "error": {
                            "code": code,
                            "message": message,
                            "source": "conductor",
                            "retryable": False,
                            "retry_at": None,
                            "details": details,
                        },
                    },
                )

            if role is None:
                return refuse(401, "unauthorized", "缺少有效令牌")
            limit = bridge.body_limit(route)
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                size = -1
            if size <= 0:
                return refuse(400, "invalid_args", "需要 JSON 请求体")
            if size > limit:
                self.close_connection = True
                return refuse(413, "invalid_args", f"请求体超过 {limit} 字节", {"bytes": size, "limit": limit})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return refuse(400, "invalid_args", "Content-Type 必须是 application/json")
            result = bridge.handle_post(route, self.rfile.read(size), role)
            if result is None:
                return self.send(404, {"error": "not_found"})
            if 200 <= result[0] < 300:
                state_hub.bump("bridge_event")
            return self.send(result[0], result[1])

        def do_POST(self):
            if self.headers.get("Host") not in {
                f"127.0.0.1:{self.server.server_port}",
                f"localhost:{self.server.server_port}",
            }:
                return self.send(403, {"error": "host_rejected"})
            if self.headers.get("Origin"):
                return self.send(403, {"error": "browser_mutation_rejected"})
            role = self.role(self.headers.get("Authorization", ""))
            route = urlparse(self.path).path
            if route.startswith("/api/bridge/v1/"):
                return self.bridge_post(route, role)
            expected = "human" if route in HUMAN_POST_ROUTES else "plugin"
            if not desktop or role != expected:
                return self.send(403, {"error": "approval_scope_rejected"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    return self.send(400, {"error": "invalid_body"})
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("body must be an object")
                unlocked = handle_unlocked_post(gateway, route, data)
                if unlocked is not None:
                    state_hub.bump("probe_completed")
                    return self.send(unlocked[0], unlocked[1])
                with lock:
                    result = handle_locked_post(gateway, route, data)
                    if result is None:
                        return self.send(404, {"error": "not_found"})
                state_hub.bump("mutation", {"route": route})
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
    server.bridge = bridge
    server.state_hub = state_hub
    return server, token, lock


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args(argv)
    context = BrainContext.create(
        args.project,
        host="codex",
        owner="panel-observer",
        session_id="panel",
        access="project_read_only",
    )
    gateway = build_gateway(context)
    gateway.connect()
    server, token, lock = create_server(gateway, args.port, desktop=args.desktop)
    descriptor = gateway.ledger.root / "approval-bridge.json"
    instance = secrets.token_hex(16)
    if args.desktop:
        # Host discovery for the user's DSH plugin. This token cannot make a human decision.
        _publish_desktop(
            gateway.ledger,
            descriptor,
            {
                "version": 1,
                "instance": instance,
                "pid": os.getpid(),
                "url": f"http://127.0.0.1:{server.server_port}",
                "token": server.plugin_token,
            },
        )

        # stdin closure means the Rust owner exited; never stop native DSH tasks.
        def owner_closed():
            sys.stdin.buffer.read()
            server.state_hub.close()
            threading.Thread(target=server.shutdown, daemon=True).start()

        threading.Thread(target=owner_closed, daemon=True).start()
    server.bridge.publish_discovery(f"http://127.0.0.1:{server.server_port}")
    stop = threading.Event()

    def observe():
        while not stop.wait(1):
            try:
                with lock:
                    gateway._sync_all()
                    reconcile_session_operations(gateway)
                    payload = build_state_payload(gateway, use_connection_cache=True)
                server.state_hub.observe_payload(payload)
            except Exception as exc:
                print(f"observer: {exc}", flush=True)

    observer = threading.Thread(target=observe, daemon=True)
    gateway.agent_probe.desktop = args.desktop
    gateway.agent_probe.start()
    observer.start()
    print(f"http://127.0.0.1:{server.server_port}/#token={token}", flush=True)
    if args.desktop:
        print(server.human_token, flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()
        gateway.agent_probe.close()
        server.state_hub.close()
        observer.join(timeout=3)
        server.bridge.remove_discovery()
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
