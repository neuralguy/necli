from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loguru import logger as _loguru_logger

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


def test_prepare_rolls_back_despite_failing_cleanup(scratch, tmp_path, monkeypatch) -> None:
    """Verify rollback cleanup failure keeps the original setup error observable"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    original = provisioner._create_worktree
    created: list[WorkspaceLease] = []
    cleaned: list[str] = []

    warnings: list[str] = []

    def sink(message: object) -> None:
        """Collect warning messages emitted during rollback"""
        warnings.append(str(message))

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

    sink_id = _loguru_logger.add(sink, level="WARNING")

    try:
        monkeypatch.setattr(provisioner, "_create_worktree", create_first_then_fail)
        monkeypatch.setattr(provisioner, "_cleanup_worktree", failing_cleanup)

        with pytest.raises(
            WorkspaceSetupError, match=r"^Worktree setup failed: worktree add failed$"
        ):
            provisioner.prepare(working_directory=working, run_id="run11", count=2)
    finally:
        _loguru_logger.remove(sink_id)

    assert cleaned == ["subagent/run11-1"]
    assert any("rollback cleanup failed" in record for record in warnings)
    assert any("cleanup exploded" in record for record in warnings)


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

    with pytest.raises(WorkspaceSetupError, match=r"^Worktree setup failed: worktree add failed$"):
        provisioner.prepare(working_directory=working, run_id="run12", count=2)

    assert len(created) == 1
    assert not created[0].path.exists()
    assert not (scratch / "run12").exists()
