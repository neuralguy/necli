import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.turn import current_agent_turn
from necli.core.models.agent import ModelSelection, TurnResult, TurnState, UserRequest
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall
from tests.agent.explicit_services import make_run


class Conversation:
    """Capture requests and close without owning shared resources"""

    def __init__(self, *, text="answer"):
        """Initialize isolated conversation state"""
        self.text = text
        self.selection = ModelSelection(provider_id="test", model_id="test", display_name="test")
        self.session = SimpleNamespace(provider_id="test", model_id="test")
        self.requests = []
        self.closed = 0

    def activate(self):
        """Open a conversation scope without ambient service binding"""
        return nullcontext()

    async def events(self, *, request):
        """Publish one canonical completion"""
        self.requests.append(request)
        call = ToolCall(command="finish", tool_name="finish", args={"text": self.text})
        yield Completed(message=ModelMessage(role="assistant", content="", tool_calls=(call,)))

    def record_tool_results(self, *, results):
        """Accept the final native tool batch"""

    async def close(self):
        """Record conversation cleanup"""
        self.closed += 1


def make_test_run(*, tmp_path, **kwargs):
    """Build a run with isolated canonical conversation state"""
    context = AgentContext(working_dir=str(tmp_path))
    return make_run(context=context, conversation=Conversation(), **kwargs)


@pytest.mark.parametrize("interrupted", [False, True])
def test_completed_and_interrupted_turns(tmp_path, interrupted):
    """Preserve completion and interruption outcomes"""
    run = make_test_run(tmp_path=tmp_path)

    async def execute(*, request):
        """Mark actual interruption state during an engine operation"""
        run.context.interrupted = interrupted
        return TurnResult(text=request.request.text, state=TurnState.COMPLETED)

    run.engine = SimpleNamespace(execute=execute)
    result = asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="partial"))))
    assert result.text == "partial"
    assert result.interrupted is interrupted

    if interrupted:
        assert result.state is TurnState.INTERRUPTED
    else:
        assert result.state is TurnState.COMPLETED


def test_factory_receives_current_state(tmp_path):
    """Check exact turn factory inputs after replacement"""
    calls = []
    run = make_test_run(tmp_path=tmp_path)

    def factory(*, context, model, interaction, background, file_delivery):
        """Capture exact current dependencies and return explicit tool services"""
        calls.append((context, model, interaction, background, file_delivery))
        return RunToolServices(catalog=context.tool_catalog, executor=context.tool_executor)

    run.run_tools = factory
    run.background = True
    interaction = object()
    run.interaction_port = interaction
    replacement = Conversation(text="replacement")
    run.replace_conversation(conversation=replacement)
    result = asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="hello"))))
    assert result.text == "replacement"
    assert calls == [(run.context, replacement.selection, interaction, True, None)]
    assert run.context.api_session is replacement.session
    assert len(replacement.requests) == 1
    assert replacement.requests[0].system_prompt


def test_serialization_and_sink_override(tmp_path):
    """Serialize requests and preserve sink ownership"""
    run = make_test_run(tmp_path=tmp_path)
    order = []
    sinks = [
        SimpleNamespace(emit=lambda *, event: None),
        SimpleNamespace(emit=lambda *, event: None),
    ]

    async def execute(*, request):
        """Yield while checking that another turn cannot replace the active sink"""
        order.append(f"start:{request.request.text}")
        assert run.context.event_handler is request.event_sink
        await asyncio.sleep(delay=0)
        assert run.context.event_handler is request.event_sink
        assert run.runtime.background._event_sink is request.event_sink
        order.append(f"end:{request.request.text}")
        return TurnResult(text=request.request.text, state=TurnState.COMPLETED)

    run.engine = SimpleNamespace(execute=execute)

    async def scenario():
        """Run both requests concurrently through the run lock"""
        return await asyncio.gather(
            *(
                run.execute(
                    request=AgentRunRequest(request=UserRequest(text=str(index)), event_sink=sink)
                )
                for index, sink in enumerate(sinks)
            )
        )

    results = asyncio.run(scenario())
    assert [result.text for result in results] == ["0", "1"]
    assert order == ["start:0", "end:0", "start:1", "end:1"]


