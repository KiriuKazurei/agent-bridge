"""Owned task worktrees; the caller's checkout is never reset, staged or merged."""
from __future__ import annotations

import hashlib
import json
import subprocess
import os
from pathlib import Path

from conductor.errors import ConductorError


def git(cwd: Path, *args: str, input_text: str | None = None) -> str:
    process = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=60, input=input_text)
    if process.returncode:
        raise ConductorError("workspace_failed", process.stderr.strip() or "git failed")
    return process.stdout.rstrip("\r\n")


def is_repo(cwd: Path) -> bool:
    try:
        return Path(git(cwd, "rev-parse", "--show-toplevel")).resolve() == cwd.resolve()
    except ConductorError:
        return False


def prepare_windows_acl(cwd: Path) -> dict:
    """Let the directory owner provision DSH's restricted-token ACL/label.

    Some NTFS data drives inherit only Modify for users. The DSH host needs
    WRITE_OWNER as well as WRITE_DAC when applying its sandbox integrity label.
    This grants only the existing owner, only on our new task worktree.
    """
    if os.name != "nt":
        return {}
    script = r'''
$ErrorActionPreference = 'Stop'
$directory = $env:CONDUCTOR_OWNED_WORKTREE
$acl = Get-Acl -LiteralPath $directory
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) {
    throw 'Task worktree is not owned by the current user; permissions retained.'
}
$original = $acl.Sddl
$backupDirectory = Join-Path $directory '.conductor'
[IO.Directory]::CreateDirectory($backupDirectory) | Out-Null
$backup = Join-Path $backupDirectory 'windows-acl.original.sddl'
$stream = [IO.File]::Open($backup, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
try { $bytes = [Text.Encoding]::UTF8.GetBytes($original); $stream.Write($bytes, 0, $bytes.Length) }
finally { $stream.Dispose() }
# The owner already has implicit WRITE_DAC. Only WRITE_OWNER is missing for
# the native integrity label; do not grant FullControl or change other users.
$rule = [Security.AccessControl.FileSystemAccessRule]::new($sid, 'TakeOwnership', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $directory -AclObject $acl
@{owner_sid=$sid.Value;original_sddl=$original;backup_path=$backup;granted_right='WRITE_OWNER';purpose='DSH native sandbox provisioning'} | ConvertTo-Json -Compress
'''
    process = subprocess.run([r"C:\Program Files\PowerShell\7\pwsh.exe", "-Command", script],
        env={**os.environ, "CONDUCTOR_OWNED_WORKTREE": str(cwd)}, capture_output=True,
        encoding="utf-8", errors="replace", timeout=30)
    if process.returncode:
        raise ConductorError("workspace_permissions", process.stderr.strip() or "Cannot provision owned worktree ACL")
    return json.loads(process.stdout.strip().splitlines()[-1])


def snapshot(cwd: Path) -> str:
    """Fingerprint source, excluding only ignored files and bridge-owned state."""
    digest = hashlib.sha256()
    if is_repo(cwd):
        digest.update(git(cwd, "rev-parse", "HEAD").encode())
        names = git(cwd, "ls-files", "-c", "-o", "--exclude-standard", "-z", "--", ".",
                    ":(exclude).conductor", ":(exclude).run-data").split("\0")
        paths = sorted({cwd / name for name in names if name})
    else:
        paths = []
        ignored = {".conductor", ".run-data", ".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
        for directory, dirs, names in os.walk(cwd, followlinks=False):
            dirs[:] = [name for name in dirs if name not in ignored]
            paths.extend(Path(directory) / name for name in names)
        paths.sort()
    for path in paths:
        digest.update(str(path.relative_to(cwd)).encode("utf-8"))
        if path.is_symlink():
            digest.update(str(path.readlink()).encode("utf-8"))
        elif path.is_file():
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        else:
            digest.update(b"<deleted>")
    return digest.hexdigest()


class WorkspaceManager:
    def __init__(self, project: Path, mode: str):
        self.project = project
        self.mode = mode

    @property
    def isolated(self) -> bool:
        return self.mode == "worktree" and is_repo(self.project)

    def prepare(self, attempt_id: str, dependencies: list[dict], previous: dict | None = None, *, native_windows_acl=False) -> dict:
        if not self.isolated:
            return {"cwd": str(self.project), "workspace_mode": "shared"}
        self.preflight()
        # Uncommitted source work is preserved; workers use an explicit committed baseline.
        base = git(self.project, "rev-parse", "HEAD")
        path = self.project / ".conductor" / "worktrees" / attempt_id
        if not path.resolve().is_relative_to(self.project.resolve()):
            raise ConductorError("workspace_failed", "任务工作区重定向到项目之外，禁止创建")
        path.parent.mkdir(parents=True, exist_ok=True)
        branch = "conductor/" + hashlib.sha256(str(self.project).encode()).hexdigest()[:8] + "/" + attempt_id
        if path.exists():
            raise ConductorError("workspace_failed", f"已有工作区须先核对，禁止覆盖: {path}")
        git(self.project, "worktree", "add", "-b", branch, str(path), base)
        commits = [item.get("result_commit") for item in dependencies]
        if dependencies and not all(commits):
            raise ConductorError("dependency_artifact_missing", "上游缺少已验收的结果提交")
        if previous and previous.get("result_commit"):
            commits.append(previous["result_commit"])
        for commit in dict.fromkeys(commits):
            git(path, "-c", "user.name=Conductor", "-c", "user.email=conductor@localhost",
                "merge", "--no-edit", commit)
        return {"cwd": str(path), "workspace_mode": "worktree", "branch": branch,
                "base_commit": base, "dependency_commits": commits,
                **({"windows_acl": prepare_windows_acl(path)} if native_windows_acl else {})}

    def preflight(self) -> None:
        if self.isolated and git(self.project, "status", "--porcelain", "--untracked-files=all", "--", ".",
                ":(exclude).conductor", ":(exclude).run-data"):
            raise ConductorError("workspace_dirty", "项目有未提交或未跟踪源码，HEAD worktree 不包含这些内容。请明确选择 shared 串行执行，或自行准备已提交基线；未派发模型任务。")

    def record_result(self, runtime: dict, attempt_id: str) -> str | None:
        if runtime.get("workspace_mode") != "worktree":
            return None
        cwd = Path(runtime["cwd"])
        # Only stage the bridge-owned task branch, never the user's checkout.
        expected = (self.project / ".conductor" / "worktrees" / attempt_id).resolve()
        if cwd.resolve() != expected or git(cwd, "branch", "--show-current") != runtime["branch"]:
            raise ConductorError("workspace_failed", "工作区或分支身份发生变化")
        # Feed literal source filenames, including tracked deletions. Git 2.56 on
        # Windows rejects explicit exclude pathspecs for existing ignored folders.
        names = git(cwd, "ls-files", "-c", "-o", "--exclude-standard", "-z").split("\0")
        names = sorted({name for name in names if name and name.split("/", 1)[0] not in {".conductor", ".run-data"}})
        if names:
            git(cwd, "--literal-pathspecs", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                input_text="\0".join(names) + "\0")
        if git(cwd, "diff", "--cached", "--name-only"):
            git(cwd, "-c", "user.name=Conductor", "-c", "user.email=conductor@localhost",
                "commit", "-m", f"Conductor result {attempt_id}")
        return git(cwd, "rev-parse", "HEAD")
