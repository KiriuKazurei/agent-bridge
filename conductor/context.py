"""Immutable brain binding. Tool arguments cannot change project or owner."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from conductor.errors import ConductorError

PARENT_HOSTS = ("codex", "cursor", "antigravity", "dsh", "pi", "workbuddy")


def project_id_for(path: Path) -> str:
    normalized = os.path.normcase(str(path.resolve()))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def brain_id_for(project_id: str, host: str, owner: str, session_id: str | None) -> str:
    raw = f"{project_id}|{host}|{owner}|{session_id or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class BrainContext:
    project_path: Path
    project_id: str
    host: str
    owner: str
    role: str
    session_binding: str
    session_id: str | None
    access: str
    brain_id: str

    @classmethod
    def create(
        cls,
        project_path: Path | str,
        *,
        host: str,
        owner: str,
        role: str = "brain",
        session_binding: str = "user_bound",
        session_id: str | None = None,
        access: str = "write",
    ) -> "BrainContext":
        path = Path(project_path)
        if not path.is_dir():
            raise ConductorError("invalid_args", f"项目目录不存在: {path}")
        if role != "brain":
            raise ConductorError("role_invalid", "MVP 只接受 role=brain")
        if access not in {"write", "project_read_only"}:
            raise ConductorError("invalid_args", "access 只能是 write 或 project_read_only")
        if host not in PARENT_HOSTS:
            raise ConductorError("invalid_args", f"未知 host: {host}")
        if not owner or "/" in owner or "\\" in owner:
            raise ConductorError("invalid_args", "owner 不能为空或包含路径分隔符")
        project_id = project_id_for(path)
        return cls(
            project_path=path.resolve(),
            project_id=project_id,
            host=host,
            owner=owner,
            role=role,
            session_binding=session_binding,
            session_id=session_id,
            access=access,
            brain_id=brain_id_for(project_id, host, owner, session_id),
        )

    @property
    def owner_scope(self) -> str:
        session = self.session_id or "unknown"
        return f"{self.project_id}|{self.host}|{self.role}|{self.owner}|{session}"

    def can_mutate(self) -> bool:
        return (
            self.access == "write"
            and self.session_binding == "user_bound"
            and bool(self.session_id)
        )

    def public(self) -> dict:
        return {
            "brain_id": self.brain_id,
            "project_id": self.project_id,
            "project_path": str(self.project_path),
            "host": self.host,
            "owner": self.owner,
            "role": self.role,
            "session_binding": self.session_binding,
            "session_id": self.session_id,
            "access": self.access,
        }
