import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.orchestrator import SubagentOrchestrator
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.agent import ModelSelection
from necli.core.models.subagents import SubagentTask
from necli.core.models.workspace import WorkspaceLease, WorkspaceOutcome, WorkspaceSetupError
from tests.agent.subagents.helpers import collaborators, control


class Provisioner:
    """Serve neutral workspace operations without Git access"""

    def __init__(self, *, leases=(), error=None):
        """Store preparation outcomes and released leases"""
        self.leases = leases
        self.error = error
        self.released = []

    def resolve_handoff(self, *, working_directory, start_from="latest"):
        from necli.core.models.workspace import WorkspaceHandoff
        return WorkspaceHandoff("mock-base", None, "mock-base", "refs/mock")

    def prepare(self, *, working_directory, run_id, count, base_sha=None):
        """Return prepared leases or raise the actual setup error"""
        if self.error is not None:
            raise self.error

        return self.leases

    def checkpoint(self, *, lease, prompt, failed):
        """Return canonical finalized workspace metadata"""
        return WorkspaceOutcome(
            commit_sha="sha",
            commits_count=1,
            files_changed=("a.py",),
            diff_stat="1 +",
            has_changes=True,
        )

    def has_uncommitted_changes(self, *, lease):
        return False

    def merge_into_working_branch(self, *, working_directory, leases):
        return "merge: no implementation changes"

    def release(self, *, lease):
        """Record explicit cleanup requests"""
        self.released.append(lease)


class Store:
    """Record canonical scratch persistence calls"""

    def __init__(self, *, directory):
        """Store paths and progress state"""
        self.run_directory = Path(directory)
        self.progress_path = self.run_directory / "progress.md"
        self.shared_path = self.run_directory / "shared.md"
        self.total = None
        self.results = []

    def initialize(self, *, total):
        """Record initialization before execution"""
        self.total = total

    async def append(self, *, result, total):
        """Record canonical results and matching task totals"""
        assert self.total == total
        self.results.append(result)


def instance(*, tmp_path, store, provisioner, count=1, isolate=False):
    """Construct orchestration with explicit runtime services"""
    return SubagentOrchestrator(
        model=ModelSelection(provider_id="prov", model_id="m"),
        working_dir=str(tmp_path),
        event_sink=Mock(),
        run_id="run",
        controls=[control() for _ in range(count)],
        max_concurrency=1,
        provisioner=provisioner,
        preset_service=Mock(load=Mock(return_value=None)),
        scheduler=SubagentScheduler(),
        store_factory=lambda **kwargs: store,
        isolate=isolate,
        **collaborators(),
    )


def test_required_model_selection_replaces_missing_session(monkeypatch, tmp_path):
    """Execute without provider session construction through explicit model selection"""

    async def response(runner):
        """Return one scripted response"""
        return "FINDINGS\nresponse\nCODE\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", response)
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner())
    results = asyncio.run(orchestration.run(tasks=[SubagentTask(prompt="t", role="scout")]))
    assert results[0].response == "FINDINGS\nresponse\nCODE\nIMPORTS\nnone"
    assert results[0].error is None


@pytest.mark.parametrize(
    "message",
    [
        "Git setup failed: Working directory does not exist",
        "Git setup failed: Git executable was not found",
        "Worktree setup failed: creation failed",
    ],
)
def test_setup_failures_persist_every_result(tmp_path, message):
    """Persist workspace setup failures for every requested task"""
    store = Store(directory=tmp_path)
    orchestration = instance(
        tmp_path=tmp_path,
        store=store,
        provisioner=Provisioner(error=WorkspaceSetupError(message)),
        count=2,
        isolate=True,
    )
    tasks = [SubagentTask(prompt="a", role="scout"), SubagentTask(prompt="b", role="scout")]
    results = asyncio.run(orchestration.run(tasks=tasks))
    assert [result.error for result in results] == [message, message]
    assert store.results == results
    assert orchestration.run_dir == str(tmp_path)
    assert orchestration._event_sink.emit.call_count == 2


def test_finalized_worktree_metadata(monkeypatch, tmp_path):
    """Propagate finalized neutral workspace metadata"""

    async def response(runner):
        """Return scripted worktree output"""
        return "FINDINGS\nworktree response\nCODE\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", response)
    lease = WorkspaceLease(
        path=tmp_path / "worktree", branch="subagent/run-1", run_id="run", index=0, base_sha="base"
    )
    store = Store(directory=tmp_path)
    orchestration = instance(
        tmp_path=tmp_path, store=store, provisioner=Provisioner(leases=[lease]), isolate=True
    )
    results = asyncio.run(orchestration.run(tasks=[SubagentTask(prompt="t", role="scout")]))
    assert results[0].response == "FINDINGS\nworktree response\nCODE\nIMPORTS\nnone"
    assert results[0].branch == "subagent/run-1"
    assert results[0].commit_sha == "sha"
    assert results[0].has_changes is True


