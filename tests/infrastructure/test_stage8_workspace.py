from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from necli.bootstrap.workspace import create_workspace_provisioner
from necli.core.models.workspace import WorkspaceOutcome, WorkspaceSetupError
from necli.infrastructure.workspace.git import GitWorktreeProvisioner

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRATCH_ROOT = REPOSITORY_ROOT / ".tmp" / "workspace" / "scratch"


@pytest.fixture
def scratch() -> Path:
    """Provide a task-owned scratch root and remove it afterwards"""
    SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)

    yield SCRATCH_ROOT

    import shutil

    shutil.rmtree(SCRATCH_ROOT, ignore_errors=True)

    parent = SCRATCH_ROOT.parent

    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()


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


def _prepare_repository(scratch: Path) -> Path:
    """Create one working directory with an initialized Git repository"""
    working = scratch / "project"
    working.mkdir()
    (working / "seed.txt").write_text("seed", encoding="utf-8")
    _run_git(args=["init"], cwd=working)
    _run_git(args=["config", "user.name", "workspace-test"], cwd=working)
    _run_git(args=["config", "user.email", "workspace-test@local"], cwd=working)
    _run_git(args=["add", "-A"], cwd=working)
    _run_git(args=["commit", "-m", "seed"], cwd=working)

    return working


@pytest.mark.parametrize("nested", [False, True])
def test_default_worktrees_belong_to_current_project(tmp_path: Path, nested: bool) -> None:
    """Verify bootstrap places task and integration worktrees in the project Git directory"""
    working = _prepare_repository(scratch=tmp_path)
    directory = working

    if nested:
        directory = working / "nested"
        directory.mkdir()

    provisioner = create_workspace_provisioner()
    lease = provisioner.prepare(working_directory=directory, run_id="local", count=1)[0]
    integration = provisioner.create_integration(
        working_directory=directory, run_id="local", slot=1,
    )
    review = provisioner.create_integration_review(source=integration, slot=2)

    for index, workspace in enumerate(iterable=(lease, integration, review), start=1):
        assert workspace.path == working / ".git" / "subagents" / "local" / f"sub-{index}"
        assert (workspace.path / "seed.txt").read_text(encoding="utf-8") == "seed"
        assert str(workspace.path) in _run_git(args=["worktree", "list", "--porcelain"], cwd=working)
        provisioner.release(lease=workspace)
        assert not workspace.path.exists()

    assert _run_git(args=["status", "--porcelain"], cwd=working) == ""


def test_default_worktrees_do_not_collide_between_projects(tmp_path: Path) -> None:
    """Verify the same run identifier creates independent worktrees in separate projects"""
    leases = []

    for name in ("first", "second"):
        parent = tmp_path / name
        parent.mkdir()
        working = _prepare_repository(scratch=parent)
        provisioner = create_workspace_provisioner()
        lease = provisioner.prepare(working_directory=working, run_id="same", count=1)[0]
        assert lease.path == working / ".git" / "subagents" / "same" / "sub-1"
        leases.append((provisioner, lease))

    assert leases[0][1].path != leases[1][1].path

    for provisioner, lease in leases:
        provisioner.release(lease=lease)


def test_prepare_creates_one_lease_per_task_with_branch_names(scratch) -> None:
    """Verify prepare creates one lease per task with the run branch naming"""
    working = _prepare_repository(scratch=scratch)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")

    leases = provisioner.prepare(working_directory=working, run_id="run1", count=2)

    assert [lease.index for lease in leases] == [0, 1]
    assert [lease.branch for lease in leases] == ["subagent/run1-1", "subagent/run1-2"]
    assert leases[0].path == scratch / "runtime" / "run1" / "sub-1"
    assert leases[0].path.is_dir()
    assert leases[0].base_sha

    for lease in leases:
        provisioner.release(lease=lease)


