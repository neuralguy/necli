import asyncio
import gc
import tracemalloc
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.application.agent.runner import AgentRun
from necli.application.agent.subagent_api import _ApiSubagentRunner
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.model_invocation import ApplicationModelConversation, ModelInvocationService
from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.core.models.provider_messages import HumanMessage, ToolMessage
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.headless.projection import HeadlessProjection
from necli.interfaces.headless.server import _StreamingProjection


def test_metrics_only_projection_releases_completed_outputs():
    """Retain counters rather than response and tool history without a full report"""
    projection = HeadlessProjection(collect_details=False)
    gc.collect()
    tracemalloc.start()

    try:
        for index in range(100):
            projection.emit(event=ModelResponseReceived(text=f"{index}" + "a" * 100000, usage={"input_tokens": 7, "output_tokens": 4}))
            projection.emit(event=ToolFinished(call=ToolCall(command="", tool_name="read", args={}), result=ToolResult(name="read", status="ok", output=f"{index}" + "b" * 100000)))

        retained, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert projection.model_calls == 100
    assert projection.tool_calls == 100
    assert projection.input_tokens == 700
    assert projection.responses == []
    assert projection.tools == []
    assert retained < 1000000


def test_streaming_projection_releases_reports_after_delivery():
    """Deliver complete SSE payloads without accumulating request history"""
    delivered = []
    projection = _StreamingProjection(send=lambda **payload: delivered.append(payload))
    projection.emit(event=ModelResponseReceived(text="answer", usage={"input_tokens": 7, "output_tokens": 4}))
    projection.emit(event=ToolFinished(call=ToolCall(command="", tool_name="read", args={}), result=ToolResult(name="read", status="ok", output="source")))
    assert delivered == [
        {"event": "response", "data": {"text": "answer", "input_tokens": 7, "cache_read_tokens": 0, "output_tokens": 4}},
        {"event": "tool", "data": {"name": "read", "args": {}, "status": "ok", "exit_code": 0, "output": "source", "command": ""}},
    ]
    assert projection.responses == []
    assert projection.tools == []


def test_subagent_replaces_original_history_after_compaction():
    """Release original tool messages after the actual pruning pipeline replaces them"""
    runner = object.__new__(_ApiSubagentRunner)
    record = ToolExecutionRecord(
        call=ToolCall(id="read", tool_name="read", command="read", args={}),
        result=ToolResult(name="read", status="ok", output="source " * 100000, model_output="source " * 100000),
        round_index=1,
    ).to_dict()
    original = ToolMessage(content=record["result"]["output"], tool_call_id="read", name="read", additional_kwargs={"execution_record": record})
    original_ref = weakref.ref(original)
    runner.messages = [HumanMessage(content="task"), original, *[HumanMessage(content=f"round {index}") for index in range(11)]]
    runner.diagnostics = NullDiagnosticSink()
    del original
    messages = runner._pruned_messages()
    gc.collect()
    assert messages is runner.messages
    assert original_ref() is None
    assert messages[1].tool_call_id == "read"
    assert len(messages[1].content) < 1000
    retained = messages[1].additional_kwargs["execution_record"]["result"]
    assert retained["output"] == messages[1].content
    assert retained["model_output"] == messages[1].content
    assert record["result"]["output"] == "source " * 100000
    assert record["result"]["model_output"] == "source " * 100000


@pytest.mark.parametrize(argnames="failure", argvalues=[None, RuntimeError("close failed"), asyncio.CancelledError()])
def test_run_releases_cache_even_when_conversation_close_fails(*, failure):
    """Close run storage on success, failure and cancellation without shared shutdown"""
    cache = ResultCache()
    result_id = cache.store(text="full output")
    path = cache._entries[result_id]
    run = object.__new__(AgentRun)
    run._closed = False
    run.context = SimpleNamespace(background_tasks=set(), result_cache=cache)
    run.conversation = SimpleNamespace(close=AsyncMock(side_effect=failure))

    async def close_run():
        """Check exception identity before task cancellation normalization"""
        if failure is None:
            await run.close()
        else:
            with pytest.raises(expected_exception=type(failure)) as caught:
                await run.close()

            assert caught.value is failure

        await run.close()

    asyncio.run(main=close_run())
    run.conversation.close.assert_awaited_once()
    assert not path.parent.exists()


def test_cache_close_removes_storage_idempotently():
    """Remove cache files at explicit owner shutdown"""
    cache = ResultCache()
    result_id = cache.store(text="full output")
    path = cache._entries[result_id]
    assert path.read_text(encoding="utf-8") == "full output"
    cache.close()
    cache.close()
    assert not path.parent.exists()
    assert cache.get(result_id=result_id) is None


def test_conversation_closes_owned_cache_but_not_borrowed_cache():
    """Keep a run cache alive across conversation switches while closing private storage"""
    for owns_cache in (False, True):
        cache = ResultCache()
        result_id = cache.store(text="full output")
        invoker = ModelInvocationService(
            session=SimpleNamespace(read_images=None), diagnostics=NullDiagnosticSink(), cache=cache,
            read_images=lambda **kwargs: [], sanitize=lambda **kwargs: "", prune_options=lambda **kwargs: {},
            owns_cache=owns_cache,
        )
        conversation = ApplicationModelConversation(session=SimpleNamespace(messages=[]), invoker=invoker, schema_provider=lambda **kwargs: [])
        asyncio.run(main=conversation.close())

        if owns_cache:
            assert cache.get(result_id=result_id) is None
        else:
            assert cache.get(result_id=result_id) == "full output"

        cache.close()
