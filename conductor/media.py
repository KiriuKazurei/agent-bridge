"""Multimodal artifact verification, magic-byte inspection, and safe fingerprinting."""
from __future__ import annotations

import hashlib
from pathlib import Path

from conductor.errors import ConductorError

_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sniff_media_magic(path: Path) -> str | None:
    """Return a canonical MIME prefix/type if header bytes match common image/video/audio formats."""
    with path.open("rb") as stream:
        head = stream.read(32)
    if len(head) < 4:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:2] == b"BM":
        return "image/bmp"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return "video/quicktime"
        return "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"AVI ":
        return "video/x-msvideo"
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"ID3") or head[:2] in {b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"}:
        return "audio/mpeg"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    return None


def resolve_safe_path(raw_path: str, allowed_roots: list[Path]) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = allowed_roots[0] / candidate
    if candidate.is_symlink():
        raise ConductorError("artifact_invalid", f"禁止使用符号链接作为产物或输入路径: {raw_path}")
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in allowed_roots):
        raise ConductorError("artifact_invalid", f"路径超出项目或任务产物允许边界: {raw_path}")
    return resolved


def validate_inputs(inputs: list[dict], allowed_roots: list[Path], *, max_image_bytes: int, max_video_bytes: int) -> list[dict]:
    normalized = []
    for index, item in enumerate(inputs):
        resolved = resolve_safe_path(item["path"], allowed_roots)
        if not resolved.is_file():
            raise ConductorError("invalid_args", f"inputs[{index}] 文件不存在: {item['path']}")
        size = resolved.stat().st_size
        if size <= 0:
            raise ConductorError("invalid_args", f"inputs[{index}] 文件为空: {item['path']}")
        kind = item["kind"]
        if kind == "image" and size > max_image_bytes:
            raise ConductorError("invalid_args", f"inputs[{index}] 图片超过体积上限 ({max_image_bytes} bytes)")
        if kind == "video" and size > max_video_bytes:
            raise ConductorError("invalid_args", f"inputs[{index}] 视频超过体积上限 ({max_video_bytes} bytes)")
        actual_sha = sha256_file(resolved)
        if item.get("sha256") and item["sha256"].lower() != actual_sha.lower():
            raise ConductorError("invalid_args", f"inputs[{index}] sha256 与实际文件不一致")
        enriched = dict(item)
        enriched["path"] = str(resolved)
        enriched["size_bytes"] = size
        enriched["sha256"] = actual_sha
        if not enriched.get("mime_type"):
            sniffed = sniff_media_magic(resolved)
            if sniffed:
                enriched["mime_type"] = sniffed
        normalized.append(enriched)
    return normalized


def verify_delivery_artifacts(
    artifacts: list[dict],
    allowed_roots: list[Path],
    *,
    max_image_bytes: int,
    max_video_bytes: int,
) -> list[dict]:
    verified = []
    seen_ids = set()
    for index, art in enumerate(artifacts):
        art_id = art["artifact_id"]
        if art_id in seen_ids:
            raise ConductorError("artifact_invalid", f"artifacts[{index}] artifact_id 重复: {art_id}")
        seen_ids.add(art_id)
        resolved = resolve_safe_path(art["path"], allowed_roots)
        if not resolved.is_file():
            raise ConductorError("artifact_invalid", f"产物文件不存在: {art['path']}")
        actual_size = resolved.stat().st_size
        if actual_size <= 0:
            raise ConductorError("artifact_invalid", f"产物文件为空: {art['path']}")
        if actual_size != art["size_bytes"]:
            raise ConductorError(
                "artifact_invalid",
                f"产物 {art_id} 声明大小 ({art['size_bytes']}) 与磁盘大小 ({actual_size}) 不一致",
            )
        kind = art["kind"]
        if kind == "image" and actual_size > max_image_bytes:
            raise ConductorError("artifact_invalid", f"图片产物 {art_id} 超过体积上限 ({max_image_bytes} bytes)")
        if kind == "video" and actual_size > max_video_bytes:
            raise ConductorError("artifact_invalid", f"视频产物 {art_id} 超过体积上限 ({max_video_bytes} bytes)")
        mime = art["mime_type"].lower()
        sniffed = sniff_media_magic(resolved)
        if kind == "image":
            if not mime.startswith("image/"):
                raise ConductorError("artifact_invalid", f"图片产物 {art_id} mime_type 非法: {art['mime_type']}")
            if sniffed is not None and not sniffed.startswith("image/"):
                raise ConductorError("artifact_invalid", f"图片产物 {art_id} 文件头与声明类型不匹配 ({sniffed})")
            if sniffed is None and mime not in {"image/svg+xml"}:
                raise ConductorError("artifact_invalid", f"图片产物 {art_id} 文件头不是有效图片格式")
        elif kind == "video":
            if not mime.startswith("video/"):
                raise ConductorError("artifact_invalid", f"视频产物 {art_id} mime_type 非法: {art['mime_type']}")
            if sniffed is not None and not sniffed.startswith("video/"):
                raise ConductorError("artifact_invalid", f"视频产物 {art_id} 文件头与声明类型不匹配 ({sniffed})")
            if sniffed is None:
                raise ConductorError("artifact_invalid", f"视频产物 {art_id} 文件头不是有效视频格式")
        actual_sha = sha256_file(resolved)
        if actual_sha.lower() != art["sha256"].lower():
            raise ConductorError("artifact_invalid", f"产物 {art_id} sha256 校验失败")
        copied = dict(art)
        copied["path"] = str(resolved)
        copied["sha256"] = actual_sha
        verified.append(copied)
    return verified


def artifacts_snapshot(artifacts: list[dict]) -> str:
    """Compute a deterministic fingerprint over verified media artifacts."""
    digest = hashlib.sha256()
    for item in sorted(artifacts, key=lambda x: (x.get("artifact_id", ""), x.get("path", ""))):
        path = Path(item["path"])
        digest.update(str(item.get("artifact_id", "")).encode("utf-8"))
        digest.update(b"\0")
        if path.is_file():
            digest.update(sha256_file(path).encode("utf-8"))
        else:
            digest.update(b"<missing>")
        digest.update(b"\n")
    return digest.hexdigest()
