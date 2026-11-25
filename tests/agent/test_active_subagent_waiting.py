import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import TurnState, UserRequest
from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.commands.turn_execution import _resume_agent_for_background
from tests.agent.explicit_services import make_run
from tests.agent.test_stream_request import ScriptedConversation


@pytest.mark.asyncio
async def test_shell_completion_cannot_resume_main_agent_with_active_subagent(tmp_path):
    """Keep unrelated notifications queued and block model and tool execution during delegation"""
    events = []
    context = AgentContext(working_dir=str(tmp_path), event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)))
    completion = Completed(message=ModelMessage(
        role="assistant", content="",
        tool_calls=(ToolCall(command="finish", tool_name="finish", args={"text": "resumed"}),),
    ))
    conversation = ScriptedConversation(scripts=[[completion], [completion]])
    conversation.record_tool_results = lambda *, results: None
    run = make_run(context=context, conversation=conversation, background=True)
    released = asyncio.Event()

    async def worker():
        """Remain active until the test completes the delegated run"""
        await released.wait()

    task = asyncio.create_task(coro=worker(), name="subagent-run-test")
    context.background_tasks.add(task)
    context.waiting_for_background = True
    shell_result = ToolResult(name="shell", status="ok", output="unrelated shell finished")
    run.runtime.background.publish_external_result(result=shell_result)
    state = SimpleNamespace(agent_run=run)

    try:
        assert not await _resume_agent_for_background(state=state)
        assert run.runtime.background.has_pending_finished()
        assert context.waiting_for_background
        assert conversation.requests == []
        calls = [ToolCall(command="read", tool_name="read", id="read")]
        results = await execute_and_show_async(calls=calls, event_handler=context.event_handler, context=context)
        assert results[0].status == "error"
        assert results[0].source_call_id == "read"

        result = await run.execute(request=AgentRunRequest(request=UserRequest(text="shell finished"), background_resume=True))
        assert result.state is TurnState.WAITING_BACKGROUND
        assert context.waiting_for_background
        assert conversation.requests == []

        result = await run.execute(request=AgentRunRequest(request=UserRequest(text="What is happening?")))
        assert result.state is TurnState.COMPLETED
        assert result.text == "resumed"
        assert not task.done()
        assert run.runtime.background.has_pending_finished()
        assert not await _resume_agent_for_background(state=state)
        assert len(conversation.requests) == 1
        messages = conversation.requests[0].messages
        assert messages[-1].content == "What is happening?"
        assert messages[-2].content.startswith("[NECLI EVENT: subagents_working]\n")
        assert "without duplicating their work" in messages[-2].content

        assert any(isinstance(event, RoundProgressEvent) and event.kind == "waiting" for event in events)
        released.set()
        await task
        context.background_tasks.discard(task)
        assert run.runtime.background.drain() == [shell_result]
        result = await run.execute(request=AgentRunRequest(request=UserRequest(text="subagent finished"), background_resume=True))
        assert result.state is TurnState.COMPLETED
        assert result.text == "resumed"
        assert not context.waiting_for_background
        assert len(conversation.requests) == 2
    finally:
        released.set()
        await task
        run.runtime.background.close()


@pytest.mark.asyncio
async def test_only_owned_subagent_runs_block_main_agent(tmp_path):
    """Do not mistake other background tasks or completed delegation for active workers"""
    context = AgentContext(working_dir=str(tmp_path))

    async def worker():
        """Complete without performing background work"""
        return None

    other = asyncio.create_task(coro=worker(), name="unrelated-task")
    context.background_tasks.add(other)
    assert not context.has_running_subagents()
    completed = asyncio.create_task(coro=worker(), name="subagent-run-completed")
    await completed
    context.background_tasks.add(completed)
    assert not context.has_running_subagents()
    await other
