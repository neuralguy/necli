"""Resume integrated swarm work safely across runs and checkout changes."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentTask
from necli.core.models.workspace import WorkspaceSetupError
from necli.infrastructure.workspace.git import GitWorktreeProvisioner
from tests.agent.subagents.helpers import collaborators, control
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import git, repository
from tests.agent.subagents.test_merge import WorkflowStore, perform_merge


def runner(*, root, workspace, run_id, workroot, start_from='latest'):
    return SubagentOrchestrator(
        model=ModelSelection(provider_id='p', model_id='m'),
        working_dir=str(root), event_sink=Mock(), run_id=run_id,
        controls=[control(), control()], max_concurrency=2,
        provisioner=workspace, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(workroot / run_id),
        isolate=True, start_from=start_from, **collaborators(),
    )


def test_separate_swarm_runs_resume_latest_without_changing_checkout(monkeypatch, tmp_path):
    root, workspace = repository(tmp_path)
    original = git(root, 'rev-parse', 'HEAD')
    seen = []

    async def scripted(agent):
        if agent.role == "scout":
            return "FINDINGS\nLocated files\nCODE\nIMPORTS\nnone", []

        directory = Path(agent.working_dir)
        run = agent.run_id
        if agent.role == 'implement':
            if run == 'cp06-first':
                assert not (directory / 'first.txt').exists()
                (directory / 'first.txt').write_text('first\n')
            else:
                assert (directory / 'first.txt').read_text() == 'first\n'
                (directory / 'second.txt').write_text('second\n')
            seen.append((run, 'implement'))
            return 'IMPLEMENTATION\nDone.\nCHANGED\nnew file - written\nVERIFICATION\ninspection - ok', []
        if agent.role == 'verify':
            assert (directory / 'first.txt').exists()
            if run == 'cp06-second':
                assert (directory / 'second.txt').exists()
            seen.append((run, 'verify'))
            return 'CHECKED\ncontents - passed\nGOAL\n[1.1] works - ✅\nOUTSTANDING\nnone', []
        assert agent.role == 'merge'
        perform_merge(agent)
        seen.append((run, 'merge'))
        return 'Integrated source branches', []

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    tasks = [
        SubagentTask(prompt='make change', role='implement', acceptance=['works'], phase_index=1),
        SubagentTask(prompt='verify', role='verify', depends_on=[1], phase_index=2),
    ]
    first = runner(root=root, workspace=workspace, run_id='cp06-first', workroot=tmp_path)
    first_results = asyncio.run(first.run(tasks))
    assert [r.status for r in first_results] == ['ok', 'ok']
    first_sha = workspace.resolve_handoff(working_directory=root).base_sha
    assert first_sha != original
    assert git(root, 'rev-parse', 'HEAD') == original
    assert not (root / 'first.txt').exists()

    # A fresh provisioner simulates a new necli process, not just the same session.
    workspace = GitWorktreeProvisioner(scratch_root=tmp_path / 'subagents')
    second = runner(root=root, workspace=workspace, run_id='cp06-second', workroot=tmp_path)
    second_results = asyncio.run(second.run(tasks))
    assert [r.status for r in second_results] == ['ok', 'ok']
    latest_sha = workspace.resolve_handoff(working_directory=root).base_sha
    assert first_sha != latest_sha
    assert git(root, 'merge-base', '--is-ancestor', first_sha, latest_sha, expect_ok=False) == ''
    assert git(root, 'rev-parse', 'HEAD') == original
    assert not (root / 'second.txt').exists()
    assert (Path(second.integration_worktree) / 'first.txt').exists()
    assert (Path(second.integration_worktree) / 'second.txt').exists()
    assert seen == [
        ('cp06-first', 'implement'), ('cp06-first', 'verify'), ('cp06-first', 'merge'),
        ('cp06-second', 'implement'), ('cp06-second', 'verify'), ('cp06-second', 'merge'),
    ]


def test_explicit_start_from_working_resets_chain(tmp_path):
    root, workspace = repository(tmp_path)
    checkout_sha = git(root, 'rev-parse', 'HEAD')
    handoff = workspace.resolve_handoff(working_directory=root)
    first = workspace.prepare(working_directory=root, run_id='one', count=1)[0]
    (first.path / 'change.txt').write_text('from first\n')
    workspace.checkpoint(lease=first, prompt='change', failed=False)
    target = workspace.create_integration(working_directory=root, run_id='one', slot=1001)
    git(target.path, 'merge', '--no-ff', '--no-edit', first.branch)
    workspace.validate_integration(lease=target, predecessors=[first])
    published = workspace.publish_handoff(working_directory=root, lease=target, handoff=handoff)
    latest_handoff = workspace.resolve_handoff(working_directory=root)
    assert (latest_handoff.base_sha, latest_handoff.previous_sha) == (published, published)
    fresh_handoff = workspace.resolve_handoff(working_directory=root, start_from='working')
    assert (fresh_handoff.base_sha, fresh_handoff.previous_sha) == (checkout_sha, published)
    new = workspace.prepare(working_directory=root, run_id='fresh', count=1, base_sha=fresh_handoff.base_sha)[0]
    assert not (new.path / 'change.txt').exists()
    (new.path / 'another.txt').write_text('new chain\n')
    workspace.checkpoint(lease=new, prompt='new chain', failed=False)
    new_target = workspace.create_integration(working_directory=root, run_id='fresh', slot=1001, base_sha=fresh_handoff.base_sha)
    git(new_target.path, 'merge', '--no-ff', '--no-edit', new.branch)
    workspace.validate_integration(lease=new_target, predecessors=[new])
    successor = workspace.publish_handoff(working_directory=root, lease=new_target, handoff=fresh_handoff)
    assert workspace.resolve_handoff(working_directory=root).base_sha == successor
    assert not (new_target.path / 'change.txt').exists()


def test_parallel_runs_cannot_overwrite_handoff(tmp_path):
    root, workspace = repository(tmp_path)
    handoff = workspace.resolve_handoff(working_directory=root)
    assert handoff.previous_sha is None
    one, two = workspace.prepare(working_directory=root, run_id='parallel', count=2, base_sha=handoff.base_sha)
    for lease in (one, two):
        (lease.path / f'{lease.index}.txt').write_text('value\n')
        workspace.checkpoint(lease=lease, prompt='value', failed=False)
    for slot, lease in ((1001, one), (1002, two)):
        target = workspace.create_integration(working_directory=root, run_id='parallel', slot=slot, base_sha=handoff.base_sha)
        git(target.path, 'merge', '--no-ff', '--no-edit', lease.branch)
        workspace.validate_integration(lease=target, predecessors=[lease])
        if slot == 1001:
            winner = workspace.publish_handoff(working_directory=root, lease=target, handoff=handoff)
        else:
            with pytest.raises(WorkspaceSetupError, match='Another swarm run'):
                workspace.publish_handoff(working_directory=root, lease=target, handoff=handoff)
    assert workspace.resolve_handoff(working_directory=root).base_sha == winner


def test_stale_checkout_requires_explicit_rebase_or_restart(tmp_path):
    root, workspace = repository(tmp_path)
    lease = workspace.prepare(working_directory=root, run_id='stale', count=1)[0]
    (lease.path / 'new.txt').write_text('staged\n')
    workspace.checkpoint(lease=lease, prompt='new', failed=False)
    integrated = workspace.create_integration(working_directory=root, run_id='stale', slot=1001)
    git(integrated.path, 'merge', '--no-ff', '--no-edit', lease.branch)
    workspace.publish_handoff(working_directory=root, lease=integrated, handoff=workspace.resolve_handoff(working_directory=root))
    (root / 'base.txt').write_text('different base\n')
    git(root, 'add', 'base.txt')
    git(root, 'commit', '-qm', 'diverge')
    with pytest.raises(WorkspaceSetupError, match="start_from='working'"):
        workspace.resolve_handoff(working_directory=root)
    fresh = workspace.resolve_handoff(working_directory=root, start_from='working')
    assert fresh.base_sha == git(root, 'rev-parse', 'HEAD') and fresh.previous_sha is not None


def test_handoff_survives_removal_of_old_integration_branch(tmp_path):
    root, workspace = repository(tmp_path)
    handoff = workspace.resolve_handoff(working_directory=root)
    original = workspace.prepare(working_directory=root, run_id='retained', count=1)[0]
    (original.path / 'saved.txt').write_text('keep\n')
    workspace.checkpoint(lease=original, prompt='keep', failed=False)
    target = workspace.create_integration(working_directory=root, run_id='retained', slot=1001)
    git(target.path, 'merge', '--no-ff', '--no-edit', original.branch)
    sha = workspace.publish_handoff(working_directory=root, lease=target, handoff=handoff)
    workspace.release(target)
    git(root, 'branch', '-D', target.branch)
    assert workspace.resolve_handoff(working_directory=root).base_sha == sha
    next_lease = workspace.prepare(working_directory=root, run_id='next', count=1, base_sha=sha)[0]
    assert (next_lease.path / 'saved.txt').read_text() == 'keep\n'


def test_checkout_change_during_work_is_not_published(tmp_path):
    root, workspace = repository(tmp_path)
    handoff = workspace.resolve_handoff(working_directory=root)
    lease = workspace.prepare(working_directory=root, run_id='changed-mid-run', count=1,
                              base_sha=handoff.base_sha)[0]
    (lease.path / 'written.txt').write_text('result\n')
    workspace.checkpoint(lease=lease, prompt='write', failed=False)
    target = workspace.create_integration(working_directory=root, run_id='changed-mid-run',
                                          slot=1001, base_sha=handoff.base_sha)
    git(target.path, 'merge', '--no-ff', '--no-edit', lease.branch)
    workspace.validate_integration(lease=target, predecessors=[lease])
    (root / 'base.txt').write_text('user changed checkout\n')
    git(root, 'add', 'base.txt')
    git(root, 'commit', '-qm', 'user work')
    with pytest.raises(WorkspaceSetupError, match='HEAD changed'):
        workspace.publish_handoff(working_directory=root, lease=target, handoff=handoff)
    assert workspace.resolve_handoff(working_directory=root).previous_sha is None
    assert (target.path / 'written.txt').exists()


def test_checkout_branches_have_independent_handoffs(tmp_path):
    root, workspace = repository(tmp_path)
    original = workspace.resolve_handoff(working_directory=root)
    lease = workspace.prepare(working_directory=root, run_id='scoped', count=1,
                              base_sha=original.base_sha)[0]
    (lease.path / 'branch_only.txt').write_text('scoped\n')
    workspace.checkpoint(lease=lease, prompt='scoped', failed=False)
    target = workspace.create_integration(working_directory=root, run_id='scoped', slot=1001,
                                          base_sha=original.base_sha)
    git(target.path, 'merge', '--no-ff', '--no-edit', lease.branch)
    workspace.publish_handoff(working_directory=root, lease=target, handoff=original)
    git(root, 'checkout', '-qb', 'other-branch')
    isolated = workspace.resolve_handoff(working_directory=root)
    assert isolated.previous_sha is None and isolated.ref != original.ref
    assert isolated.base_sha == original.checkout_sha
    git(root, 'checkout', '-')
    assert workspace.resolve_handoff(working_directory=root).previous_sha is not None


@pytest.fixture(autouse=True)
def legacy_merge_test_skips_new_integration_review(monkeypatch):
    """Earlier checkpoints test merge mechanics; CP07 tests the new gate itself."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator

    async def approved(*args, **kwargs):
        return True, "legacy merge test"

    monkeypatch.setattr(SubagentOrchestrator, "_review_integration", approved)
