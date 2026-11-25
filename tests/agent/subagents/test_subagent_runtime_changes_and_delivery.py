"""Regressions for task statuses, runtime diffs and verifier delivery."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.agent.subagents.changes import TaskChanges, changed_block
from necli.infrastructure.workspace.ranges import git_changed_ranges
from necli.application.agent.subagents.format import format_subagent_results
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall
from necli.core.models.workspace import WorkspaceLease
from necli.infrastructure.subagents.progress import ProgressRepository
from tests.agent.subagents.helpers import control, run_tasks


def test_shared_snapshots_report_replaced_created_deleted_and_unchanged(tmp_path):
    original = tmp_path / "a.py"
    original.write_text("one\nold\nkeep\n")
    removed = tmp_path / "gone.txt"
    removed.write_text("delete me\n")
    unchanged = tmp_path / "same.py"
    unchanged.write_text("same\n")
    tracker = TaskChanges(tmp_path)
    for relative in ("a.py", "new.txt", "gone.txt", "same.py"):
        tracker.before_tool(ToolCall(command="", tool_name="patch_file", args={"path": relative}))
    original.write_text("one\nnew\nkeep\n")
    (tmp_path / "new.txt").write_text("first\nsecond\n")
    removed.unlink()
    assert tracker.report() == {
        "a.py": ("2-2",), "gone.txt": ("deleted",), "new.txt": ("1-2",),
    }
    assert "gone.txt - deleted" in changed_block(tracker.report())
    assert "same.py" not in changed_block(tracker.report())


def test_shared_tracker_ignores_paths_outside_workspace(tmp_path):
    tracker = TaskChanges(tmp_path / "workspace")
    tracker.root.mkdir()
    tracker.before_tool(ToolCall(command="", tool_name="create_file", args={"path": "../secret"}))
    assert tracker.report() == {}


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_isolated_ranges_are_relative_to_lease_base(tmp_path):
    def git(*arguments):
        return subprocess.check_output(["git", *arguments], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Tester")
    (tmp_path / "a.py").write_text("alpha\nbeta\ngamma\n")
    git("add", "a.py")
    git("commit", "-qm", "initial")
    base = git("rev-parse", "HEAD")
    tracker = TaskChanges(tmp_path)
    tracker.before_tool(ToolCall(command="", tool_name="create_file", args={"path": "new.py"}))
    (tmp_path / "a.py").write_text("alpha\nfixed\ngamma\n")
    (tmp_path / "new.py").write_text("new\n")
    lease = WorkspaceLease(path=tmp_path, base_sha=base)
    assert {**tracker.report(), **git_changed_ranges(lease=lease)} == {"a.py": ("2-2",), "new.py": ("1-1",)}


def _run_scripted(tmp_path, monkeypatch, tasks, response):
    async def fake_call_model(self):
        return await response(self), []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", fake_call_model)
    return asyncio.run(run_tasks(
        tasks=tasks, proof="x", default_provider_id="main", default_model_id="m",
        event_sink=Mock(), run_id="run", controls=[control() for _ in tasks],
        max_concurrency=1, leases=[None] * len(tasks), project_root=str(tmp_path),
        provisioner=Mock(), preset_service=Mock(load=Mock(return_value=None)), run_dir="", scheduler=SubagentScheduler(),
        progress_repository=Mock(append=AsyncMock()),
    ))


def test_corrected_implement_report_reaches_verify_with_runtime_changes(tmp_path, monkeypatch):
    """Deliver only the corrected final report and preserve changes across reminders"""
    path = tmp_path / "module.py"
    path.write_text("old\n")
    seen = []
    final = "IMPLEMENTATION\nFixed module.py\nCHANGED\nmodule.py - fixed\nVERIFICATION\nSource inspected"

    async def model(worker):
        """Correct an unstructured implementation report before independent verification"""
        if worker.role == "implement":
            if worker.iterations == 1:
                worker.changes.before_tool(call=ToolCall(command="", tool_name="patch_file", args={"path": "module.py"}))
                path.write_text(data="fixed\n")
                return "Fixed module.py without report headings"

            return final

        seen.append(worker.dep_context)
        return "CHECKED\nmodule.py - fixed\nGOAL\n[1.1] Works - ✅\nOUTSTANDING\nnone"

    tasks = [
        SubagentTask(prompt="repair", role="implement", acceptance=["Works"], phase_index=1),
        SubagentTask(prompt="check", role="verify", depends_on=[1], phase_index=2),
    ]
    results = _run_scripted(tmp_path, monkeypatch, tasks, model)
    assert [result.status for result in results] == ["ok", "ok"]
    assert results[0].error is None
    assert results[0].iterations == 2
    assert results[0].changed_ranges == {"module.py": ("1-1",)}
    assert len(seen) == 1
    assert results[0].response == final
    assert final in seen[0]
    assert "Fixed module.py without report headings" not in seen[0]
    assert "CHANGED (runtime)\nmodule.py - 1-1" in seen[0]


def test_failed_scout_skips_all_dependent_tasks(tmp_path, monkeypatch):
    called = []

    async def model(worker):
        called.append(worker.index)
        worker._last_input_tokens = worker.max_context_tokens + 1
        return "invalid"

    tasks = [
        SubagentTask(prompt="search", role="scout", phase_index=1),
        SubagentTask(prompt="implement", role="implement", depends_on=[1], phase_index=2),
        SubagentTask(prompt="verify", role="verify", depends_on=[2], phase_index=3),
    ]
    results = _run_scripted(tmp_path, monkeypatch, tasks, model)
    assert [result.status for result in results] == ["error", "skipped", "skipped"]
    assert results[0].error == "budget:context"
    assert called == [0]
    assert results[1].error == "dependency_failed:1"
    assert results[2].error == "dependency_failed:2"


def test_ok_implement_passes_full_final_answer_and_changed(tmp_path):
    tasks = [SubagentTask(role="implement", prompt="fix"), SubagentTask(role="verify", prompt="check", depends_on=[1])]
    first = SubagentResult(task_index=0, response="IMPLEMENTATION\nDone\nCHANGED\na.py - updated\nVERIFICATION\ntests passed", changed_ranges={"a.py": ("5-7",)})
    context = SubagentScheduler().dependency_context(task=tasks[1], results={0: first}, tasks=tasks)
    assert "IMPLEMENTATION\nDone" in context
    assert "CHANGED (runtime)\na.py - 5-7" in context


def test_main_receives_only_terminal_details_and_status_table(tmp_path):
    tasks = [
        SubagentTask(role="implement", prompt="implement"),
        SubagentTask(role="verify", prompt="verify", depends_on=[1]),
    ]
    results = [
        SubagentResult(task_index=0, response="IMPLEMENTATION\nprivate work", model_label="main"),
        SubagentResult(task_index=1, response="CHECKED\nindependent verification", model_label="helper"),
    ]
    store = ProgressRepository(tmp_path / "subagents" / "run")
    store.initialize(total=2)
    asyncio.run(store.append(result=results[0], total=2))
    asyncio.run(store.append(result=results[1], total=2))
    output = format_subagent_results(results, run_dir=str(store.run_directory), tasks=tasks)
    assert "1: implement | main | ok" in output
    assert "2: verify | helper | ok" in output
    assert "independent verification" in output
    assert "private work" not in output
    assert "private work" in (store.run_directory / "results" / "1.md").read_text()
    assert "Progress log" in output


def test_write_tracking_is_wired_to_real_worker_tool_dispatch(tmp_path):
    from necli.core.models.mode import AgentMode
    from necli.core.models.tools import ToolDescriptor, ToolPolicy, ToolResult
    from tests.agent.subagents.helpers import runner as make_runner

    target = tmp_path / "file.py"
    target.write_text("before\n")

    async def write(*, call, working_directory):
        (working_directory / call.args["path"]).write_text(call.args["content"])
        return ToolResult(name="create_file", status="ok", output="saved")

    worker = make_runner(
        index=0, prompt="fix", provider_id="p", model_id="m", proof="test",
        event_sink=Mock(), run_id="run", control=control(), lease=None,
        role="implement", project_root=str(tmp_path),
    )
    worker.catalog.descriptors = lambda *, mode: [ToolDescriptor(
        name="create_file", description="write a file", category="files",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        policy=ToolPolicy(allowed_modes=frozenset({AgentMode.PLANNING}),
                          scheduling="serial", stream_phase="inline", streamed_write_capable=True),
    )]
    worker.executor = Mock(execute=AsyncMock(side_effect=write))
    results = asyncio.run(worker._execute_tool_calls(calls=[ToolCall(
        command="", tool_name="create_file", args={"path": "file.py", "content": "after\n"},
    )]))
    assert results[0].status == "ok"
    assert worker.changes.report() == {"file.py": ("1-1",)}
