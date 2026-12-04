"""Regression tests for task lifecycle, supervisor exit records, MCP shutdown, and thin CLI."""

from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conductor.executors import ExecutorManager
from conductor.lifecycle import exit_record_path, read_exit_record, reconcile_task
from conductor.probe import ActiveProbe, process_state
from conductor.store import BridgeStore


def _make_fake_cli(tmp_path: Path, name: str, script_body: str) -> Path:
    py_file = tmp_path / f"{name}.py"
    py_file.write_text(script_body, encoding="utf-8")
    if os.name == "nt":
        cmd_file = tmp_path / f"{name}.cmd"
        cmd_file.write_text(f'@"{sys.executable}" "{py_file}"\r\n', encoding="utf-8")
        return cmd_file
    sh_file = tmp_path / f"{name}.sh"
    sh_file.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py_file}"\n', encoding="utf-8")
    sh_file.chmod(0o755)
    return sh_file


def _wait_until(predicate, timeout: float = 8.0, interval: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def test_exit_record_written_and_reconciled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_cli = _make_fake_cli(
        tmp_path,
        "quick_ok",
        "import sys\nprint('hello from cli', flush=True)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    store = BridgeStore(tmp_path)
    mgr = ExecutorManager(store, default_lifecycle="detached", start_watcher=False)
    task = mgr.dispatch(
        prompt="quick ok",
        executor_host="claude",
        mode="cli",
        caller_host="antigravity",
    )
    assert _wait_until(lambda: read_exit_record(task) is not None)
    record = read_exit_record(task)
    assert record is not None
    assert record["exit_code"] == 0
    assert record["reason"] == "exited"

    reconciled = reconcile_task(store, task)
    assert reconciled["status"] == "completed"
    assert reconciled["exit_code"] == 0
    assert "hello from cli" in reconciled["result_text"]

    # Idempotent second call
    again = reconcile_task(store, reconciled)
    assert again["status"] == "completed"


def test_success_not_marked_failed_without_watcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Core regression: even if MCP exited (no watcher thread), a successful task reconciles as completed."""
    fake_cli = _make_fake_cli(
        tmp_path,
        "quick_success",
        "print('all good', flush=True)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    store = BridgeStore(tmp_path)
    mgr = ExecutorManager(store, default_lifecycle="detached", start_watcher=False)
    task = mgr.dispatch(prompt="do work", executor_host="claude", mode="cli")

    assert _wait_until(lambda: process_state(task["pid"]) == "exited")
    assert _wait_until(lambda: exit_record_path(task) is not None and exit_record_path(task).is_file())

    probe = ActiveProbe(store)
    probe.sample()
    probe.sample()

    final = store.get_task(task["task_id"])
    assert final is not None
    assert final["status"] == "completed"
    assert "all good" in final["result_text"]


def test_attached_task_stops_when_owner_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_cli = _make_fake_cli(
        tmp_path,
        "sleeper_attached",
        "import time\nprint('sleeping', flush=True)\ntime.sleep(30)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        store = BridgeStore(tmp_path)
        mgr = ExecutorManager(
            store,
            owner_pid=owner.pid,
            owner_instance=f"test:{owner.pid}",
            default_lifecycle="attached",
            start_watcher=False,
        )
        task = mgr.dispatch(prompt="wait forever", executor_host="claude", mode="cli")
        assert task["lifecycle"] == "attached"
        assert task["owner_pid"] == owner.pid
        assert _wait_until(lambda: process_state(task["pid"]) == "present", timeout=3.0)
    finally:
        owner.terminate()
        owner.wait(timeout=5)

    assert _wait_until(lambda: process_state(task["pid"]) == "exited", timeout=5.0)
    assert _wait_until(lambda: read_exit_record(task) is not None, timeout=3.0)
    record = read_exit_record(task)
    assert record is not None
    assert record["reason"] == "owner_exited"

    reconciled = reconcile_task(store, task)
    assert reconciled["status"] == "cancelled"
    assert "所属调用方已退出" in reconciled["progress_text"]


def test_detached_task_survives_owner_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    done_flag = tmp_path / "done.txt"
    fake_cli = _make_fake_cli(
        tmp_path,
        "short_detached",
        f"import time, pathlib\ntime.sleep(0.8)\npathlib.Path({str(done_flag)!r}).write_text('ok', encoding='utf-8')\nprint('detached ok', flush=True)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
    store = BridgeStore(tmp_path)
    mgr = ExecutorManager(
        store,
        owner_pid=owner.pid,
        owner_instance=f"test:{owner.pid}",
        default_lifecycle="detached",
        start_watcher=False,
    )
    task = mgr.dispatch(prompt="run detached", executor_host="claude", mode="cli")
    owner.wait(timeout=5)

    assert _wait_until(lambda: done_flag.is_file(), timeout=6.0)
    assert _wait_until(lambda: read_exit_record(task) is not None, timeout=4.0)
    reconciled = reconcile_task(store, task)
    assert reconciled["status"] == "completed"
    assert "detached ok" in reconciled["result_text"]


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object KILL_ON_JOB_CLOSE verification")
def test_kill_supervisor_kills_child_via_job_object(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    child_pid_file = tmp_path / "child.pid"
    fake_cli = _make_fake_cli(
        tmp_path,
        "child_sleeper",
        f"import os, time, pathlib\npathlib.Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\ntime.sleep(30)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    store = BridgeStore(tmp_path)
    mgr = ExecutorManager(store, default_lifecycle="detached", start_watcher=False)
    task = mgr.dispatch(prompt="child job test", executor_host="claude", mode="cli")

    assert _wait_until(lambda: child_pid_file.is_file() and child_pid_file.read_text().strip().isdigit(), timeout=6.0)
    child_pid = int(child_pid_file.read_text().strip())
    assert process_state(child_pid) == "present"

    # Kill ONLY the supervisor process via TerminateProcess (no tree kill, no cancel marker)
    # to prove JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE reaps the child automatically.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x0001, False, int(task["pid"]))  # PROCESS_TERMINATE
    assert handle, f"OpenProcess failed: {ctypes.get_last_error()}"
    try:
        assert kernel.TerminateProcess(ctypes.c_void_p(handle), 1)
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))

    assert _wait_until(lambda: process_state(task["pid"]) == "exited", timeout=5.0)
    assert _wait_until(lambda: process_state(child_pid) == "exited", timeout=5.0)


def test_mcp_server_graceful_shutdown_cancels_owned_attached(tmp_path: Path):
    sleeper = _make_fake_cli(
        tmp_path,
        "mcp_sleeper",
        "import time\nprint('mcp task running', flush=True)\ntime.sleep(30)\n",
    )
    env = {**os.environ, "BRIDGE_CLAUDE_BIN": str(sleeper), "PYTHONUTF8": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "conductor.mcp_server", "--project", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )

    def _rpc(payload: dict) -> dict:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()
        line = proc.stdout.readline().decode("utf-8")
        return json.loads(line)

    detached_id = ""
    try:
        init_resp = _rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_resp["result"]["serverInfo"]["name"] == "conductor"

        att_resp = _rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "bridge_dispatch",
                    "arguments": {
                        "executor": "claude",
                        "mode": "cli",
                        "prompt": "attached sleep",
                        "project_path": str(tmp_path),
                    },
                },
            }
        )
        att_task = json.loads(att_resp["result"]["content"][0]["text"])["task"]
        assert att_task["lifecycle"] == "attached"

        det_resp = _rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "bridge_dispatch",
                    "arguments": {
                        "executor": "claude",
                        "mode": "cli",
                        "prompt": "detached sleep",
                        "project_path": str(tmp_path),
                        "lifecycle": "detached",
                    },
                },
            }
        )
        det_task = json.loads(det_resp["result"]["content"][0]["text"])["task"]
        detached_id = det_task["task_id"]
        assert det_task["lifecycle"] == "detached"

        assert proc.stdin is not None
        proc.stdin.close()
        proc.wait(timeout=8)

        store = BridgeStore(tmp_path)
        att_after = store.get_task(att_task["task_id"])
        det_after = store.get_task(detached_id)
        assert att_after is not None and att_after["status"] == "cancelled"
        assert _wait_until(lambda: process_state(att_task["pid"]) == "exited", timeout=5.0)
        assert det_after is not None and det_after["status"] == "running"
        assert process_state(det_task["pid"]) == "present"
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
        if detached_id:
            ExecutorManager(BridgeStore(tmp_path)).cancel(detached_id)


def test_store_migrates_legacy_schema(tmp_path: Path):
    db_dir = tmp_path / ".conductor"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "bridge.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE tasks (
            task_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            cwd TEXT NOT NULL,
            caller_host TEXT NOT NULL DEFAULT 'unknown',
            caller_model TEXT NOT NULL DEFAULT '',
            caller_session_id TEXT NOT NULL DEFAULT '',
            executor_host TEXT NOT NULL,
            executor_mode TEXT NOT NULL,
            executor_model TEXT NOT NULL DEFAULT '',
            executor_provider TEXT NOT NULL DEFAULT '',
            reasoning_effort TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            progress_text TEXT NOT NULL DEFAULT '',
            result_text TEXT NOT NULL DEFAULT '',
            error_text TEXT NOT NULL DEFAULT '',
            pid INTEGER,
            worker_id TEXT NOT NULL DEFAULT '',
            stdout_path TEXT NOT NULL DEFAULT '',
            stderr_path TEXT NOT NULL DEFAULT '',
            cancel_marker TEXT NOT NULL DEFAULT '',
            exit_code INTEGER,
            created_at REAL NOT NULL,
            started_at REAL,
            updated_at REAL NOT NULL,
            finished_at REAL
        );
        INSERT INTO tasks (
            task_id, title, prompt, cwd, executor_host, executor_mode, status, created_at, updated_at
        ) VALUES ('t-legacy-1', 'old', 'hello', '.', 'codex', 'cli', 'completed', 1.0, 1.0);
        """
    )
    conn.commit()
    conn.close()

    store = BridgeStore(tmp_path)
    legacy = store.get_task("t-legacy-1")
    assert legacy is not None
    assert legacy["lifecycle"] == "detached"
    assert legacy["owner_pid"] is None
    assert legacy["owner_instance"] == ""


def test_cli_end_to_end_commands(tmp_path: Path):
    quick_cli = _make_fake_cli(
        tmp_path,
        "cli_quick",
        "import sys\nprint('cli output ok', flush=True)\n",
    )
    slow_cli = _make_fake_cli(
        tmp_path,
        "cli_slow",
        "import time\nprint('slow started', flush=True)\ntime.sleep(30)\n",
    )

    def _run_cli(args: list[str], *, bin_path: Path, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "BRIDGE_CLAUDE_BIN": str(bin_path), "PYTHONUTF8": "1"}
        return subprocess.run(
            [sys.executable, "-m", "conductor.cli", *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=20,
        )

    # 1. dispatch --wait succeeds (exit 0)
    res_ok = _run_cli(
        ["dispatch", "--executor", "claude", "--mode", "cli", "--prompt", "hi", "--project", str(tmp_path), "--wait", "10"],
        bin_path=quick_cli,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    data_ok = json.loads(res_ok.stdout)
    assert data_ok["completed"] is True
    assert data_ok["tasks"][0]["status"] == "completed"
    assert data_ok["tasks"][0]["lifecycle"] == "attached"

    # 2. dispatch --prompt - reads from stdin
    res_stdin = _run_cli(
        ["dispatch", "--executor", "claude", "--mode", "cli", "--prompt", "-", "--project", str(tmp_path), "--wait", "10"],
        bin_path=quick_cli,
        stdin_text="prompt from stdin",
    )
    assert res_stdin.returncode == 0, res_stdin.stderr
    assert json.loads(res_stdin.stdout)["tasks"][0]["prompt"] == "prompt from stdin"

    # 3. dispatch --wait timeout returns exit 3, cancels attached task, and reports fresh cancelled status
    res_to = _run_cli(
        ["dispatch", "--executor", "claude", "--mode", "cli", "--prompt", "slow", "--project", str(tmp_path), "--wait", "1"],
        bin_path=slow_cli,
    )
    assert res_to.returncode == 3, res_to.stderr
    data_to = json.loads(res_to.stdout)
    assert data_to["timed_out"] is True
    assert data_to["tasks"][0]["status"] == "cancelled"
    to_task_id = data_to["tasks"][0]["task_id"]
    to_after = BridgeStore(tmp_path).get_task(to_task_id)
    assert to_after is not None and to_after["status"] == "cancelled"

    # 4. dispatch without --wait defaults to detached, then status + cancel
    res_det = _run_cli(
        ["dispatch", "--executor", "claude", "--mode", "cli", "--prompt", "bg", "--project", str(tmp_path)],
        bin_path=slow_cli,
    )
    assert res_det.returncode == 0, res_det.stderr
    det_task = json.loads(res_det.stdout)["task"]
    assert det_task["lifecycle"] == "detached"

    res_status = _run_cli(["status", det_task["task_id"], "--project", str(tmp_path)], bin_path=slow_cli)
    assert res_status.returncode == 0
    assert json.loads(res_status.stdout)["task"]["task_id"] == det_task["task_id"]

    res_cancel = _run_cli(["cancel", det_task["task_id"], "--project", str(tmp_path)], bin_path=slow_cli)
    assert res_cancel.returncode == 0
    assert json.loads(res_cancel.stdout)["task"]["status"] == "cancelled"

    # 5. invalid args: attached without --wait -> exit 2
    res_bad = _run_cli(
        ["dispatch", "--executor", "claude", "--prompt", "x", "--lifecycle", "attached", "--project", str(tmp_path)],
        bin_path=quick_cli,
    )
    assert res_bad.returncode == 2
    assert json.loads(res_bad.stderr)["error"] == "invalid_args"

    # 6. probe & models
    res_probe = _run_cli(["probe", "--project", str(tmp_path)], bin_path=quick_cli)
    assert res_probe.returncode == 0
    assert "probe" in json.loads(res_probe.stdout)


def test_mcp_shutdown_does_not_cancel_queued_mcp_tasks(tmp_path: Path):
    """Issue 1: MCP shutdown must only cancel owned attached CLI tasks, never queued MCP tasks."""
    from conductor.mcp_server import BridgeMcpServer

    server = BridgeMcpServer(default_project=tmp_path)
    queued = server.call_tool(
        "bridge_dispatch",
        {"executor": "cursor", "mode": "mcp", "prompt": "queued mcp work"},
    )["task"]
    assert queued["status"] == "queued"
    assert queued["lifecycle"] == "attached"

    server.shutdown()
    after = BridgeStore(tmp_path).get_task(queued["task_id"])
    assert after is not None
    assert after["status"] == "queued"


def test_cli_wait_slices_beyond_300s():
    """Issue 2: _wait_bounded must loop across slices instead of stopping at the 300s MCP cap."""
    from conductor.cli import _wait_bounded

    calls: list[int] = []

    class _FakeServer:
        def call_tool(self, name: str, args: dict):
            assert name == "bridge_wait"
            calls.append(int(args["timeout_seconds"]))
            if len(calls) < 3:
                return {"completed": False, "timed_out": True, "tasks": [{"task_id": "t-1", "status": "running"}]}
            return {"completed": True, "timed_out": False, "tasks": [{"task_id": "t-1", "status": "completed"}]}

    res = _wait_bounded(_FakeServer(), ["t-1"], total_seconds=700, slice_seconds=300)
    assert res["completed"] is True
    assert len(calls) == 3
    assert calls[0] == 300 and calls[1] == 300 and calls[2] == 300


def test_panel_rerun_defaults_to_detached(tmp_path: Path):
    """Issue 3: Desktop GUI rerun must default to detached even if the original MCP task was attached."""
    from conductor.mcp_server import BridgeMcpServer
    from conductor.panel import BridgeBackend

    def fake_runner(task):
        return {"exit_code": 0, "stdout": "done", "stderr": ""}

    mcp = BridgeMcpServer(default_project=tmp_path, cli_runner=fake_runner)
    orig = mcp.call_tool(
        "bridge_dispatch",
        {"executor": "codex", "mode": "cli", "prompt": "orig attached"},
    )["task"]
    assert orig["lifecycle"] == "attached"

    backend = BridgeBackend(tmp_path, cli_runner=fake_runner)
    try:
        code, payload = backend.handle_post("/api/tasks/rerun", {"task_id": orig["task_id"]})
        assert code == 200
        assert payload["task"]["lifecycle"] == "detached"
    finally:
        backend.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows _force_kill_pid fallback verification")
def test_force_kill_pid_falls_back_when_taskkill_times_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Issue 5: when taskkill times out or fails, _force_kill_pid must fall back to Win32 TerminateProcess."""
    import conductor.executors as executors_mod

    child_pid_file = tmp_path / "fallback_child.pid"
    fake_cli = _make_fake_cli(
        tmp_path,
        "fallback_sleeper",
        f"import os, time, pathlib\npathlib.Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\ntime.sleep(30)\n",
    )
    monkeypatch.setenv("BRIDGE_CLAUDE_BIN", str(fake_cli))

    store = BridgeStore(tmp_path)
    mgr = ExecutorManager(store, default_lifecycle="detached", start_watcher=False)
    task = mgr.dispatch(prompt="fallback kill test", executor_host="claude", mode="cli")

    assert _wait_until(lambda: child_pid_file.is_file() and child_pid_file.read_text().strip().isdigit(), timeout=6.0)
    child_pid = int(child_pid_file.read_text().strip())
    assert process_state(child_pid) == "present"

    def _timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="taskkill", timeout=1.5)

    monkeypatch.setattr(executors_mod.subprocess, "run", _timeout_run)
    executors_mod._force_kill_pid(task["pid"])

    assert _wait_until(lambda: process_state(task["pid"]) == "exited", timeout=5.0)
    assert _wait_until(lambda: process_state(child_pid) == "exited", timeout=5.0)
