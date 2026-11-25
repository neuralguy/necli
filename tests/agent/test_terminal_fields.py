import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.core.models.agent import TokenUsage
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, UsageUpdate
from tests.agent.explicit_services import make_run


class ScriptedConversation:
    """Supply canonical events without legacy metadata dependencies"""

    def __init__(self, *, completed, update):
        """Store the completion and optional usage update"""
        self.completed = completed
        self.update = update

    async def events(self, *, request):
        """Yield interim usage followed by the canonical completion"""
        assert request.messages[0].content == "hello"
        assert request.tools == ()

        if self.update:
            yield UsageUpdate(
                usage=TokenUsage(input_tokens=19, output_tokens=11, cache_read_tokens=5)
            )

        yield self.completed


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize("raw_metadata", [False, True])
def test_terminal_fields_are_canonical(streaming, update, raw_metadata, tmp_path):
    """Check canonical fields override stale metadata and interim usage"""
    metadata = {}

    if raw_metadata:
        metadata = {
            "text": "obsolete",
            "finish_reason": "stop",
            "usage": {
                "input_tokens": 90,
                "output_tokens": 80,
                "cache_read_tokens": 70,
                "cache_read_factor": 0.1,
            },
            "stream_incomplete": True,
            "reasoning_content": "reason",
        }

    completed = Completed(
        message=ModelMessage(role="assistant", content="cut off"),
        stop_reason="length",
        usage=TokenUsage(input_tokens=7, output_tokens=3, cache_read_tokens=2),
        metadata=metadata,
    )
    conversation = ScriptedConversation(completed=completed, update=update)
    events = []
    context = AgentContext(
        working_dir=str(tmp_path),
        mode="agent",
        silent_console=True,
        event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)),
    )
    context.conversation = conversation
    make_run(context=context, conversation=conversation)
    context.tool_catalog = SimpleNamespace(descriptors=lambda *, mode: ())
    request = ModelRequest(messages=(ModelMessage(role="user", content="hello"),), system_prompt="")

    async def scenario():
        """Exercise the actual delivery adapter under the bound context"""
        if streaming:
            return await StreamRequestAdapter(
                canonical_request=request, conversation=conversation, model="sample", ctx=context
            ).send()

        return await CanonicalModelRequestAdapter(
            canonical_request=request,
            conversation=conversation,
            on_event=context.event_handler.emit,
        ).request(schemas=[], iteration=1)

    result = asyncio.run(scenario())
    expected_usage = {"input_tokens": 7, "output_tokens": 3, "cache_read_tokens": 2}

    if streaming:
        if raw_metadata:
            expected_usage["cache_read_factor"] = 0.1

        assert result[0] == "cut off"
        assert result[3] == expected_usage
        assert result[6] == "length"
        assert result[7] is raw_metadata
    else:
        assert result.content == "cut off"
        assert result.response_metadata["finish_reason"] == "length"
        assert result.response_metadata["usage"]["input_tokens"] == 7

    responses = [event for event in events if type(event).__name__ == "ModelResponseReceived"]
    assert len(responses) == 1
    assert responses[0].usage == expected_usage
