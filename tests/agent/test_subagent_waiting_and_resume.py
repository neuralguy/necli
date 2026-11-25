from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import TurnState, UserRequest
from necli.core.models.agent_events import RoundProgressEvent
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall, ToolResult
from tests.agent.explicit_services import make_run
from tests.agent.test_interactive_iteration import run_turn
from tests.agent.test_stream_request import ScriptedConversation


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ok", "error"], ids=["scheduled", "failed"])
async def test_headless_delegation_suspends_turn_and_failed_launch_continues(tmp_path, status):
    """Exercise exclusive waiting and failed-launch continuation through the real engine"""
    events = []
    recorded = []
    executed = []
    args = {"label": "worker", "prompt": "work"}
    delegate = ToolCall(command="subagent", tool_name="subagent", args=args, id="delegate")
    later = ToolCall(command="read", tool_name="read", args={"path": "unused"}, id="later")
    conversation = ScriptedConversation(
        scripts=[
            [
                Completed(
                    message=ModelMessage(
                        role="assistant", content="delegating", tool_calls=(delegate, later)
                    )
                )
            ],
            [Completed(message=ModelMessage(role="assistant", content="resumed"))],
        ]
    )
    conversation.record_tool_results = lambda *, results: recorded.append(results)
    context = AgentContext(
        working_dir=str(tmp_path),
        event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)),
    )
    run = make_run(context=context, conversation=conversation, background=True)
    delivered = ToolResult(
        name="subagent",
        status="ok",
        output="completed",
        result_kind="subagent",
        source_call_id="delegate",
    )

    class Executor:
        """Publish an immediate completion to expose notification-draining races"""

        async def execute(self, *, call, working_directory):
            """Schedule delegation and record actual executed call identities"""
            executed.append(call.id)

            if call.tool_name == "subagent":
                if status == "ok":
                    run.runtime.background.publish_external_result(result=delivered)

                return ToolResult(
                    name="subagent",
                    status=status,
                    output="scheduled",
                    data={"wait_for_background": status == "ok"},
                )

            if call.tool_name == "finish":
                return ToolResult(name="finish", status="ok", output="recovered")

            return ToolResult(name=call.tool_name, status="ok", output="read")

    context.tool_executor = Executor()

    if status == "error":
        conversation.scripts[1] = [
            Completed(
                message=ModelMessage(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(command="finish", tool_name="finish", id="finish"),),
                )
            )
        ]

    try:
        result = await run.execute(request=AgentRunRequest(request=UserRequest(text="delegate")))

        if status == "error":
            assert result.state is TurnState.COMPLETED
            assert result.text == "recovered"
            assert executed == ["delegate", "finish"]
            assert not context.waiting_for_background
            return

        assert result.state is TurnState.WAITING_BACKGROUND
        assert result.text == ""
        assert context.waiting_for_background
        assert executed == ["delegate"]
        assert len(conversation.requests) == 1
        assert result.tool_results[1].status == "error"
        assert result.tool_results[1].source_call_id == "later"
        assert len(recorded[0]) == 2
        assert any(
            isinstance(event, RoundProgressEvent) and event.kind == "waiting" for event in events
        )
        assert run.runtime.background.drain() == [delivered]
        resumed = await run.execute(
            request=AgentRunRequest(request=UserRequest(text="results"), background_resume=True)
        )
        assert resumed.state is TurnState.COMPLETED
        assert resumed.text == "resumed"
        assert not context.waiting_for_background
    finally:
        run.runtime.background.close()


def test_interactive_delegation_stops_in_waiting_state_and_resumes(tmp_path, monkeypatch):
    """Exercise recorded waiting, persistence and resumption through the interactive engine"""
    recorded = []
    conversation_setattr = ScriptedConversation.__setattr__

    def capture_recording_assignment(conversation, name, value):
        """Observe the helper's instance-level recorder without replacing its setup"""
        if name == "record_tool_results":
            original = value

            def record_tool_results(*, results):
                recorded.append(results)
                return original(results=results)

            value = record_tool_results

        conversation_setattr(conversation, name, value)

    monkeypatch.setattr(ScriptedConversation, "__setattr__", capture_recording_assignment)
    args = {"label": "worker", "prompt": "work"}
    call = ToolCall(command="subagent", tool_name="subagent", args=args, id="delegate")

    async def execute(*, calls, event_handler, context):
        """Return the scheduling signal without waiting for a model completion call"""
        return [
            ToolResult(
                name="subagent",
                status="ok",
                output="scheduled",
                data={"wait_for_background": True},
                source_call_id=calls[0].id,
            )
        ]

    def before_turn(*, run, index, results):
        """Inspect the suspended public turn before delivering a resumed request"""
        if index == 1:
            assert results[0].state is TurnState.WAITING_BACKGROUND
            assert run.context.waiting_for_background

    text, conversation, recorder, outcomes, events = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        execute=execute,
        before_turn=before_turn,
        scripts=[
            [
                Completed(
                    message=ModelMessage(role="assistant", content="delegating", tool_calls=(call,))
                )
            ],
            [Completed(message=ModelMessage(role="assistant", content="resumed"))],
        ],
        requests=[
            AgentRunRequest(request=UserRequest(text="delegate")),
            AgentRunRequest(request=UserRequest(text="results"), background_resume=True),
        ],
    )
    assert text == "resumed"
    assert len(conversation.requests) == 2
    assert outcomes[0].stop_reason == "waiting_background"
    assert len(recorded) == 1
    assert [record[0] for record in recorder.records] == [
        "assistant",
        "calls",
        "results",
        "assistant",
    ]
    assert any(
        isinstance(event, RoundProgressEvent) and event.kind == "waiting" for event in events
    )