def test_public_orchestrator_persists_progress(monkeypatch, tmp_path):
    """Preserve result identity through public canonical store persistence"""

    async def response(runner):
        """Return scripted completion output"""
        return "FINDINGS\npersisted response\nCODE\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", response)
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner())
    results = asyncio.run(orchestration.run(tasks=[SubagentTask(prompt="t", role="scout")]))
    assert store.total == 1
    assert store.results[0] is results[0]
    assert results[0].response == "FINDINGS\npersisted response\nCODE\nIMPORTS\nnone"


def test_empty_run_does_not_construct_store(tmp_path):
    """Return no results without initializing scratch persistence"""
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner())
    assert asyncio.run(orchestration.run(tasks=[])) == []
    assert store.total is None


def test_cancel_pending_phase_only_skips_its_dependents(monkeypatch, tmp_path):
    """Cancelling a queued phase task must not stop unrelated completed work."""

    async def response(runner):
        if runner.index == 0:
            assert orchestration._controls[1].request_cancel()
            await asyncio.sleep(0)
        return f"FINDINGS\nfinished {runner.index}\nCODE\nIMPORTS\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", response)
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner(), count=3)
    tasks = [
        SubagentTask(prompt="first", role="scout"),
        SubagentTask(prompt="cancel me", role="scout", depends_on=[1]),
        SubagentTask(prompt="blocked", role="scout", depends_on=[2]),
    ]
    results = asyncio.run(orchestration.run(tasks=tasks))
    assert results[0].response == "FINDINGS\nfinished 0\nCODE\nIMPORTS\nnone" and results[0].error is None
    assert results[1].error == "interrupted"
    assert results[2].error == "dependency_failed:2"
    assert len(store.results) == 3


def test_cancel_before_worker_starts_emits_terminal_progress(monkeypatch, tmp_path):
    """A task cancelled at bind time must not remain 'queued' in the UI."""
    from necli.application.agent.subagents.control import SubagentControl

    class CancelOnBind(SubagentControl):
        def bind_task(self, *, task):
            super().bind_task(task=task)
            if task is not None:
                task.cancel()

    async def unexpected_response(runner):
        pytest.fail("worker body should never execute")

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", unexpected_response)
    store = Store(directory=tmp_path)
    orchestration = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner())
    orchestration._controls = [CancelOnBind(cancellation_factory=lambda: None)]
    result = asyncio.run(orchestration.run(tasks=[SubagentTask(prompt="task", role="scout")]))[0]
    assert result.error == "interrupted"
    kinds = [call.kwargs["event"].kind for call in orchestration._event_sink.emit.call_args_list]
    assert "error" in kinds, kinds


def test_phased_handoff_injects_criteria_and_persists_brief(monkeypatch, tmp_path):
    """Verify the real coordinator wires dependencies, goals and saved contracts."""
    seen = {}

    async def scripted(runner):
        seen[runner.index] = {
            "dependencies": runner.dep_context,
            "goals": runner.goal_items,
            "brief": runner.brief,
        }
        if runner.role == "scout":
            return "FINDINGS\napp.py - callsite\nCODE\nIMPORTS\napp.py - core", []
        if runner.role == "implement":
            return "IMPLEMENTATION\nPatched callsite\nCHANGED\napp.py - changed\nVERIFICATION\ncompile - passed", []
        return "CHECKED\ncompile - passed\nGOAL\n[2.1] Callsite works - ✅\nOUTSTANDING\nnone", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", scripted)
    store = Store(directory=tmp_path)
    orchestrator = instance(tmp_path=tmp_path, store=store, provisioner=Provisioner(), count=3)
    tasks = [
        SubagentTask(prompt="locate", label="scan", role="scout", phase_index=1),
        SubagentTask(prompt="fix", label="fix", role="implement", phase_index=2,
                     depends_on=[1], acceptance=["Callsite works"], brief="# Phase contract"),
        SubagentTask(prompt="verify", label="check", role="verify", phase_index=3,
                     depends_on=[2]),
    ]
    results = asyncio.run(orchestrator.run(tasks=tasks))
    assert [result.error for result in results] == [None, None, None]
    assert "app.py - callsite" in seen[1]["dependencies"]
    assert "app.py - changed" in seen[2]["dependencies"]
    assert seen[2]["goals"] == (("2.1", "Callsite works"),)
    assert seen[1]["brief"] == "# Phase contract"
    assert (tmp_path / "briefs" / "phase-2.md").read_text() == "# Phase contract"
