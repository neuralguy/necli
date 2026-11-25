from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from necli.core.models.workspace import WorkspaceOutcome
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


def test_finalize_commit_failure_cleans_up_and_reports(scratch, tmp_path) -> None:
    """Verify a failed finalize cleans the worktree and reports an empty outcome"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    lease = provisioner.prepare(working_directory=working, run_id="run7", count=1)[0]
    (lease.path / "changed.txt").write_text("changed", encoding="utf-8")
    (lease.path / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")

    outcome = provisioner.finalize(lease=lease, prompt="subagent: task", failed=False)

    assert isinstance(outcome, WorkspaceOutcome)
    assert outcome.has_changes is False
    assert outcome.commit_sha == ""
    assert not lease.path.exists()


def test_finalize_success_without_changes_reports_empty_outcome(scratch, tmp_path) -> None:
    """Verify an unchanged worktree finalizes to an empty neutral outcome"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    lease = provisioner.prepare(working_directory=working, run_id="run8", count=1)[0]

    outcome = provisioner.finalize(lease=lease, prompt="subagent: task", failed=False)

    assert isinstance(outcome, WorkspaceOutcome)
    assert outcome.has_changes is False
    assert outcome.commits_count == 0
    assert not lease.path.exists()


def test_finalize_commits_prompt_subject_format(scratch, tmp_path) -> None:
    """Verify finalize formats the committed subject with the subagent prefix and truncation"""
    working = _prepare_repository(tmp_path=tmp_path)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch)
    lease = provisioner.prepare(working_directory=working, run_id="run9", count=1)[0]
    (lease.path / "changed.txt").write_text("changed", encoding="utf-8")
    long_line = "implement the workspace cleanup " + "x" * 100

    outcome = provisioner.finalize(lease=lease, prompt=f"{long_line}\nsecond line", failed=False)

    subject = _run_git(args=["log", "-1", "--format=%s", lease.branch], cwd=working)

    assert subject == f"subagent: {long_line[:77]}..."
    assert outcome.commit_sha
