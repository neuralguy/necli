import asyncio

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.lifecycle_operations import partition_background_results
from necli.application.agent.messages import _build_result_extras
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
from necli.core.models.agent_events import SubagentRunFinished, SubagentRunStarted
from necli.core.models.subagents import SubagentResult
from necli.core.models.tools import ToolCall
from tests.agent.subagent_execution import execute_subagent


class RecordingSink:
    """Collect emitted events in order"""

    def __init__(self):
        """Initialize the event list"""
        self.events = []

    def emit(self, event):
        """Record one emitted event"""
        self.events.append(event)


def _context(tmp_path):
    """Build a context with an isolated event sink and background task set"""
    context = AgentContext(working_dir=str(tmp_path))
    context.event_handler = RecordingSink()
    return context


def _call():
    """Build a valid subagent tool call"""
    return ToolCall(
        command="subagent", tool_name="subagent", args={"label": "delegate", "prompt": "delegate", "role": "scout"}
    )


def test_subagent_foreground_emits_start_and_finished(monkeypatch, tmp_path):
    """Check synchronous results and paired run lifecycle events"""

    class FakeOrchestrator:
        """Return a fixed result without invoking model services"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept the runtime orchestration dependencies"""

        async def run(self, tasks):
            """Return one successful task result"""
            return [SubagentResult(task_index=0, response="foreground result")]

    monkeypatch.setattr(
        "necli.infrastructure.tools.subagent.SubagentOrchestrator", FakeOrchestrator
    )
    monkeypatch.setattr(
        "necli.infrastructure.tools.subagent.format_subagent_results",
        lambda results, run_dir, tasks=None: results[0].response,
    )
    context = _context(tmp_path)

    result = asyncio.run(execute_subagent(call=_call(), context=context, background=False))

    assert result.status == "ok", result.output
    assert "foreground result" in result.output
    assert "wait_for_background" not in result.data
    started = next(
        event for event in context.event_handler.events if isinstance(event, SubagentRunStarted)
    )
    assert started.run_id
    finished = next(
        event for event in context.event_handler.events if isinstance(event, SubagentRunFinished)
    )
    assert started.run_id == finished.run_id


def test_subagent_background_publishes_result_and_emits_terminal(monkeypatch, tmp_path):
    """Check background completion publishes its result and terminal event"""

    class FakeOrchestrator:
        """Return a fixed result without invoking model services"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept the runtime orchestration dependencies"""

        async def run(self, tasks):
            """Return one successful task result"""
            return [SubagentResult(task_index=0, response="background result")]

    monkeypatch.setattr(
        "necli.infrastructure.tools.subagent.SubagentOrchestrator", FakeOrchestrator
    )
    monkeypatch.setattr(
        "necli.infrastructure.tools.subagent.format_subagent_results",
        lambda results, run_dir, tasks=None: results[0].response,
    )
    context = _context(tmp_path)

    async def scenario():
        """Run background orchestration and collect its published result"""
        scheduled = await execute_subagent(call=_call(), context=context)
        assert scheduled.data["wait_for_background"] is True
        assert scheduled.data["subagent_run_id"]

        if context.background_tasks:
            await asyncio.gather(*context.background_tasks)

        return context.background_manager.drain()

    delivered = asyncio.run(scenario())

    assert len(delivered) == 1
    assert "background result" in delivered[0].output
    assert any(isinstance(event, SubagentRunFinished) for event in context.event_handler.events)


def test_subagent_cancellation_emits_terminal_and_cancels_controls(monkeypatch, tmp_path):
    """Check cancellation emits a terminal event and requests control cancellation"""
    started = asyncio.Event()

    class FakeOrchestrator:
        """Wait until cancellation after confirming execution began"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept the runtime orchestration dependencies"""

        async def run(self, tasks):
            """Wait until the caller cancels the task"""
            started.set()
            await asyncio.Future()

    monkeypatch.setattr(
        "necli.infrastructure.tools.subagent.SubagentOrchestrator", FakeOrchestrator
    )
    context = _context(tmp_path)

    async def scenario():
        """Cancel the created background task"""
        await execute_subagent(call=_call(), context=context)
        task = next(iter(context.background_tasks))
        await started.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    terminal = context.event_handler.events[-1]
    assert isinstance(terminal, SubagentRunFinished)
    started_event = next(
        event for event in context.event_handler.events if isinstance(event, SubagentRunStarted)
    )
    assert started_event.controls[0].cancel_requested


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("isolated", [False, True])
def test_subagent_writes_are_not_external_changes(monkeypatch, tmp_path, background, isolated):
    """Exclude delegated writes without hiding unrelated edits or isolated worktrees"""
    delegated = tmp_path / "delegated.txt"
    external = tmp_path / "external.txt"
    delegated.write_text("before", encoding="utf-8")
    external.write_text("before", encoding="utf-8")
    context = _context(tmp_path=tmp_path)
    context.file_state = WorkspaceFileStateReader()
    context.step_tracker.files_used.update({"delegated.txt", "external.txt"})
    context.step_tracker.file_states.update(
        context.file_state.capture(working_dir=str(tmp_path), paths=context.step_tracker.files_used)
    )

    class FakeOrchestrator:
        """Write a workspace file and report its delegated ownership"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept orchestration dependencies"""

        async def run(self, tasks):
            """Return a delegated write alongside an unrelated external edit"""
            delegated.write_text("delegated change", encoding="utf-8")
            external.write_text("unrelated external change", encoding="utf-8")
            worktree_path = None

            if isolated:
                worktree_path = str(tmp_path / "worktree")

            return [SubagentResult(
                task_index=0, response="finished", files_changed=[str(delegated)],
                worktree_path=worktree_path,
            )]

    monkeypatch.setattr("necli.infrastructure.tools.subagent.SubagentOrchestrator", FakeOrchestrator)

    async def scenario():
        """Execute the actual adapter and consume background completion when scheduled"""
        result = await execute_subagent(call=_call(), context=context, background=background)

        if background:
            await asyncio.gather(*context.background_tasks)
            delivered = context.background_manager.drain()
            partition_background_results(results=delivered, context=context)
            result = delivered[0]

        return result

    result = asyncio.run(scenario())
    assert result.status == "ok", result.output
    context.step_tracker.reset()
    extras = _build_result_extras(working_dir=str(tmp_path), step_tracker=context.step_tracker, ctx=context)
    assert "external.txt" in extras

    if isolated:
        assert "delegated.txt" in extras
        assert result.effects == []
    else:
        assert "delegated.txt" not in extras
        assert {effect.resource for effect in result.effects} == {str(delegated)}
