import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.agent.subagent_api import _TextToolCallError
from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.model_access import ApplicationModelAccess
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.provider_messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from necli.core.models.tools import ToolResult
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from tests.agent.subagents.test_injected_boundaries import worker


@pytest.mark.parametrize(argnames="envelope", argvalues=[
    '{"tool_uses"',
    '<tool_call>read<arg_key>path</arg_key><arg_value>',
    '<tool_call>read<tool_call>read<tool_call>read',
    '<tool_call>read limit=400 offset=1 path=',
    '<antml:function_calls><antml:invoke name="read">',
    '<invoke name="read"><parameter name="path">',
])
@pytest.mark.parametrize(argnames="prefix", argvalues=["", "```json\n"])
def test_text_tool_envelope_stops_stream_and_recovers_native_execution(tmp_path, prefix, envelope):
    """Reject a fake batch before runaway arguments and execute a corrected native call"""
    buffer = SubagentBuffer(index=0, prompt="Review")
    attempts = 0
    runaway_reached = False
    final = "IMPLEMENTATION\nCompleted\nCHANGED\nnone\nVERIFICATION\nChecked"

    def emit(*, event):
        """Project worker text into the actual task-menu read model"""
        if isinstance(event, SubagentProgressEvent) and event.kind == "chunk":
            buffer.on_chunk(text=event.text)

    async def request(**kwargs):
        """Stream a malformed batch followed by a corrected native tool request"""
        nonlocal attempts, runaway_reached
        attempts += 1

        if attempts == 1:
            kwargs["on_chunk"](f"{prefix}{envelope}")
            runaway_reached = True
            kwargs["on_chunk"]("}" * 100000)

        if attempts == 2:
            assert isinstance(kwargs["messages"][-1], HumanMessage)
            assert kwargs["messages"][-1].content == format_runtime_event("tool_call_format", "Your previous response printed tool-call markup or a JSON envelope as text instead of calling a tool. Call the available functions through the native tool-call channel. Do not print XML tags, tool JSON or invented batching wrappers. If the task is complete, return ordinary text with the required final-answer headings")
            return AIMessage(content="", tool_calls=[{"id": "native", "name": "shell", "args": {"command": "pwd"}}])

        return AIMessage(content=final)

    executor = Mock(execute=AsyncMock(return_value=ToolResult(name="shell", status="ok", output="/project")))
    runner = worker(tmp_path=tmp_path, model_access=Mock(request=request), executor=executor)
    runner.role = "implement"
    runner.event_sink = Mock(emit=emit)
    assert asyncio.run(main=runner.run()) == (final, 2, None)
    assert attempts == 3
    assert runaway_reached is False
    assert buffer.streaming_text == ""
    assert executor.execute.await_count == 1
    assert executor.execute.call_args.kwargs["call"].id == "native"
    assert [message.content for message in runner.messages if isinstance(message, ToolMessage)] == ["/project"]


@pytest.mark.parametrize(argnames="envelope", argvalues=[
    '{"tool_uses":[]}',
    '<tool_call>read<arg_key>path</arg_key><arg_value>/project/file',
    'FINDINGS\n<tool_call>read',
])
def test_repeated_text_tool_envelopes_fail_with_bounded_attempts(tmp_path, envelope):
    """Stop repeated protocol violations instead of streaming or retrying indefinitely"""
    model = Mock(request=AsyncMock(return_value=AIMessage(content=envelope + "}" * 100000)))
    runner = worker(tmp_path=tmp_path, model_access=model)

    with pytest.raises(expected_exception=_TextToolCallError):
        asyncio.run(main=runner._call_model_with_correction())

    assert model.request.await_count == 3
    runner.executor.execute.assert_not_awaited()
    assert not any(event.kwargs["event"].kind == "chunk" and event.kwargs["event"].text for event in runner.event_sink.emit.call_args_list)


@pytest.mark.parametrize(argnames="fragments", argvalues=[
    ['{', '"tool_', 'uses":['],
    ['<', 'tool_', 'call', '>read'],
    ['Inspecting sources\n<tool_', 'call>read'],
    ['```xml\n<tool_', 'call>read'],
    ['<tool_call', '>read'],
])
def test_gateway_closes_rejected_stream_without_consuming_runaway_tail(tmp_path, fragments):
    """Close the provider iterator when application text delivery rejects a fake batch"""
    class Provider(BaseProvider):
        """Stream malformed assistant output over the actual gateway path"""

        def __init__(self):
            """Track attempts and iterator cleanup"""
            super().__init__(streaming=True)
            self.attempts = 0
            self.closed = 0
            self.runaway_reached = False

        async def astream(self, *, messages, **options):
            """Yield a fake tool batch that must abort before its next chunk"""
            self.attempts += 1

            try:
                for fragment in fragments:
                    yield AIMessageChunk(content=fragment)

                self.runaway_reached = True
                yield AIMessageChunk(content="}" * 100000)
            finally:
                self.closed += 1

    provider = Provider()
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: default
    gateway = ProviderModelGateway(provider_factory=lambda **kwargs: provider, settings=settings)
    access = ApplicationModelAccess(schema_provider=lambda **kwargs: [], gateway=gateway)
    runner = worker(tmp_path=tmp_path, model_access=access)

    with pytest.raises(expected_exception=_TextToolCallError):
        asyncio.run(main=runner._call_model_with_correction())

    assert provider.attempts == 3
    assert provider.closed == 3
    assert provider.runaway_reached is False
    runner.executor.execute.assert_not_awaited()


@pytest.mark.parametrize(argnames="content", argvalues=[
    '{"result": "tool_uses is a field name"}',
    'FINDINGS\nThe model printed <tool_call>read instead of calling read',
    'FINDINGS\n```xml\n<document><path>source.py</path></document>\n```',
    'FINDINGS\n<tool_callback> is not a tool invocation',
])
def test_ordinary_prose_remains_visible(tmp_path, content):
    """Preserve ordinary JSON, XML and inline protocol explanations as prose"""

    async def request(**kwargs):
        """Publish an ordinary JSON document through the text channel"""
        kwargs["on_chunk"](content)
        return AIMessage(content=content)

    runner = worker(tmp_path=tmp_path, model_access=Mock(request=request))
    assert asyncio.run(main=runner._call_model_with_correction()) == (content, [])
    events = [call.kwargs["event"] for call in runner.event_sink.emit.call_args_list]
    assert [event.text for event in events if event.kind == "chunk"] == [content]
