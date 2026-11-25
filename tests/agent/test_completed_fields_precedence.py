import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.agent import TokenUsage
from necli.core.models.agent_events import ModelResponseReceived
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, UsageUpdate


class ScriptedConversation:
    """Replay scripted canonical events for one delivery adapter"""

    def __init__(self, *, completed, update):
        """Store the completion and optional interim usage update"""
        self.completed = completed
        self.update = update

    async def events(self, *, request):
        """Verify the delivered request and replay its scripted events"""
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
def test_completed_fields_override_stale_metadata_and_interim_usage(
    streaming, update, raw_metadata, tmp_path
):
    """Check Completed fields override stale metadata and interim usage in both adapters"""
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
        event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)),
    )
    context.diagnostics = NullDiagnosticSink()
    context.tool_catalog = SimpleNamespace(descriptors=lambda *, mode: ())
    request = ModelRequest(messages=(ModelMessage(role="user", content="hello"),), system_prompt="")

    async def scenario():
        """Exercise the delivery adapter selected for this case"""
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

    responses = [event for event in events if isinstance(event, ModelResponseReceived)]
    assert len(responses) == 1
    assert responses[0].usage == expected_usage