def test_prepare_uses_one_base_snapshot_when_source_head_changes_between_tasks(scratch) -> None:
    """Verify every worktree uses the base commit captured before provisioning"""
    working = _prepare_repository(scratch=scratch)
    base_sha = _run_git(args=["rev-parse", "HEAD"], cwd=working)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")
    original = provisioner._create_worktree
    creation_count = 0

    def create_with_source_change(*, root: Path, index: int, run_id: str, base_sha: str):
        nonlocal creation_count

        if creation_count == 1:
            (working / "later.txt").write_text("later", encoding="utf-8")
            _run_git(args=["add", "-A"], cwd=working)
            _run_git(args=["commit", "-m", "later"], cwd=working)

        creation_count += 1

        return original(root=root, index=index, run_id=run_id, base_sha=base_sha)

    provisioner._create_worktree = create_with_source_change
    leases = provisioner.prepare(working_directory=working, run_id="run-base", count=2)

    assert [lease.base_sha for lease in leases] == [base_sha, base_sha]

    for lease in leases:
        assert _run_git(args=["rev-parse", "HEAD"], cwd=lease.path) == base_sha
        assert not (lease.path / "later.txt").exists()
        provisioner.release(lease=lease)


def test_finalize_success_commits_and_returns_neutral_metadata(scratch) -> None:
    """Verify a successful finalize commits and returns neutral outcome metadata"""
    working = _prepare_repository(scratch=scratch)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")
    lease = provisioner.prepare(working_directory=working, run_id="run2", count=1)[0]
    (lease.path / "changed.txt").write_text("changed", encoding="utf-8")

    outcome = provisioner.finalize(lease=lease, prompt="subagent: task", failed=False)

    assert isinstance(outcome, WorkspaceOutcome)
    assert outcome.has_changes is True
    assert outcome.commits_count == 1
    assert "changed.txt" in outcome.files_changed
    assert outcome.commit_sha

    assert not lease.path.exists()
    assert _run_git(args=["branch", "--list", lease.branch], cwd=working)

    branch_head = _run_git(args=["rev-parse", lease.branch], cwd=working)
    assert branch_head == outcome.commit_sha


def test_finalize_failed_retains_worktree_with_changes(scratch) -> None:
    """Verify a failed finalize keeps the worktree when uncommitted changes exist"""
    working = _prepare_repository(scratch=scratch)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")
    lease = provisioner.prepare(working_directory=working, run_id="run3", count=1)[0]
    (lease.path / "partial.txt").write_text("partial", encoding="utf-8")

    outcome = provisioner.finalize(lease=lease, prompt="", failed=True)

    assert outcome.has_changes is True
    assert "partial.txt" in outcome.files_changed
    assert outcome.commits_count == 0
    assert lease.path.exists()

    provisioner.release(lease=lease)


def test_finalize_failed_without_changes_cleans_up(scratch) -> None:
    """Verify a failed finalize without changes removes the worktree"""
    working = _prepare_repository(scratch=scratch)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")
    lease = provisioner.prepare(working_directory=working, run_id="run4", count=1)[0]

    outcome = provisioner.finalize(lease=lease, prompt="", failed=True)

    assert outcome.has_changes is False
    assert not lease.path.exists()


def test_prepare_rolls_back_partial_setup_with_exact_errors(scratch) -> None:
    """Verify partial setup rolls back created leases with exact error messages"""
    working = _prepare_repository(scratch=scratch)
    provisioner = GitWorktreeProvisioner(scratch_root=scratch / "runtime")
    provisioner.prepare(working_directory=working, run_id="run5", count=2)

    created = scratch / "runtime" / "run5"

    assert created.is_dir()

    (created / "sub-1" / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(WorkspaceSetupError, match=r"^Git setup failed: "):
        provisioner.prepare(working_directory=working / "missing", run_id="run6", count=1)

    with pytest.raises(WorkspaceSetupError, match=r"^Worktree setup failed: "):
        blocking = created / "sub-1"
        subprocess.run(args=["rm", "-rf", str(blocking)], check=True, timeout=30)
        blocking.mkdir()
        (blocking / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
        provisioner.prepare(working_directory=working, run_id="run5", count=1)
