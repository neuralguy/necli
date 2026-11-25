"""Real-Git conflict escalation: commit only after validating a merge worker's edits."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.workspace import WorkspaceSetupError
from tests.agent.subagents.helpers import collaborators, control
from tests.agent.subagents.test_isolated_worktree_dependency_and_merge import git, repository


class Store:
    def __init__(self, path):
        self.run_directory = path
        self.progress_path = path / 'progress.md'
        self.shared_path = path / 'shared.md'


def coordinator(tmp_path, root, provisioner):
    return SubagentOrchestrator(
        model=ModelSelection(provider_id='p', model_id='m'),
        working_dir=str(root), event_sink=Mock(), run_id='branches',
        controls=[control(), control()], max_concurrency=2,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: Store(tmp_path / 'logs'),
        isolate=True, **collaborators(),
    )


def branches(tmp_path, count=2):
    root, provisioner = repository(tmp_path)
    leases = provisioner.prepare(working_directory=root, run_id='branches', count=count)
    for index, lease in enumerate(leases):
        (lease.path / 'base.txt').write_text(f'change {index + 1}\n')
        provisioner.checkpoint(lease=lease, prompt=f'change {index + 1}', failed=False)
    return root, provisioner, leases


def perform_merge(worker, *, resolve=True):
    """Script the same Git actions the merge role must perform through shell."""
    cwd = Path(worker.working_dir)
    assert cwd != Path(worker.project_root)
    parts = worker.prompt.split('Source branches, in order:\n', 1)[1].split('\nFor each source', 1)[0]
    branches = [line.removeprefix('- ') for line in parts.splitlines() if line.startswith('- ')]
    for branch in branches:
        cmd = ["git", "merge", "--no-ff", "--no-edit", branch]
        import subprocess
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
        if result.returncode != 0:
            if not resolve:
                return
            (cwd / 'base.txt').write_text('change 1\nchange 2\n')
            git(cwd, 'add', 'base.txt')
            git(cwd, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '--no-edit')


def test_merge_agent_fixes_real_conflict_after_verify(monkeypatch, tmp_path):
    root, provisioner, leases = branches(tmp_path)
    calls = []

    async def scripted(runner):
        assert runner.role == 'merge'
        assert 'Source branches' in runner.prompt
        calls.append(runner.role)
        perform_merge(runner)
        assert (root / 'base.txt').read_text() == 'base\n'
        return 'Integrated all branches.', []

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    orch = coordinator(tmp_path, root, provisioner)
    response = asyncio.run(orch._merge_final(
        eligible=leases,
        results=[SubagentResult(task_index=i, response=f'change {i+1}', branch=lease.branch,
                                changed_ranges={'base.txt': ('1-1',)})
                 for i, lease in enumerate(leases)],
        store=Store(tmp_path / 'logs'), proof=f'Working directory: {root}',
    ))
    assert calls == ['merge'], response
    assert response.startswith('merge: ok') and 'integration branch' in response
    assert (root / 'base.txt').read_text() == 'base\n'
    assert (Path(orch.integration_worktree) / 'base.txt').read_text() == 'change 1\nchange 2\n'
    for lease in leases:
        assert git(Path(orch.integration_worktree), 'merge-base', '--is-ancestor', lease.branch, 'HEAD', expect_ok=False) == ''
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == ''
    assert (tmp_path / 'logs' / 'results' / 'merge.md').exists()


def test_merge_nudges_three_times_then_rolls_back_only_pending(monkeypatch, tmp_path):
    root, provisioner, leases = branches(tmp_path)
    calls = []

    async def scripted(runner):
        calls.append(len(calls))
        return 'I have finished.', []  # no edits, despite claiming success

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    orch = coordinator(tmp_path, root, provisioner)
    response = asyncio.run(orch._merge_final(
        eligible=leases, results=[], store=Store(tmp_path / 'logs'),
        proof=f'Working directory: {root}',
    ))
    assert len(calls) == 4
    assert 'merge: failed in integration branch' in response and 'after 3 nudges' in response
    assert leases[0].branch in response and 'source branches retained' in response
    assert (root / 'base.txt').read_text() == 'base\n'
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == ''
    assert git(root, 'rev-parse', '-q', '--verify', 'MERGE_HEAD', expect_ok=False) == ''


def test_infrastructure_rejects_unrelated_writes_from_merge_agent(tmp_path):
    root, provisioner, leases = branches(tmp_path)
    assert provisioner.begin_merge(directory=root, branch=leases[0].branch) is None
    conflict = provisioner.begin_merge(directory=root, branch=leases[1].branch)
    assert conflict is not None
    assert conflict.paths == ('base.txt',)
    (root / 'base.txt').write_text('resolved\n')
    (root / 'other.txt').write_text('created by agent\n')
    # The merge worker has no create_file capability, but a shell mistake is
    # still possible. The pending merge is never committed without validation.
    (root / 'base.txt').write_text('<<<<<<< ours\n=======\n>>>>>>> theirs\n')
    with pytest.raises(WorkspaceSetupError, match='markers'):
        provisioner.complete_merge(conflict=conflict)
    (root / 'base.txt').write_text('resolved\n')
    (root / 'existing.txt').write_text('not staged by Git\n')
    # Untracked files remain recoverable; they are never staged automatically.
    provisioner.complete_merge(conflict=conflict)
    assert git(root, 'ls-files', 'other.txt', 'existing.txt') == ''
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == ''


def test_full_workflow_verifies_both_branches_before_conflict_merge(monkeypatch, tmp_path):
    root, provisioner = repository(tmp_path)
    observed = []

    async def scripted(runner):
        if runner.role == "scout":
            return "FINDINGS\nLocated code\nCODE\nIMPORTS\nnone", []

        current = Path(runner.working_dir)
        if runner.role == 'implement':
            (current / 'base.txt').write_text(f'change {runner.index + 1}\n')
            observed.append(('implement', runner.index))
            return ('IMPLEMENTATION\nDone\nCHANGED\nbase.txt - edited\n'
                    'VERIFICATION\nmanual - passed', [])
        if runner.role == 'verify':
            observed.append(('verify', runner.index))
            assert (root / 'base.txt').read_text() == 'base\n'
            assert (current / 'base.txt').read_text() == f'change {runner.index - 1}\n'
            assert 'merge' not in runner.dep_context.lower()
            return (f'CHECKED\nbase.txt - inspected\nGOAL\n'
                    f'[{runner.index - 1}.1] branch implemented - ✅\nOUTSTANDING\nnone', [])
        assert runner.role == 'merge'
        assert sum(kind == 'verify' for kind, _ in observed) == 2
        observed.append(('merge', runner.index))
        perform_merge(runner)
        assert (root / 'base.txt').read_text() == 'base\n'
        return 'Integrated all branches.', []

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id='p', model_id='m'),
        working_dir=str(root), event_sink=Mock(), run_id='full-pipeline',
        controls=[control() for _ in range(4)], max_concurrency=4,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(tmp_path / 'runs'),
        isolate=True, **collaborators(),
    )
    results = asyncio.run(orch.run([
        SubagentTask(prompt='fix 1', role='implement', phase_index=1, acceptance=['branch implemented']),
        SubagentTask(prompt='fix 2', role='implement', phase_index=1, acceptance=['branch implemented']),
        SubagentTask(prompt='verify 1', role='verify', phase_index=2, depends_on=[1]),
        SubagentTask(prompt='verify 2', role='verify', phase_index=2, depends_on=[2]),
    ]))
    assert [result.status for result in results] == ['ok'] * 4
    assert [kind for kind, _ in observed] == ['implement', 'implement', 'verify', 'verify', 'merge']
    assert 'integration branch:' in orch.merge_status
    assert (root / 'base.txt').read_text() == 'base\n'
    assert (Path(orch.integration_worktree) / 'base.txt').read_text() == 'change 1\nchange 2\n'


class WorkflowStore(Store):
    def initialize(self, *, total):
        self.run_directory.mkdir(exist_ok=True, parents=True)

    async def append(self, *, result, total):
        pass


def test_conflicting_dependencies_are_resolved_before_group_verify(monkeypatch, tmp_path):
    root, provisioner = repository(tmp_path)
    sequence = []

    async def scripted(worker):
        if worker.role == "scout":
            return "FINDINGS\nLocated code\nCODE\nIMPORTS\nnone", []

        current = Path(worker.working_dir)
        if worker.role == 'implement':
            (current / 'base.txt').write_text(f'change {worker.index + 1}\n')
            sequence.append('implement')
            return ('IMPLEMENTATION\nDone\nCHANGED\nbase.txt - edited\n'
                    'VERIFICATION\nmanual - passed', [])
        if worker.role == 'merge':
            sequence.append('merge')
            assert current != root
            perform_merge(worker)
            return 'Integrated.', []
        assert worker.role == 'verify'
        sequence.append('verify')
        assert (current / 'base.txt').read_text() == 'change 1\nchange 2\n'
        assert 'merge' not in worker.dep_context.lower()
        assert worker.lease.base_sha == git(current, 'rev-parse', 'HEAD')
        assert provisioner.changed_ranges(lease=worker.lease) == {}
        return ('CHECKED\nbase.txt - both edits inspected\nGOAL\n'
                '[1.1] accepted - ✅\n[2.1] accepted - ✅\nOUTSTANDING\nnone', [])

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id='p', model_id='m'),
        working_dir=str(root), event_sink=Mock(), run_id='group-verify',
        controls=[control() for _ in range(3)], max_concurrency=3,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(tmp_path / 'runs'),
        isolate=True, **collaborators(),
    )
    results = asyncio.run(orch.run([
        SubagentTask(prompt='fix 1', role='implement', phase_index=1, acceptance=['accepted']),
        SubagentTask(prompt='fix 2', role='implement', phase_index=1, acceptance=['accepted']),
        SubagentTask(prompt='group verify', role='verify', phase_index=2, depends_on=[1, 2]),
    ]))
    assert [result.status for result in results] == ['ok'] * 3
    assert sequence == ['implement', 'implement', 'merge', 'verify', 'merge']
    assert (root / 'base.txt').read_text() == 'base\n'
    assert (Path(orch.integration_worktree) / 'base.txt').read_text() == 'change 1\nchange 2\n'
    assert 'integration branch:' in orch.merge_status


def test_intermediate_merge_failure_skips_dependent_verification(monkeypatch, tmp_path):
    root, provisioner = repository(tmp_path)
    roles = []

    async def scripted(worker):
        if worker.role == "scout":
            return "FINDINGS\nLocated code\nCODE\nIMPORTS\nnone", []

        roles.append(worker.role)
        if worker.role == 'implement':
            (Path(worker.working_dir) / 'base.txt').write_text(f'change {worker.index + 1}\n')
            return ('IMPLEMENTATION\nDone\nCHANGED\nbase.txt - edited\n'
                    'VERIFICATION\nmanual - ok', [])
        if worker.role == 'verify':
            pytest.fail('verify must not run on an unresolved multi-parent worktree')
        return 'done', []

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', scripted)
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id='p', model_id='m'),
        working_dir=str(root), event_sink=Mock(), run_id='failed-group',
        controls=[control() for _ in range(3)], max_concurrency=3,
        provisioner=provisioner, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: WorkflowStore(tmp_path / 'runs'),
        isolate=True, **collaborators(),
    )
    results = asyncio.run(orch.run([
        SubagentTask(prompt='one', role='implement', phase_index=1, acceptance=['accepted']),
        SubagentTask(prompt='two', role='implement', phase_index=1, acceptance=['accepted']),
        SubagentTask(prompt='verify', role='verify', phase_index=2, depends_on=[1, 2]),
    ]))
    assert [r.status for r in results] == ['ok', 'ok', 'error']
    assert 'dependency_workspace_failed' in results[2].error
    assert 'merge' in roles and 'verify' not in roles
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == ''
    assert git(root, 'rev-parse', '-q', '--verify', 'MERGE_HEAD', expect_ok=False) == ''
    assert 'merge: not published' in orch.merge_status


def test_merge_agent_cannot_commit_unrelated_tracked_edits(tmp_path):
    root, provisioner, leases = branches(tmp_path)
    (root / 'tracked.txt').write_text('original\n')
    git(root, 'add', 'tracked.txt')
    git(root, 'commit', '-qm', 'track another file')
    assert provisioner.begin_merge(directory=root, branch=leases[0].branch) is None
    conflict = provisioner.begin_merge(directory=root, branch=leases[1].branch)
    assert conflict is not None
    (root / 'base.txt').write_text('resolved\n')
    (root / 'tracked.txt').write_text('unrelated edit\n')
    with pytest.raises(WorkspaceSetupError, match='unrelated'):
        provisioner.complete_merge(conflict=conflict)
    provisioner.abort_merge(conflict=conflict)
    # Git abort preserves unrelated model writes rather than deleting unknown work.
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == 'M tracked.txt'
    assert (root / 'tracked.txt').read_text() == 'unrelated edit\n'
    assert not git(root, 'rev-parse', '-q', '--verify', 'MERGE_HEAD', expect_ok=False)


def test_merge_role_cannot_run_quoted_git_via_shell(tmp_path):
    from necli.core.models.tools import ToolCall
    from tests.agent.subagents.helpers import runner as make_runner

    worker = make_runner(
        index=1, prompt='merge', provider_id='p', model_id='m', proof='test',
        event_sink=Mock(), run_id='run', control=control(), lease=None,
        role='merge', project_root=str(tmp_path),
    )
    forbidden = asyncio.run(worker._execute_tool_calls(calls=[ToolCall(
        command="sh -c 'git status'", tool_name='shell',
        args={'command': "sh -c 'git status'"},
    )]))
    assert forbidden[0].status == 'error'
    assert 'Git is restricted' in forbidden[0].output
    assert {item['function']['name'] for item in worker._tools_schema()} <= {
        'grep', 'read', 'patch_file', 'shell',
    }


def test_cancelled_merge_agent_aborts_pending_git_conflict(monkeypatch, tmp_path):
    root, provisioner, leases = branches(tmp_path)

    async def cancelled(worker):
        raise asyncio.CancelledError()

    monkeypatch.setattr(_ApiSubagentRunner, '_call_model', cancelled)
    orch = coordinator(tmp_path, root, provisioner)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orch._merge_final(
            eligible=leases, results=[], store=Store(tmp_path / 'logs'),
            proof=f'Working directory: {root}',
        ))
    assert (root / 'base.txt').read_text() == 'base\n'
    assert git(root, 'status', '--porcelain', '--untracked-files=no') == ''
    assert git(root, 'rev-parse', '-q', '--verify', 'MERGE_HEAD', expect_ok=False) == ''


def test_merge_role_can_run_git_in_its_own_workspace_but_implement_cannot(tmp_path):
    from necli.core.models.tools import ToolCall
    from tests.agent.subagents.helpers import runner as make_runner

    root, provisioner = repository(tmp_path)
    target = provisioner.create_integration(working_directory=root, run_id='role-permissions', slot=1001)

    def worker(role):
        runner = make_runner(
            index=0, prompt='check status', provider_id='p', model_id='m', proof='test',
            event_sink=Mock(), run_id='run', control=control(), lease=target,
            role=role, project_root=str(root),
        )
        return runner

    merge = worker('merge')
    allowed = asyncio.run(merge._execute_tool_calls(calls=[ToolCall(
        command='git status --porcelain', tool_name='shell',
        args={'command': 'git status --porcelain'},
    )]))
    assert allowed[0].status != 'error', allowed[0].output

    denied = asyncio.run(worker('implement')._execute_tool_calls(calls=[ToolCall(
        command='git status --porcelain', tool_name='shell',
        args={'command': 'git status --porcelain'},
    )]))
    assert denied[0].status == 'error'
    assert 'Git is restricted' in denied[0].output

    destructive = ('git reset --hard', 'git checkout main', 'git push origin main',
                   'git merge -s ours origin/main', 'git merge --strategy=ours main',
                   'git merge -X ours main', 'git status && git reset --hard',
                   'git merge --autostash subagent/run-1', 'git commit --amend',
                   'git commit --no-verify -m bypass', 'git add ../outside',
                   'git diff --output=/tmp/output', 'git status &',
                   'git show $(touch /tmp/output)', 'git add -- .git/config',
                   "sh -c 'git status'")
    for command in destructive:
        response = asyncio.run(merge._execute_tool_calls(calls=[ToolCall(
            command=command, tool_name='shell', args={'command': command},
        )]))
        assert response[0].status == 'error', command


def test_integration_rejects_missing_parent_and_unfinished_merge(tmp_path):
    root, provisioner, sources = branches(tmp_path)
    target = provisioner.create_integration(working_directory=root, run_id='branches', slot=1042)
    with pytest.raises(WorkspaceSetupError, match='missing predecessor'):
        provisioner.validate_integration(lease=target, predecessors=sources)
    git(target.path, 'merge', '--no-ff', '--no-edit', sources[0].branch)
    # The second source should create a conflict; an uncommitted merge is never acceptable.
    import subprocess
    result = subprocess.run(['git', 'merge', '--no-ff', '--no-edit', sources[1].branch],
                            cwd=target.path, capture_output=True, text=True)
    assert result.returncode != 0
    with pytest.raises(WorkspaceSetupError, match='unfinished Git merge'):
        provisioner.validate_integration(lease=target, predecessors=sources)
    assert (root / 'base.txt').read_text() == 'base\n'


@pytest.fixture(autouse=True)
def legacy_merge_test_skips_new_integration_review(monkeypatch):
    """Earlier checkpoints test merge mechanics; CP07 tests the new gate itself."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator

    async def approved(*args, **kwargs):
        return True, "legacy merge test"

    monkeypatch.setattr(SubagentOrchestrator, "_review_integration", approved)
