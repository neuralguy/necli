from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.tools import ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.interfaces.cli.commands.slash_handler import _detach_previous_session_background
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell


def test_detached_background_shell_keeps_running_without_auto_resuming_new_chat(tmp_path):
    owner = BackgroundSupervisor(event_sink=NullEventSink())
    try:
        owner.publish_external_result(
            result=ToolResult(name="subagent", status="ok", output="OLD_DELEGATED_RESULT")
        )
        job = owner.start_background(
            command="sleep 0.3; echo OLD_SHELL_RESULT",
            cwd=str(tmp_path),
            env=dict(os.environ),
            source_tool_call_id="old-tool-call",
        )
        assert owner.has_pending_finished()
        assert owner.running()
        owner.discard_delivery()
        assert not owner.has_pending_finished()
        assert not owner.running(), "old shell must not keep the new chat waiting"
        assert owner.drain() == []
        # The process remains managed and its output is accessible explicitly.
        result = owner.wait_background_result(job_id=job)
        assert "OLD_SHELL_RESULT" in result.output
        assert owner.drain() == []
        owner.publish_external_result(
            result=ToolResult(name="subagent", status="ok", output="NEW_RESULT")
        )
        assert [item.output for item in owner.drain()] == ["NEW_RESULT"]
    finally:
        owner.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("bound_ui_settings")
async def test_session_boundary_cancels_old_subagents_before_discarding_results():
    """Finalize the waiting panel after cancelling workers at a session boundary"""
    owner = BackgroundSupervisor(event_sink=NullEventSink())
    projection = CliAgentProjection()
    context = SimpleNamespace(
        background_tasks=set(), waiting_for_background=True, event_handler=projection,
    )
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key),
        invalidate=lambda: None,
        ensure_static_blank=lambda: None,
        print_static=lambda *, renderable: None,
    )
    token = bind_shell(shell=shell)
    projection.emit(event=RoundProgressEvent(kind="start", model="mock", index=1))
    projection.emit(event=RoundProgressEvent(kind="waiting"))
    assert projection.working.active
    assert projection.working.waiting
    assert "working" in dynamic
    was_cancelled = asyncio.Event()

    async def old_worker():
        try:
            await asyncio.Event().wait()
        finally:
            owner.publish_external_result(
                result=ToolResult(name="subagent", status="error", output="OLD_CANCELLED")
            )
            was_cancelled.set()

    worker = asyncio.create_task(old_worker())
    context.background_tasks.add(worker)
    await asyncio.sleep(0)  # Ensure the cancellation handler is installed.
    state = SimpleNamespace(
        agent_run=SimpleNamespace(context=context, runtime=SimpleNamespace(background=owner)),
        background_resume_blocked=False,
    )
    try:
        await _detach_previous_session_background(state=state)
        assert not projection.working.active
        assert not projection.working.waiting
        assert projection.working.outcome == "stopped"
        assert "working" not in dynamic
        assert was_cancelled.is_set()
        assert worker.done()
        assert not context.background_tasks
        assert not context.waiting_for_background
        assert state.background_resume_blocked
        assert owner.drain() == []
        assert not owner.has_pending_finished()
        assert not owner.running()
    finally:
        reset_shell(token=token)
        owner.close()


def test_undeliverable_shell_job_never_raises_background_wait(tmp_path):
    owner = BackgroundSupervisor(event_sink=NullEventSink())
    try:
        job = owner.start_background(
            command="sleep 0.2; echo hidden",
            cwd=str(tmp_path),
            env=dict(os.environ),
            deliver_result=False,
        )
        assert not owner.running(), "hidden polling-only jobs have no automatic delivery"
        assert "hidden" in owner.wait_background_result(job_id=job).output
    finally:
        owner.close()
