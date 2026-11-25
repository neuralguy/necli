import asyncio

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import TurnState, UserRequest
from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall, ToolResult
from tests.agent.explicit_services import make_run
from tests.agent.test_interactive_iteration import run_turn
from tests.agent.test_stream_request import ScriptedConversation


def test_user_answer_during_delegation_preserves_subagent_and_queued_result(tmp_path, monkeypatch):
    """Answer once during delegation and resume automatically after workers finish"""
    workers = []
    shell_result = ToolResult(name="shell", status="ok", output="unrelated shell finished")

    def before_turn(*, run, index, results):
        """Keep a real delegated task alive across the user response"""
        if index == 0:
            workers.append(asyncio.create_task(coro=asyncio.Event().wait(), name="subagent-run-test"))
            run.context.background_tasks.add(workers[0])
            run.context.waiting_for_background = True
            run.runtime.background.publish_external_result(result=shell_result)
        else:
            assert results[0].state is TurnState.COMPLETED
            assert results[0].text == "Still working"
            assert run.context.waiting_for_background
            assert not workers[0].done()
            assert run.runtime.background.drain() == [shell_result]
            workers[0].cancel()
            run.context.background_tasks.discard(workers[0])

    text, conversation, recorder, outcomes, events = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=[
            [Completed(message=ModelMessage(role="assistant", content="Still working"))],
            [Completed(message=ModelMessage(role="assistant", content="All done"))],
        ],
        requests=[
            AgentRunRequest(request=UserRequest(text="Status?"), is_continuation=True),
            AgentRunRequest(request=UserRequest(text="Worker finished"), background_resume=True),
        ],
        before_turn=before_turn,
    )
    assert text == "All done"
    assert len(outcomes) == 2
    assert len(conversation.requests) == 2
    assert "Status?" in conversation.requests[0].messages[-1].content
    assert [record[1] for record in recorder.records if record[0] == "assistant"] == ["Still working", "All done"]
    assert any(isinstance(event, RoundProgressEvent) and event.kind == "waiting" for event in events)


@pytest.mark.asyncio
async def test_finish_call_executes_while_delegated_subagent_runs(tmp_path):
    """Allow explicit completion while keeping delegated tasks alive"""
    context = AgentContext(working_dir=str(tmp_path))
    run = make_run(context=context, conversation=ScriptedConversation(scripts=[]), background=True)
    task = asyncio.create_task(coro=asyncio.Event().wait(), name="subagent-run-test")
    context.background_tasks.add(task)

    class Executor:
        """Capture completion without external tools"""

        async def execute(self, *, call, working_directory):
            """Return successful completion for the selected call"""
            assert call.tool_name == "finish"
            assert working_directory == tmp_path
            return ToolResult(name="finish", status="ok", output="Still working")

    context.tool_executor = Executor()

    try:
        results = await execute_and_show_async(
            calls=[ToolCall(command="finish", tool_name="finish", id="answer")],
            event_handler=context.event_handler,
            context=context,
        )
        assert results[0].status == "ok"
        assert not task.done()
    finally:
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        run.runtime.background.close()
