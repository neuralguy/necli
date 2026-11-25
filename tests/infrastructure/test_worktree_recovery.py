"""Never erase worktree edits or saved branch commits when run IDs collide."""
from __future__ import annotations

import pytest

from necli.core.models.workspace import WorkspaceSetupError
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import repository, git


def test_reusing_cancelled_worktree_cannot_delete_partial_work(tmp_path):
    root, provisioner = repository(tmp_path)
    lease = provisioner.prepare(working_directory=root, run_id="collision", count=1)[0]
    (lease.path / "partial.txt").write_text("precious\n")

    with pytest.raises(WorkspaceSetupError, match="already exists"):
        provisioner.prepare(working_directory=root, run_id="collision", count=1)

    assert (lease.path / "partial.txt").read_text() == "precious\n"
    assert git(lease.path, "branch", "--show-current") == lease.branch


def test_reusing_committed_branch_cannot_delete_its_unmerged_commit(tmp_path):
    root, provisioner = repository(tmp_path)
    lease = provisioner.prepare(working_directory=root, run_id="saved-branch", count=1)[0]
    (lease.path / "feature.txt").write_text("saved commit\n")
    provisioner.checkpoint(lease=lease, prompt="save", failed=False)
    saved = git(lease.path, "rev-parse", "HEAD")
    provisioner.release(lease=lease)

    with pytest.raises(WorkspaceSetupError, match="branch already exists"):
        provisioner.prepare(working_directory=root, run_id="saved-branch", count=1)

    assert git(root, "rev-parse", lease.branch) == saved
    assert git(root, "cat-file", "-p", saved)


def test_old_unmerged_subagent_commit_survives_stale_cleanup(tmp_path):
    import os
    import subprocess

    root, provisioner = repository(tmp_path)
    lease = provisioner.prepare(working_directory=root, run_id="old-unmerged", count=1)[0]
    (lease.path / "feature.txt").write_text("must stay\n")
    git(lease.path, "add", "feature.txt")
    env = dict(os.environ, GIT_AUTHOR_DATE="2018-01-01T00:00:00+0000",
               GIT_COMMITTER_DATE="2018-01-01T00:00:00+0000")
    result = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                             "commit", "-m", "saved work"], cwd=lease.path, env=env,
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    sha = git(lease.path, "rev-parse", "HEAD")
    provisioner.release(lease=lease)

    assert provisioner._cleanup_stale_branches(root=root, current_run_id="another-run") == 0
    assert git(root, "rev-parse", lease.branch) == sha