def test_close_separates_run_and_runtime(tmp_path):
    """Close owned tasks once without closing shared services"""
    closed = []

    async def close_gateway():
        """Record shared gateway cleanup"""
        closed.append("gateway")

    run = make_test_run(tmp_path=tmp_path, model_gateway=SimpleNamespace(close=close_gateway))
    background = run.runtime.background
    cancelled = []

    async def owner():
        """Wait until run cleanup cancels the owned task"""
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def scenario():
        """Close the run before explicitly closing its shared runtime"""
        task = asyncio.create_task(coro=owner())
        run.context.background_tasks.add(task)
        await asyncio.sleep(delay=0)
        await run.close()
        await run.close()
        assert cancelled == [True]
        assert not run.context.background_tasks
        assert run.conversation.closed == 1
        assert closed == []
        background.publish_external_result(result=SimpleNamespace(output="still shared"))
        assert background.running()

        with pytest.raises(RuntimeError, match="agent run is closed"):
            await run.execute(request=AgentRunRequest(request=UserRequest(text="again")))

        await run.runtime.close()
        await run.runtime.close()

    asyncio.run(scenario())
    assert closed == ["gateway"]


def test_concurrent_real_loops_keep_independent_skills(tmp_path):
    """Run independent conversations through the actual kernel"""
    runs = [make_test_run(tmp_path=tmp_path), make_test_run(tmp_path=tmp_path)]
    barrier = asyncio.Event()
    entered = []

    async def scenario():
        """Overlap real model requests and mutate only each run's skill state"""
        for index, run in enumerate(runs):
            run.context.skills = SimpleNamespace(
                active={f"skill-{index}"}, consume_messages=lambda: []
            )

            async def events(*, request, index=index, run=run):
                """Wait for both model requests before publishing their separate results"""
                entered.append(index)

                if len(entered) == 2:
                    barrier.set()

                await barrier.wait()
                assert run.context.skills.active == {f"skill-{index}"}
                yield Completed(
                    message=ModelMessage(
                        role="assistant",
                        content="",
                        tool_calls=(ToolCall(command="finish", tool_name="finish", args={"text": f"answer-{index}"}),),
                    )
                )

            run.conversation.events = events

        return await asyncio.gather(
            *(
                run.execute(request=AgentRunRequest(request=UserRequest(text="hello")))
                for run in runs
            )
        )

    results = asyncio.run(scenario())
    assert [result.text for result in results] == ["answer-0", "answer-1"]


@pytest.mark.parametrize("failed", [False, True])
def test_routing_state_lasts_until_next_user_message(tmp_path, failed):
    """Keep selection across failed and service turns but reset on real user input"""
    run = make_test_run(tmp_path=tmp_path)
    states = []
    route = [{"provider_id": "p", "model_id": "selected"}]

    async def execute(*, request):
        """Observe the actual turn context and simulate a routed request"""
        turn = current_agent_turn()
        assert turn.routing_state is run.context.routing_state
        states.append(turn.routing_state)

        if len(states) in (1, 4):
            assert turn.routing_state == {}
        else:
            assert turn.routing_state == {"r": route}

        turn.routing_state["r"] = route

        if failed and len(states) == 1:
            raise RuntimeError("request failed")

        return TurnResult(text=request.request.text, state=TurnState.COMPLETED)

    run.engine = SimpleNamespace(execute=execute)

    async def scenario():
        """Run background and mentor continuations between two real user messages"""
        initial = AgentRunRequest(request=UserRequest(text="first"))

        if failed:
            with pytest.raises(RuntimeError, match="request failed"):
                await run.execute(request=initial)
        else:
            await run.execute(request=initial)

        await run.execute(request=AgentRunRequest(request=UserRequest(text="background"), background_resume=True))
        await run.execute(request=AgentRunRequest(request=UserRequest(text="mentor"), is_continuation=True, user_initiated=False))
        await run.execute(request=AgentRunRequest(request=UserRequest(text="next user message"), is_continuation=True))

    asyncio.run(scenario())
    assert states[0] is states[1] is states[2]
    assert states[3] is not states[0]


def test_canonical_request_uses_run_routing_state(tmp_path):
    """Pass one shared routing state through the real headless request lifecycle"""
    run = make_test_run(tmp_path=tmp_path)
    asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="hello"))))
    assert run.conversation.requests[0].routing_state is run.context.routing_state

    asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="background"), background_resume=True)))
    assert run.conversation.requests[1].routing_state is run.conversation.requests[0].routing_state

    asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="next"), is_continuation=True)))
    assert run.conversation.requests[2].routing_state is not run.conversation.requests[0].routing_state

