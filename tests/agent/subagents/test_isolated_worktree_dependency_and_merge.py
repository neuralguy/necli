"""Real Git regression checks for isolated dependency and verification workspaces."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.models.workspace import WorkspaceSetupError
from necli.infrastructure.workspace.git import GitWorktreeProvisioner
from tests.agent.subagents.helpers import control, runner as make_runner


def git(path: Path, *args: str, expect_ok: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=path, text=True, capture_output=True, timeout=30)
    if expect_ok:
        assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def repository(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "base.txt").write_text("base\n")
    git(root, "add", "base.txt")
    git(root, "commit", "-qm", "initial")
    return root, GitWorktreeProvisioner(scratch_root=tmp_path / "subagents")


def test_dependent_implement_gets_predecessor_code_without_inherited_diff(tmp_path):
    root, workspace = repository(tmp_path)
    first, second = workspace.prepare(working_directory=root, run_id="deps", count=2)
    (first.path / "feature.txt").write_text("from first\n")
    before = workspace.checkpoint(lease=first, prompt="first", failed=False)
    assert before.has_changes and first.path.exists()
    second = workspace.inherit(lease=second, predecessors=(first,))
    assert (second.path / "feature.txt").read_text() == "from first\n"
    assert second.base_sha == before.commit_sha
    assert workspace.changed_ranges(lease=second) == {}
    (second.path / "feature.txt").write_text("from second\n")
    after = workspace.checkpoint(lease=second, prompt="second", failed=False)
    assert after.files_changed == ("feature.txt",)
    assert workspace.changed_ranges(lease=second) == {"feature.txt": ("1-1",)}
    assert (root / "feature.txt").exists() is False  # nothing before final merge
    assert workspace.merge_into_working_branch(working_directory=root, leases=(first, second)).startswith("merge: ok")
    assert (root / "feature.txt").read_text() == "from second\n"
    assert first.path.exists() and second.path.exists()
    workspace.release(first)
    workspace.release(second)


def test_verify_can_inspect_combined_implementation_tree(tmp_path):
    root, workspace = repository(tmp_path)
    one, two, verifier = workspace.prepare(working_directory=root, run_id="verify", count=3)
    (one.path / "one.py").write_text("one = 1\n")
    (two.path / "two.py").write_text("two = 2\n")
    workspace.checkpoint(lease=one, prompt="first", failed=False)
    workspace.checkpoint(lease=two, prompt="second", failed=False)
    verifier = workspace.inherit(lease=verifier, predecessors=(one, two))
    assert (verifier.path / "one.py").exists()
    assert (verifier.path / "two.py").exists()
    assert not (root / "one.py").exists()  # verify must precede final merge
    assert workspace.changed_ranges(lease=verifier) == {}
    outcome = workspace.checkpoint(lease=verifier, prompt="verify", failed=True)
    assert not outcome.has_changes
    assert workspace.merge_into_working_branch(working_directory=root, leases=(one, two)).startswith("merge: ok")
    assert (root / "one.py").exists() and (root / "two.py").exists()
    for lease in (one, two, verifier):
        workspace.release(lease)


def test_dependency_conflict_aborts_without_launching_task(tmp_path):
    root, workspace = repository(tmp_path)
    one, two, successor = workspace.prepare(working_directory=root, run_id="conflicts", count=3)
    (one.path / "base.txt").write_text("one\n")
    (two.path / "base.txt").write_text("two\n")
    workspace.checkpoint(lease=one, prompt="one", failed=False)
    workspace.checkpoint(lease=two, prompt="two", failed=False)
    with pytest.raises(WorkspaceSetupError, match="conflicting predecessor branches"):
        workspace.inherit(lease=successor, predecessors=(one, two))
    assert git(successor.path, "status", "--porcelain", "--untracked-files=no") == ""
    assert git(successor.path, "rev-parse", "-q", "--verify", "MERGE_HEAD", expect_ok=False) == ""
    assert (root / "base.txt").read_text() == "base\n"
    for lease in (one, two, successor):
        workspace.release(lease)


def test_final_merge_conflict_is_rolled_back_with_partial_merge_report(tmp_path):
    root, workspace = repository(tmp_path)
    one, two = workspace.prepare(working_directory=root, run_id="merge-conflict", count=2)
    (one.path / "base.txt").write_text("one\n")
    (two.path / "base.txt").write_text("two\n")
    workspace.checkpoint(lease=one, prompt="one", failed=False)
    workspace.checkpoint(lease=two, prompt="two", failed=False)
    report = workspace.merge_into_working_branch(working_directory=root, leases=(one, two))
    assert "merge: failed on" in report and "merged: subagent/merge-conflict-1" in report
    assert (root / "base.txt").read_text() == "one\n"
    assert git(root, "status", "--porcelain", "--untracked-files=no") == ""
    assert not (root / ".git" / "MERGE_HEAD").exists()
    for lease in (one, two):
        workspace.release(lease)


def test_final_merge_never_overwrites_users_uncommitted_tracked_files(tmp_path):
    root, workspace = repository(tmp_path)
    lease = workspace.prepare(working_directory=root, run_id="dirty", count=1)[0]
    (lease.path / "feature.txt").write_text("new\n")
    workspace.checkpoint(lease=lease, prompt="add", failed=False)
    (root / "base.txt").write_text("precious changes\n")
    report = workspace.merge_into_working_branch(working_directory=root, leases=(lease,))
    assert "not performed" in report
    assert not (root / "feature.txt").exists()
    assert (root / "base.txt").read_text() == "precious changes\n"
    workspace.release(lease)


def test_committed_partial_implementation_is_inherited_for_verification(tmp_path):
    root, workspace = repository(tmp_path)
    one, verify = workspace.prepare(working_directory=root, run_id="partial", count=2)
    (one.path / "partial.txt").write_text("unfinished\n")
    result = workspace.checkpoint(lease=one, prompt="partial", failed=False)
    assert result.has_changes
    verify = workspace.inherit(lease=verify, predecessors=(one,))
    assert (verify.path / "partial.txt").read_text() == "unfinished\n"
    for lease in (one, verify):
        workspace.release(lease)


def test_verify_shell_cwd_restricts_to_declared_implementation_worktrees(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    allowed = tmp_path / "source"
    allowed.mkdir()
    worker = make_runner(
        index=2, prompt="verify", provider_id="p", model_id="m", proof="test",
        event_sink=Mock(), run_id="run", control=control(), lease=None,
        role="verify", project_root=str(root),
    )
    worker.allowed_verify_cwds = frozenset({str(allowed.resolve())})
    worker.catalog.descriptors = lambda *, mode: [ToolDescriptor(
        name="shell", description="run", category="process",
        input_schema={"type": "object", "properties": {"command": {"type": "string"}}},
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.PLANNING}),
                          scheduling="serial", stream_phase="inline"),
    )]
    seen = []

    async def execute(*, call, working_directory):
        seen.append(working_directory)
        return ToolResult(name="shell", status="ok", output="ok")

    worker.executor = Mock(execute=AsyncMock(side_effect=execute))
    schema = worker._tools_schema()[0]["function"]["parameters"]
    assert "cwd" in schema["properties"]
    rejected = asyncio.run(worker._execute_tool_calls(calls=[ToolCall(
        command="", tool_name="shell", args={"command": "pwd", "cwd": str(tmp_path)}
    )]))
    assert rejected[0].status == "error" and seen == []
    accepted = asyncio.run(worker._execute_tool_calls(calls=[ToolCall(
        command="", tool_name="shell", args={"command": "pwd", "cwd": str(allowed)}
    )]))
    assert accepted[0].status == "ok" and seen == [allowed]


def test_orchestrator_isolate_verify_before_final_merge(monkeypatch, tmp_path):
    """Execute real worktree phases through the public coordinator, then merge."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
    from necli.application.agent.subagents.scheduler import SubagentScheduler
    from necli.core.models.agent import ModelSelection
    from necli.core.models.subagents import SubagentTask
    from tests.agent.subagents.helpers import collaborators

    root, workspace = repository(tmp_path)
    seen = []

    async def scripted(worker):
        if worker.role == "scout":
            return "FINDINGS\nLocated code\nCODE\nIMPORTS\nnone", []

        current = Path(worker.working_dir)
        assert current != root
        if worker.role == "implement":
            assert (root / "base.txt").read_text() == "base\n"
            (current / "base.txt").write_text("fixed\n")
            return "IMPLEMENTATION\nFixed code\nCHANGED\nbase.txt - replaced\nVERIFICATION\nmanual - passed", []
        if worker.role == "merge":
            branches = worker.prompt.split("Source branches, in order:\n", 1)[1].split("\nFor each source", 1)[0]
            for line in branches.splitlines():
                if line.startswith("- "):
                    git(Path(worker.working_dir), "merge", "--no-ff", "--no-edit", line[2:])
            assert (root / "base.txt").read_text() == "base\n"
            return "Integrated source branches", []
        assert worker.role == "verify"
        seen.append(worker.dep_context)
        assert (current / "base.txt").read_text() == "fixed\n"
        assert (root / "base.txt").read_text() == "base\n"  # not merged yet
        assert "CHANGED (runtime)\nbase.txt - 1-1" in worker.dep_context
        assert worker.allowed_verify_cwds
        return "CHECKED\nbase.txt - fixed\nGOAL\n[1.1] New content - ✅\nOUTSTANDING\nnone", []

    class Store:
        def __init__(self):
            self.run_directory = tmp_path / "logs"
            self.progress_path = self.run_directory / "progress.md"
            self.shared_path = self.run_directory / "shared.md"
            self.results = []

        def initialize(self, *, total):
            self.run_directory.mkdir(exist_ok=True)

        async def append(self, *, result, total):
            self.results.append(result)

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", scripted)
    store = Store()
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=Mock(), run_id="e2e", controls=[control(), control()],
        max_concurrency=2, provisioner=workspace, preset_service=Mock(load=Mock(return_value=None)),
        scheduler=SubagentScheduler(), store_factory=lambda **kwargs: store,
        isolate=True, **collaborators(),
    )
    results = asyncio.run(orch.run([
        SubagentTask(prompt="fix", role="implement", acceptance=["New content"], phase_index=1),
        SubagentTask(prompt="verify", role="verify", depends_on=[1], phase_index=2),
    ]))
    assert [r.status for r in results] == ["ok", "ok"]
    assert seen and orch.merge_status.startswith("merge: ok")
    assert (root / "base.txt").read_text() == "base\n"
    assert (Path(orch.integration_worktree) / "base.txt").read_text() == "fixed\n"
    assert not (tmp_path / "subagents" / "e2e" / "sub-1").exists()
    assert not (tmp_path / "subagents" / "e2e" / "sub-2").exists()


