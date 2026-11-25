import asyncio

import pytest

from necli.core.models.provider_messages import AIMessageChunk
from necli.infrastructure.providers._retry import stream_with_throttle_retry
from necli.infrastructure.providers.chatgpt.transport import ChatGPTProvider


@pytest.mark.parametrize(argnames="retry_on_error", argvalues=[False, True])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("failure", ["exception", "eof", "idle"])
def test_confirmed_call_survives_interruption_without_replay(explicit, failure, retry_on_error):
    """Retain only released calls and never retry an interrupted committed attempt"""
    published = []
    attempts = []

    def factory():
        """Produce one completed call followed by an interrupted next call"""
        attempts.append(1)

        async def chunks():
            """Check callbacks before the provider finishes its response"""
            yield AIMessageChunk(tool_call_chunks=[{"index": 0, "id": "first", "name": "shell", "args": '{"command":"true"}'}])
            assert published[0][0]["reset"]
            assert not published[0][0]["confirmed"]

            if explicit:
                yield AIMessageChunk(tool_call_chunks=[{"index": 0, "confirmed": True}])

            yield AIMessageChunk(tool_call_chunks=[{"index": 1, "id": "second", "name": "shell", "args": '{"command":'}])
            assert [tool["id"] for batch in published for tool in batch if tool.get("confirmed")] == ["first"]

            if failure == "exception":
                raise ConnectionError("connection lost")

            if failure == "idle":
                await asyncio.sleep(delay=1)

            yield AIMessageChunk(response_metadata={"stream_incomplete": True})

        return chunks()

    result = asyncio.run(stream_with_throttle_retry(
        astream_factory=factory, on_chunk=lambda text: None,
        on_tool_chunk=published.append, idle_timeout=0.01, retry_on_error=retry_on_error,
    ))
    assert len(attempts) == 1
    assert [call["id"] for call in result.tool_calls] == ["first"]
    assert result.response_metadata["stream_incomplete"]
    assert result.response_metadata["stream_error"]


def test_chatgpt_done_event_confirms_call_without_replaying_streamed_arguments():
    """Confirm a streamed call once instead of duplicating its arguments"""
    async def events():
        """Deliver a function item and its argument and completion events"""
        yield {"type": "response.output_item.added", "output_index": 3, "item": {"type": "function_call", "id": "item", "call_id": "call", "name": "shell"}}
        yield {"type": "response.function_call_arguments.delta", "output_index": 3, "item_id": "item", "delta": '{"command":"true"}'}
        yield {"type": "response.output_item.done", "output_index": 3, "item": {"type": "function_call", "id": "item", "call_id": "call", "name": "shell", "arguments": '{"command":"true"}'}}

    async def scenario():
        """Collect the transport output without opening a remote connection"""
        provider = object.__new__(ChatGPTProvider)
        return [chunk async for chunk in provider._stream_response_events(events=events())]

    chunks = asyncio.run(scenario())
    tool_chunks = [tool for chunk in chunks for tool in chunk.tool_call_chunks]
    assert tool_chunks[-1] == {"index": 3, "id": "call", "name": "shell", "args": "", "confirmed": True}
    assert "".join(tool["args"] for tool in tool_chunks) == '{"command":"true"}'
