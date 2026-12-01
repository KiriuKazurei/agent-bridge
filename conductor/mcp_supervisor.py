"""Stable stdio connection with a replaceable, project-bound business worker."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from conductor.errors import ConductorError
from conductor.models import check_request_id
from conductor.config import load_or_create_config
from conductor.runtime import RUNTIME_NAMES, restart_generation


def worker_import_paths() -> list[str]:
    """Paths a fresh interpreter can import. Finder objects do not survive repr."""
    root = str(Path(__file__).resolve().parents[1])
    paths = [root]
    for item in sys.path:
        if isinstance(item, str) and item and item not in paths:
            paths.append(item)
    return paths


class Supervisor:
    def __init__(self, arguments):
        self.arguments = arguments
        self.worker = None
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.initialize = None
        self.binding = None
        self.identity = None
        self.effective_revision = None
        self.non_route_policy = None
        self.project = None
        self.connected = False
        self.generation = ""
        self.observed_generation = ""
        self.restart_count = 0
        self.restart_results = {}
        self.restart_error = None
        self._serial = 0
        self._start()
        self.watcher = threading.Thread(target=self._watch, daemon=True)
        self.watcher.start()

    def _start(self):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        # Windows venv python.exe is a launcher. Own the real interpreter so a
        # timeout/crash cannot leave an untracked business worker behind.
        executable = getattr(sys, "_base_executable", sys.executable) if os.name == "nt" else sys.executable
        bootstrap = "import runpy,sys;sys.path[:0]=" + repr(worker_import_paths()) + ";runpy.run_module('conductor.mcp_server',run_name='__main__')"
        self.worker = subprocess.Popen([executable, "-u", "-c", bootstrap, *self.arguments, "--worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr, creationflags=flags)
        self.responses = queue.Queue()
        def read(process, responses):
            try:
                for line in process.stdout:
                    responses.put(json.loads(line))
            except Exception as exc:
                responses.put(exc)
            finally:
                responses.put(None)
        threading.Thread(target=read, args=(self.worker, self.responses), daemon=True).start()

    def _close_worker(self):
        if self.worker is None:
            return
        process, self.worker = self.worker, None
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Only our business worker; it does not own native DSH/Herdr processes.
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()

    def _request(self, method, params=None):
        if self.worker is None or self.worker.poll() is not None:
            raise ConductorError("worker_unavailable", "Conductor 工作进程已退出；调用 conductor_restart 恢复，不重发未知业务操作")
        self._serial += 1
        message = {"jsonrpc": "2.0", "id": self._serial, "method": method}
        if params is not None:
            message["params"] = params
        try:
            self.worker.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            self.worker.stdin.flush()
            result = self.responses.get(timeout=65)
        except (OSError, queue.Empty) as exc:
            self._close_worker()
            raise ConductorError("worker_unavailable", "工作进程响应中断，执行结果可能未知；不自动重放，先恢复连接并检查原尝试") from exc
        if not isinstance(result, dict) or result.get("id") != message["id"]:
            self._close_worker()
            raise ConductorError("worker_unavailable", "工作进程连接已中断；业务操作不自动重放")
        return result

    def _call(self, name, arguments):
        return self._request("tools/call", {"name": name, "arguments": arguments})["result"]

    @staticmethod
    def _payload(result):
        value = json.loads(result["content"][0]["text"])
        if result.get("isError"):
            raise ConductorError(value["error"], value.get("message", "工作进程恢复失败"))
        return value

    def status(self):
        return {"supervisor_pid": os.getpid(), "worker_pid": self.worker.pid if self.worker else None,
                "restart_count": self.restart_count, "generation": self.generation,
                "restart_error": self.restart_error, "restart_supported": True}

    def _remember_revision(self, revision):
        if revision == self.effective_revision and self.non_route_policy is not None:
            return
        self.effective_revision = revision
        self.non_route_policy = None
        try:
            config = load_or_create_config(self.project / ".conductor/config.toml")
            if config.revision == revision:
                self.non_route_policy = config.non_route_policy()
        except (OSError, ValueError):
            pass

    def _restart(self, generation=None):
        target_generation = restart_generation(self.project) if generation is None else generation
        previous = self.worker.pid if self.worker else None
        replacing = False
        try:
            if self.connected:
                if self.worker is not None and self.worker.poll() is None:
                    current = self._payload(self._call("conductor_describe", {}))
                    self._remember_revision(current["configuration"]["effective_revision"])
                    if current["configuration"]["stale"]:
                        current = self._payload(self._call("conductor_config_reload", {}))
                        self._remember_revision(current["configuration"]["effective_revision"])
                else:
                    config = load_or_create_config(self.project / ".conductor/config.toml")
                    if config.revision != self.effective_revision:
                        if config.non_route_policy() != self.non_route_policy:
                            raise ConductorError("config_stale", "工作进程退出后其他执行策略已变化；请先恢复该策略")
                        self.effective_revision = config.revision
            self._close_worker()
            replacing = True
            self._start()
            if self.initialize is not None:
                self._request("initialize", self.initialize)
            if self.connected:
                restored = self._payload(self._call("conductor_connect", self.binding or {}))
                if restored != self.identity:
                    raise ConductorError("binding_mismatch", "重启后的项目、主控身份或访问权限不一致")
                current = self._payload(self._call("conductor_describe", {}))
                if (current["configuration"]["stale"] or current["configuration"]["effective_revision"] != self.effective_revision):
                    raise ConductorError("config_stale", "重启过程中配置发生变化，停止恢复，不自动派发")
            self.generation = self.observed_generation = target_generation
            self.restart_count += 1
            self.restart_error = None
        except Exception as exc:
            self.restart_error = str(exc)
            if replacing:
                self._close_worker()
            raise ConductorError("restart_failed", "工作进程重启失败，可修正配置/代码后使用新的 request_id 重试；" + str(exc)) from exc
        return {**self.status(), "previous_worker_pid": previous, "restarted": True, "binding_preserved": self.connected}

    def _watch(self):
        while not self.stop.wait(0.4):
            with self.lock:
                if self.stop.is_set():
                    return
                generation = restart_generation(self.project)
                if generation and generation != self.observed_generation:
                    self.observed_generation = generation
                    try:
                        self._restart(generation)
                    except Exception as exc:
                        print(f"Conductor restart: {exc}", file=sys.stderr, flush=True)

    def handle(self, message):
        from conductor.mcp_server import _check_arguments, _tool_error, _rpc_error
        with self.lock:
            msg_id, method = message.get("id"), message.get("method")
            if isinstance(method, str) and method.startswith("notifications/"):
                return None
            try:
                if method == "tools/call":
                    params = message.get("params") or {}
                    if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                        raise ConductorError("invalid_args", "tools/call 需要对象参数和工具名称")
                    name, arguments = params.get("name"), params.get("arguments", {})
                    if name in RUNTIME_NAMES:
                        _check_arguments(name, arguments)
                    if name == "conductor_restart":
                        request_id = arguments["request_id"]
                        check_request_id(request_id)
                        if request_id not in self.restart_results:
                            self.restart_results[request_id] = self._restart()
                        result = {"content": [{"type": "text", "text": json.dumps(self.restart_results[request_id])}], "isError": False}
                    elif name == "conductor_runtime_tools":
                        value = {"tools": self._request("tools/list")["result"]["tools"], "runtime": self.status()}
                        result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
                    else:
                        if name == "conductor_runtime_call":
                            name, arguments = arguments["name"], arguments["arguments"]
                            if name in RUNTIME_NAMES:
                                raise ConductorError("invalid_args", "运行时转发仅支持业务工具，不能递归转发控制工具")
                        result = self._call(name, arguments)
                        if name == "conductor_connect" and not result.get("isError"):
                            context = self._payload(result)
                            if not self.connected:
                                self.binding = dict(arguments)
                                self.identity = context
                                self.project = Path(context["project_path"]).resolve()
                                self._remember_revision(self._payload(self._call("conductor_describe", {}))["configuration"]["effective_revision"])
                                self.generation = restart_generation(self.project)
                                self.observed_generation = self.generation
                                self.connected = True
                        if name == "conductor_describe" and not result.get("isError"):
                            payload = self._payload(result)
                            payload["runtime"] = self.status()
                            result["content"][0]["text"] = json.dumps(payload, ensure_ascii=False)
                        if not result.get("isError"):
                            payload = self._payload(result)
                            configuration = payload.get("configuration") if isinstance(payload, dict) else None
                            if configuration and self.connected:
                                self._remember_revision(configuration["effective_revision"])
                    return {"jsonrpc": "2.0", "id": msg_id, "result": result}
                result = self._request(method, message.get("params"))
                result["id"] = msg_id
                if method == "initialize":
                    self.initialize = message.get("params") or {}
                return result
            except ConductorError as exc:
                return {"jsonrpc": "2.0", "id": msg_id, "result": _tool_error(exc)} if method == "tools/call" else _rpc_error(msg_id, -32603, str(exc))
            except Exception as exc:
                error = ConductorError("runtime_error", "Conductor 连接保留；检查工作进程状态，不自动重发未知业务操作：" + str(exc))
                return {"jsonrpc": "2.0", "id": msg_id, "result": _tool_error(error)} if method == "tools/call" else _rpc_error(msg_id, -32603, str(error))

    def close(self):
        self.stop.set()
        with self.lock:
            self._close_worker()
        self.watcher.join(timeout=1)


def serve_supervised(arguments):
    from conductor.mcp_server import read_message, write_message
    supervisor = Supervisor(arguments)
    try:
        while True:
            try:
                message = read_message(sys.stdin)
            except json.JSONDecodeError:
                write_message(sys.stdout, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            if message is None:
                break
            if not isinstance(message, dict):
                write_message(sys.stdout, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})
                continue
            response = supervisor.handle(message)
            if response is not None:
                write_message(sys.stdout, response)
    finally:
        supervisor.close()
