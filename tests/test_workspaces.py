"""Real Git worktree isolation and dependency integration, without model calls."""
from pathlib import Path
import os
import subprocess
import re
import pytest

from conductor.workspaces import WorkspaceManager, git, is_repo, snapshot


def repository(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init")
    (path / "base.txt").write_text("base\n", encoding="utf-8")
    (path / ".gitignore").write_text(".conductor/\n.run-data/\n", encoding="utf-8")
    git(path, "add", "base.txt", ".gitignore")
    git(path, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "base")
    return path


def test_worktrees_isolate_writes_and_merge_accepted_dependencies(tmp_path):
    project = repository(tmp_path)
    head = git(project, "rev-parse", "HEAD")
    manager = WorkspaceManager(project, "worktree")
    results = []
    for name in ("a", "b"):
        run = manager.prepare(name + "-a1", [])
        workspace = Path(run["cwd"])
        (workspace / (name + ".txt")).write_text(name, encoding="utf-8")
        artifacts = workspace / ".conductor" / "artifacts"
        artifacts.mkdir(parents=True)
        (artifacts / "delivery.json").write_text('{}', encoding="utf-8")
        run["result_commit"] = manager.record_result(run, name + "-a1")
        assert '.conductor' not in git(workspace, "ls-tree", "-r", "--name-only", "HEAD")
        results.append(run)
    dependent = manager.prepare("c-a1", results)
    assert (Path(dependent["cwd"]) / "a.txt").read_text() == "a"
    assert (Path(dependent["cwd"]) / "b.txt").read_text() == "b"
    assert not (project / "a.txt").exists()
    assert git(project, "rev-parse", "HEAD") == head


def test_subdirectory_is_not_the_parent_repository(tmp_path):
    project = repository(tmp_path)
    child = project / "child"
    child.mkdir()
    assert not is_repo(child)
    assert WorkspaceManager(child, "worktree").prepare("x-a1", [])["workspace_mode"] == "shared"


def test_snapshot_tracks_source_but_not_bridge_artifacts(tmp_path):
    project = repository(tmp_path)
    before = snapshot(project)
    state = project / ".conductor"
    state.mkdir()
    (state / "log.txt").write_text("generated", encoding="utf-8")
    assert snapshot(project) == before
    (project / "base.txt").write_text("changed", encoding="utf-8")
    assert snapshot(project) != before


@pytest.mark.skipif(os.name != "nt", reason="Windows native sandbox directory provisioning")
def test_native_worktree_saves_acl_and_does_not_change_project_permissions(tmp_path):
    project = repository(tmp_path)
    def acl(path):
        return subprocess.check_output([r"C:\Program Files\PowerShell\7\pwsh.exe", "-Command",
            "(Get-Acl -LiteralPath $env:CONDUCTOR_ACL_TEST_PATH).Sddl"],
            env={**os.environ, "CONDUCTOR_ACL_TEST_PATH": str(path)}, encoding="utf-8").strip()
    original = acl(project)
    run = WorkspaceManager(project, "worktree").prepare("native-a1", [], native_windows_acl=True)
    saved = run["windows_acl"]
    assert Path(saved["backup_path"]).read_text(encoding="utf-8") == saved["original_sddl"]
    assert saved["granted_right"] == "WRITE_OWNER"
    assert acl(project) == original
    assert acl(Path(run["cwd"])) != saved["original_sddl"]
    # Pre-existing metadata directories need the owner's inherited right too;
    # otherwise the host starts its shell but cannot provision delivery folders.
    child_acl = acl(Path(run["cwd"]) / ".conductor")
    assert re.search(r"\(A;[^)]*;;;" + re.escape(saved["owner_sid"]) + r"\)", child_acl)
