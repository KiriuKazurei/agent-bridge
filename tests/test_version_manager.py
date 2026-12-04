"""Unit tests for VersionManager: version comparison, update, 3-day rollback, and auto-cleanup."""

from __future__ import annotations

import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from conductor.errors import BridgeError
from conductor.panel import BridgeBackend
from conductor.version_manager import (
    ROLLBACK_TTL_SECONDS,
    VersionManager,
    compare_versions,
    parse_version_text,
)


def _wait_for_job(vm: VersionManager, item_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = vm.snapshot()
        item = next(i for i in snap["items"] if i["id"] == item_id)
        if not item["busy"] and item.get("job") and item["job"]["status"] in {"completed", "failed"}:
            return item
        time.sleep(0.05)
    raise AssertionError(f"Job for {item_id} did not finish in time")


def test_version_parsing_and_comparison():
    assert parse_version_text("codex-cli 0.172.0") == "0.172.0"
    assert parse_version_text("warning...\n2026.11.22-e9042b2\n") == "2026.11.22-e9042b2"
    assert compare_versions("0.149.1", "0.172.0") == "outdated"
    assert compare_versions("0.172.0", "0.172.0") == "latest"
    assert compare_versions("0.173.0", "0.172.0") == "ahead"
    assert compare_versions("", "0.172.0") == "unknown"


def test_cursor_windows_launcher_reads_installed_build_without_starting_cli(tmp_path, monkeypatch):
    shim = tmp_path / "cursor-agent.cmd"
    shim.touch()
    build = tmp_path / "versions" / "2026.11.22-09-15-03-e9042b2"
    build.mkdir(parents=True)
    (build / "node.exe").touch()
    (build / "index.js").touch()
    monkeypatch.setenv("BRIDGE_CURSOR_BIN", str(shim))
    vm = VersionManager(state_dir=tmp_path / "state", cmd_runner=lambda args, timeout: (124, "", "timeout"))
    item = next(i for i in vm.refresh(check_remote=False)["items"] if i["id"] == "cursor-cli")
    assert item["local_version"] == "2026.11.22-09-15-03-e9042b2"
    assert item["install_path"] == str(shim)


def test_update_and_rollback_within_3_days(tmp_path: Path):
    now = [1_800_000_000.0]
    fake_version = {"codex-cli": "0.149.1"}
    fake_bin = tmp_path / "codex.cmd"
    fake_bin.write_text("@echo off\n", encoding="utf-8")
    commands_seen: list[list[str]] = []

    def local_detector(spec):
        if spec["id"] == "codex-cli":
            return True, fake_version["codex-cli"], str(fake_bin)
        return False, "", ""

    def remote_fetcher(spec):
        if spec["id"] == "codex-cli":
            return "0.172.0", ""
        return "", ""

    def cmd_runner(args, timeout):
        commands_seen.append(args)
        joined = " ".join(args)
        if "@openai/codex@latest" in joined:
            fake_version["codex-cli"] = "0.172.0"
            return 0, "changed 2 packages", ""
        if "@openai/codex@0.149.1" in joined:
            fake_version["codex-cli"] = "0.149.1"
            return 0, "restored 0.149.1", ""
        return 1, "", "unexpected command"

    vm = VersionManager(
        state_dir=tmp_path / "state",
        clock=lambda: now[0],
        cmd_runner=cmd_runner,
        remote_fetcher=remote_fetcher,
        local_detector=local_detector,
    )

    snap = vm.refresh(check_remote=True)
    codex = next(i for i in snap["items"] if i["id"] == "codex-cli")
    assert codex["status"] == "outdated"
    assert codex["rollback_available"] is False

    # Update to latest
    vm.start_update("codex-cli")
    codex = _wait_for_job(vm, "codex-cli")
    assert codex["job"]["status"] == "completed"
    assert codex["local_version"] == "0.172.0"
    assert codex["status"] == "latest"
    assert codex["rollback_available"] is True
    assert codex["rollback_version"] == "0.149.1"
    assert (tmp_path / "state" / "backups" / "codex-cli" / "0.149.1" / "backup_manifest.json").is_file()

    # Rollback 1 day later (still within 3-day window)
    now[0] += 24 * 3600
    vm.start_rollback("codex-cli")
    codex = _wait_for_job(vm, "codex-cli")
    assert codex["job"]["status"] == "completed"
    assert codex["local_version"] == "0.149.1"
    assert codex["rollback_available"] is False
    assert not (tmp_path / "state" / "backups" / "codex-cli" / "0.149.1").exists()


def test_rollback_expires_and_auto_cleans_after_3_days(tmp_path: Path):
    now = [1_800_000_000.0]
    fake_version = {"codex-cli": "0.149.1"}
    fake_bin = tmp_path / "codex.cmd"
    fake_bin.write_text("@echo off\n", encoding="utf-8")

    def local_detector(spec):
        if spec["id"] == "codex-cli":
            return True, fake_version["codex-cli"], str(fake_bin)
        return False, "", ""

    def remote_fetcher(spec):
        return ("0.172.0", "") if spec["id"] == "codex-cli" else ("", "")

    def cmd_runner(args, timeout):
        if "@openai/codex@latest" in " ".join(args):
            fake_version["codex-cli"] = "0.172.0"
            return 0, "ok", ""
        return 0, "ok", ""

    vm = VersionManager(
        state_dir=tmp_path / "state",
        clock=lambda: now[0],
        cmd_runner=cmd_runner,
        remote_fetcher=remote_fetcher,
        local_detector=local_detector,
    )
    vm.start_update("codex-cli")
    codex = _wait_for_job(vm, "codex-cli")
    assert codex["rollback_available"] is True
    backup_dir = tmp_path / "state" / "backups" / "codex-cli" / "0.149.1"
    assert backup_dir.is_dir()

    # Advance clock past 3 days (+10 seconds)
    now[0] += ROLLBACK_TTL_SECONDS + 10
    snap = vm.snapshot()
    codex = next(i for i in snap["items"] if i["id"] == "codex-cli")
    assert codex["rollback_available"] is False
    assert not backup_dir.exists()
    assert len(snap["cleaned_log"]) == 1
    assert snap["cleaned_log"][0]["previous_version"] == "0.149.1"

    with pytest.raises(BridgeError) as exc:
        vm.start_rollback("codex-cli")
    assert exc.value.code == "rollback_expired"


def test_panel_backend_version_routes(tmp_path: Path):
    vm = VersionManager(
        state_dir=tmp_path / "vstate",
        local_detector=lambda spec: (spec["id"] == "codex-cli", "0.172.0" if spec["id"] == "codex-cli" else "", ""),
        remote_fetcher=lambda spec: ("0.172.0", "") if spec["id"] == "codex-cli" else ("", ""),
    )
    backend = BridgeBackend(tmp_path, probe_interval=30.0, version_manager=vm)
    try:
        status, payload = backend.handle_get("/api/versions", {})
        assert status == 200
        assert payload["summary"]["total"] == 8

        status, res = backend.handle_post("/api/versions/cleanup", {})
        assert status == 200
        assert res["ok"] is True
    finally:
        backend.close()


@pytest.mark.parametrize("cold_request", ["GET", "POST"])
def test_panel_check_returns_while_probes_are_blocked(tmp_path, cold_request):
    local_gate = threading.Event()
    remote_gate = threading.Event()
    remote_started = threading.Event()
    calls = Counter()
    lock = threading.Lock()

    def local(spec):
        with lock:
            calls[spec["id"]] += 1
        local_gate.wait(5)
        return (True, "1.2.3", "/bin/codex") if spec["id"] == "codex-cli" else (False, "", "")

    def remote(spec):
        remote_started.set()
        remote_gate.wait(5)
        raise TimeoutError("offline")

    vm = VersionManager(state_dir=tmp_path / "versions", local_detector=local, remote_fetcher=remote)
    backend = BridgeBackend(tmp_path, version_manager=vm)
    try:
        def check():
            return backend.handle_post("/api/versions/check", {})[1]["versions"]

        started = time.monotonic()
        first = backend.handle_get("/api/versions", {})[1] if cold_request == "GET" else check()
        assert time.monotonic() - started < 2
        assert first["checking"]
        assert all(item["status"] == "pending" for item in first["items"])
        repeated = []
        request = threading.Thread(target=lambda: repeated.append(check()), daemon=True)
        request.start()
        request.join(2)
        assert repeated and repeated[0]["checking"]
        local_gate.set()
        assert remote_started.wait(2)

        def codex(snap):
            return next(item for item in snap["items"] if item["id"] == "codex-cli")

        partial = backend.handle_get("/api/versions", {})[1]
        assert partial["checking"] and codex(partial)["install_path"] == "/bin/codex"
        remote_gate.set()
        deadline = time.monotonic() + 3
        while (final := vm.snapshot())["checking"] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not final["checking"]
        assert codex(final)["local_version"] == "1.2.3"
        assert codex(final)["remote_error"] == "offline"
        assert len(calls) == 8 and set(calls.values()) == {1}
    finally:
        local_gate.set()
        remote_gate.set()
        backend.close()
