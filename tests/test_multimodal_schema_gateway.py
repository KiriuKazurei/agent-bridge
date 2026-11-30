"""Tests for multimodal (image/video) schema validation, gateway preflight, and artifact security."""
from __future__ import annotations

import json
import time
from pathlib import Path
import pytest

from conductor.adapters.herdr import MemoryHerdrBackend
from conductor.context import BrainContext
from conductor.errors import ConductorError
from conductor.gateway import build_gateway
from conductor.media import sha256_file
from conductor.models import validate_delivery, validate_envelope, validate_evidence

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 32
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 48


def _wait_status(gw, task_id: str, expected: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = gw.status(task_id)["tasks"][0]
        if last["status"] == expected:
            return last
        time.sleep(0.05)
    raise AssertionError(f"expected {expected}, got {last['status'] if last else None}")


def test_multimodal_schemas_accept_image_and_video():
    envelope = validate_envelope(
        {
            "task_id": "T-VID-1",
            "attempt_id": "T-VID-1-a1",
            "requirement_ids": ["R1"],
            "goal": "Generate promo clip",
            "scope": "media",
            "out_of_scope": "code",
            "acceptance_criteria": ["Valid MP4 clip"],
            "executor": "cursor:default",
            "report_format": "json",
            "task_type": "media",
            "media_output_dir": "/tmp/media",
            "inputs": [{"kind": "image", "path": "/tmp/ref.png", "mime_type": "image/png", "size_bytes": 128}],
            "media_spec": {
                "output_kinds": ["video"],
                "format": "mp4",
                "resolution": "1280x720",
                "duration_seconds": 5.0,
                "count": 1,
            },
        }
    )
    assert envelope["task_type"] == "media"

    delivery = validate_delivery(
        {
            "task_id": "T-VID-1",
            "attempt_id": "T-VID-1-a1",
            "summary": "Generated MP4 promo",
            "files": ["/tmp/media/promo.mp4"],
            "diff_stat": "",
            "commands": [],
            "checklist": [{"item": "MP4 generated", "ok": True}],
            "artifacts": [
                {
                    "artifact_id": "vid-1",
                    "kind": "video",
                    "path": "/tmp/media/promo.mp4",
                    "mime_type": "video/mp4",
                    "size_bytes": 4096,
                    "sha256": "a" * 64,
                    "width": 1280,
                    "height": 720,
                    "duration_seconds": 5.0,
                    "frame_rate": 24.0,
                    "codec": "h264",
                }
            ],
        }
    )
    assert delivery["artifacts"][0]["kind"] == "video"

    evidence = validate_evidence(
        [{"kind": "artifact", "path": "/tmp/media/promo.mp4", "sha256": "a" * 64, "mime_type": "video/mp4"}]
    )
    assert evidence[0]["kind"] == "artifact"


def test_gateway_rejects_capability_mismatch_for_media_executor(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    ctx = BrainContext.create(project, host="antigravity", owner="agy", session_id="s1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend())
    gw.connect()

    gw.plan_apply(
        "req-1",
        "rev-1",
        [{"requirement_id": "R1", "title": "Art", "description": "Gen", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-CAP",
                "title": "Video gen",
                "description": "Generate video",
                "scope": "media",
                "acceptance_criteria": ["MP4"],
                "requirement_ids": ["R1"],
                "executor": "pi:default",
                "reviewer": "antigravity:default",
                "task_type": "media",
                "media_spec": {"output_kinds": ["video"]},
            }
        ],
        [],
    )
    with pytest.raises(ConductorError) as exc:
        gw.dispatch("req-disp", "T-CAP")
    assert exc.value.code == "executor_capability_mismatch"


def test_gateway_blocks_fake_magic_bytes_and_path_traversal(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG_BYTES)

    def fake_bad_magic(handle, prompt: str, model: str) -> dict:
        media_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        fake_img = media_dir / "fake.png"
        fake_img.write_text("NOT A REAL PNG FILE", encoding="utf-8")
        delivery = {
            "task_id": "T-BAD-1",
            "attempt_id": handle.name,
            "summary": "Fake png",
            "files": [str(fake_img)],
            "diff_stat": "",
            "commands": [],
            "checklist": [{"item": "done", "ok": True}],
            "artifacts": [
                {
                    "artifact_id": "fake-1",
                    "kind": "image",
                    "path": str(fake_img),
                    "mime_type": "image/png",
                    "size_bytes": fake_img.stat().st_size,
                    "sha256": sha256_file(fake_img),
                }
            ],
        }
        (Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "delivery.json").write_text(
            json.dumps(delivery), encoding="utf-8"
        )
        return {"exit_code": 0}

    ctx = BrainContext.create(project, host="antigravity", owner="agy", session_id="s1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend(), cursor_runner=fake_bad_magic)
    gw.connect()
    gw.plan_apply(
        "req-bad",
        "rev-1",
        [{"requirement_id": "R1", "title": "Bad", "description": "Bad", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-BAD-1",
                "title": "Fake image",
                "description": "Gen",
                "scope": "media",
                "acceptance_criteria": ["PNG"],
                "requirement_ids": ["R1"],
                "executor": "cursor:default",
                "reviewer": "antigravity:default",
                "task_type": "media",
            },
            {
                "task_id": "T-OUTSIDE",
                "title": "Outside input",
                "description": "Try reading outside project",
                "scope": "media",
                "acceptance_criteria": ["PNG"],
                "requirement_ids": ["R1"],
                "executor": "cursor:default",
                "reviewer": "antigravity:default",
                "task_type": "media",
                "inputs": [{"kind": "image", "path": str(outside)}],
            },
        ],
        [],
    )

    with pytest.raises(ConductorError) as exc:
        gw.dispatch("req-disp-out", "T-OUTSIDE")
    assert exc.value.code == "artifact_invalid"

    gw.dispatch("req-disp-bad", "T-BAD-1")
    blocked = _wait_status(gw, "T-BAD-1", "blocked")
    assert blocked["blocked_reason"] == "artifact_invalid"


def test_video_delivery_uses_artifact_snapshot_not_repo_files(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    ref_img = project / "ref.png"
    ref_img.write_bytes(PNG_BYTES)

    def video_runner(handle, prompt: str, model: str) -> dict:
        media_dir = Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        clip = media_dir / "demo.mp4"
        clip.write_bytes(MP4_BYTES)
        delivery = {
            "task_id": "T-VID",
            "attempt_id": handle.name,
            "summary": "Generated MP4 clip",
            "files": [str(clip)],
            "diff_stat": "",
            "commands": [],
            "checklist": [{"item": "MP4 ok", "ok": True}],
            "artifacts": [
                {
                    "artifact_id": "clip-1",
                    "kind": "video",
                    "path": str(clip),
                    "mime_type": "video/mp4",
                    "size_bytes": len(MP4_BYTES),
                    "sha256": sha256_file(clip),
                    "width": 1280,
                    "height": 720,
                    "duration_seconds": 3.5,
                    "codec": "h264",
                }
            ],
        }
        (Path(handle.cwd) / ".conductor" / "artifacts" / handle.name / "delivery.json").write_text(
            json.dumps(delivery), encoding="utf-8"
        )
        return {"exit_code": 0}

    ctx = BrainContext.create(project, host="antigravity", owner="agy", session_id="s1")
    gw = build_gateway(ctx, backend=MemoryHerdrBackend(), cursor_runner=video_runner)
    gw.connect()
    gw.plan_apply(
        "req-vid",
        "rev-1",
        [{"requirement_id": "R1", "title": "Video", "description": "Clip", "priority": "p1", "status": "active"}],
        [
            {
                "task_id": "T-VID",
                "title": "Render clip",
                "description": "Render MP4 from ref.png",
                "scope": "media",
                "acceptance_criteria": ["MP4 clip valid"],
                "requirement_ids": ["R1"],
                "executor": "cursor:default",
                "reviewer": "antigravity:default",
                "task_type": "media",
                "inputs": [{"kind": "image", "path": "ref.png"}],
                "media_spec": {"output_kinds": ["video"], "format": "mp4"},
            }
        ],
        [],
    )
    gw.dispatch("req-disp-vid", "T-VID")
    _wait_status(gw, "T-VID", "completed")
    art = gw.delivery_get("T-VID")["delivery"]["artifacts"][0]

    gw.review_start("req-rev-vid", "T-VID")
    # Unrelated code file added after review_start should NOT invalidate media artifact snapshot
    (project / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
    accepted = gw.review_submit(
        "req-acc-vid",
        "T-VID",
        "accept",
        [{"kind": "artifact", "path": art["path"], "sha256": art["sha256"], "mime_type": "video/mp4"}],
        [],
    )
    assert accepted["status"] == "accepted"
