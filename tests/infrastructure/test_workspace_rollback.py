from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from necli.core.models.workspace import WorkspaceLease, WorkspaceSetupError
from necli.infrastructure.workspace.git import GitWorktreeProvisioner


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    """Provide a task-owned scratch root and remove it afterwards"""
    scratch_root = tmp_path / "runtime"

    yield scratch_root

    if scratch_root.is_dir() and not any(scratch_root.iterdir()):
        scratch_root.rmdir()


def _run_git(args: list[str], cwd: Path) -> str:
    """Run one Git command and return its stripped output"""
    result = subprocess.run(
        args=["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=60,
    )

    if result.returncode != 0:
        raise AssertionError(f"git {args[0]} failed: {result.stderr.strip()}")

    return result.stdout.strip()


def _prepare_repository(tmp_path: Path) -> Path:
    """Create one working directory with an initialized Git repository"""
    working = tmp_path / "project"
    working.mkdir(parents=True)
    (working / "seed.txt").write_text("seed", encoding="utf-8")
    _run_git(args=["init"], cwd=working)
    _run_git(args=["config", "user.name", "workspace-test"], cwd=working)
    _run_git(args=["config", "user.email", "workspace-test@local"], cwd=working)
    _run_git(args=["add", "-A"], cwd=working)
    _run_git(args=["commit", "-m", "seed"], cwd=working)

    return working


def test_prepare_preserves_setup_error_when_rollback_cleanup_fails(scratch, tmp_path, monkeypatch) -> None:
    """Verify rollback cleanup failure keeps the original setup error observable"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    original = provisioner._create_worktree
    created: list[WorkspaceLease] = []
    cleaned: list[str] = []

    def create_first_then_fail(
        *, root: Path, index: int, run_id: str, base_sha: str
    ) -> WorkspaceLease:
        """Create one real lease then raise a setup error for the next one"""
        if created:
            raise WorkspaceSetupError("worktree add failed")

        lease = original(root=root, index=index, run_id=run_id, base_sha=base_sha)
        created.append(lease)

        return lease

    def failing_cleanup(*, root: Path, lease: WorkspaceLease) -> None:
        """Record one rollback cleanup call and raise without touching Git"""
        cleaned.append(lease.branch)

        raise WorkspaceSetupError("cleanup exploded")

    monkeypatch.setattr(provisioner, "_create_worktree", create_first_then_fail)
    monkeypatch.setattr(provisioner, "_cleanup_worktree", failing_cleanup)

    with pytest.raises(WorkspaceSetupError, match="worktree add failed"):
        provisioner.prepare(working_directory=working, run_id="run11", count=2)

    assert cleaned == [created[0].branch]


def test_setup_failure_removes_new_worktree_and_branch(scratch, tmp_path, monkeypatch) -> None:
    """A runtime-link setup failure must roll back the just-created Git worktree."""
    working = _prepare_repository(tmp_path=tmp_path)
    _run_git(["branch", "preexisting-branch"], cwd=working)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)

    def fail_link_setup(*, worktree: Path, root: Path) -> None:
        raise WorkspaceSetupError("Cannot provide live writable runtime directory")

    monkeypatch.setattr("necli.infrastructure.workspace.git._setup_symlinks", fail_link_setup)

    with pytest.raises(WorkspaceSetupError, match="Cannot provide live writable runtime"):
        provisioner.prepare(working_directory=working, run_id="link-failure", count=1)

    worktree = scratch / "link-failure" / "sub-1"
    assert not worktree.exists()
    assert not (scratch / "link-failure").exists()
    branch = subprocess.run(
        ["git", "show-ref", "--verify", "refs/heads/subagent/link-failure-1"],
        cwd=working, capture_output=True, text=True, timeout=60,
    )
    assert branch.returncode != 0
    assert _run_git(["show-ref", "--verify", "refs/heads/preexisting-branch"], cwd=working)
    assert (working / "seed.txt").read_text(encoding="utf-8") == "seed"


def test_prepare_rolls_back_partial_success(scratch, tmp_path, monkeypatch) -> None:
    """Verify a partial setup failure removes the worktree created earlier"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    original = provisioner._create_worktree
    created: list[WorkspaceLease] = []

    def create_first_then_fail(
        *, root: Path, index: int, run_id: str, base_sha: str
    ) -> WorkspaceLease:
        """Create one real lease then raise a setup error for the next one"""
        if created:
            raise WorkspaceSetupError("worktree add failed")

        lease = original(root=root, index=index, run_id=run_id, base_sha=base_sha)
        created.append(lease)

        return lease

    monkeypatch.setattr(provisioner, "_create_worktree", create_first_then_fail)

    with pytest.raises(WorkspaceSetupError, match="worktree add failed"):
        provisioner.prepare(working_directory=working, run_id="run12", count=2)

    assert len(created) == 1
    assert not created[0].path.exists()
    assert not (scratch / "run12").exists()