def test_verifier_changes_are_rejected_and_not_committed(monkeypatch, tmp_path):
    """A verifier may inspect the source but must not persist accidental writes."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
    from necli.application.agent.subagents.scheduler import SubagentScheduler
    from necli.core.models.agent import ModelSelection
    from necli.core.models.subagents import SubagentTask
    from tests.agent.subagents.helpers import collaborators

    root, workspace = repository(tmp_path)
    async def scripted(worker):
        (Path(worker.working_dir) / "base.txt").write_text("bad write\n")
        return "CHECKED\nself - checked\nGOAL\n[1.1] Read-only - ✅\nOUTSTANDING\nnone", []

    class Store:
        run_directory = tmp_path / "logs"
        progress_path = run_directory / "progress.md"
        shared_path = run_directory / "shared.md"
        def initialize(self, *, total):
            self.run_directory.mkdir(exist_ok=True)
        async def append(self, *, result, total):
            pass

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", scripted)
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=Mock(), run_id="readonly", controls=[control()],
        max_concurrency=1, provisioner=workspace, preset_service=Mock(load=Mock(return_value=None)),
        scheduler=SubagentScheduler(), store_factory=lambda **kwargs: Store(),
        isolate=True, **collaborators(),
    )
    result = asyncio.run(orch.run([SubagentTask(
        prompt="verify", role="verify", acceptance=["Read-only"], phase_index=1,
    )]))[0]
    assert result.status == "error" and "read-only" in result.error
    assert (root / "base.txt").read_text() == "base\n"


def test_verifier_writing_into_source_worktree_is_detected(monkeypatch, tmp_path):
    """A verifier cannot silently alter an implementation through shell cwd."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
    from necli.application.agent.subagents.scheduler import SubagentScheduler
    from necli.core.models.agent import ModelSelection
    from necli.core.models.subagents import SubagentTask
    from tests.agent.subagents.helpers import collaborators

    root, workspace = repository(tmp_path)

    async def scripted(worker):
        if worker.role == "scout":
            return "FINDINGS\nLocated code\nCODE\nIMPORTS\nnone", []

        if worker.role == "implement":
            (Path(worker.working_dir) / "base.txt").write_text("fixed\n")
            return "IMPLEMENTATION\nDone\nCHANGED\nbase.txt - updated\nVERIFICATION\nsyntax - ok", []
        source = Path(next(iter(worker.allowed_verify_cwds)))
        (source / "untracked_by_verifier.txt").write_text("bad\n")
        return "CHECKED\nreading - ok\nGOAL\n[1.1] Works - ✅\nOUTSTANDING\nnone", []

    class Store:
        run_directory = tmp_path / "log"
        progress_path = run_directory / "progress.md"
        shared_path = run_directory / "shared.md"
        def initialize(self, *, total):
            self.run_directory.mkdir(exist_ok=True)
        async def append(self, *, result, total):
            pass

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", scripted)
    orch = SubagentOrchestrator(
        model=ModelSelection(provider_id="p", model_id="m"),
        working_dir=str(root), event_sink=Mock(), run_id="source-dirty",
        controls=[control(), control()], max_concurrency=2,
        provisioner=workspace, preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: Store(), isolate=True, **collaborators(),
    )
    results = asyncio.run(orch.run([
        SubagentTask(prompt="implement", role="implement", acceptance=["Works"], phase_index=1),
        SubagentTask(prompt="verify", role="verify", depends_on=[1], phase_index=2),
    ]))
    assert [result.status for result in results] == ["ok", "error"]
    assert "modified implementation worktree" in results[1].error
    assert (root / "base.txt").read_text() == "base\n"
    assert not (root / "untracked_by_verifier.txt").exists()


@pytest.fixture(autouse=True)
def legacy_merge_test_skips_new_integration_review(monkeypatch):
    """Earlier checkpoints test merge mechanics; CP07 tests the new gate itself."""
    from necli.application.agent.subagents.orchestrator import SubagentOrchestrator

    async def approved(*args, **kwargs):
        return True, "legacy merge test"

    monkeypatch.setattr(SubagentOrchestrator, "_review_integration", approved)
