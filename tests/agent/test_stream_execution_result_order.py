import asyncio

import pytest

from necli.application.agent.stream_execution import StreamAwareExecutor, StreamExecutionState
from necli.application.tools.tool_calls import tool_call_identity
from necli.core.models.tools import ToolCall, ToolResult


def _call(name: str, value: str, call_id: str) -> ToolCall:
    return ToolCall(command=value, tool_name=name, args={"command": value}, id=call_id)


def _result(call: ToolCall) -> ToolResult:
    return ToolResult(name=call.tool_name, status="ok", output=call.command, source_call_id=call.id)


def test_interleaved_inline_and_deferred_results_follow_native_call_order():
    """Provider receives a result for each matching call ID in the original order."""
    calls = [
        _call("shell", "one", "one"),
        _call("shell", "two", "two"),
        _call("shell", "three", "three"),
    ]
    state = StreamExecutionState(
        inline_results=[_result(calls[2]), _result(calls[0])],
        inline_call_keys=[tool_call_identity(call=calls[2]), tool_call_identity(call=calls[0])],
    )
    dispatched = []

    async def dispatch(*, calls):
        dispatched.extend(calls)
        return [_result(call) for call in calls]

    actual = asyncio.run(
        StreamAwareExecutor(current_state=lambda: state, execute_batch=dispatch).execute(
            calls=calls
        )
    )
    assert dispatched == [calls[1]]
    assert [result.source_call_id for result in actual] == ["one", "two", "three"]


def test_duplicate_identity_calls_consume_single_inline_result_once():
    calls = [_call("shell", "same", "first"), _call("shell", "same", "second")]
    state = StreamExecutionState(
        inline_results=[_result(calls[0])],
        inline_call_keys=[tool_call_identity(call=calls[0])],
    )
    dispatched = []

    async def dispatch(*, calls):
        dispatched.extend(calls)
        return [_result(call) for call in calls]

    actual = asyncio.run(
        StreamAwareExecutor(current_state=lambda: state, execute_batch=dispatch).execute(
            calls=calls
        )
    )
    assert dispatched == [calls[1]]
    assert [result.source_call_id for result in actual] == ["first", "second"]


def test_unmatched_speculative_result_does_not_leak_into_other_calls():
    inline_call = _call("shell", "different", "stale")
    actual_call = _call("shell", "actual", "actual")
    state = StreamExecutionState(
        inline_results=[_result(inline_call)],
        inline_call_keys=[tool_call_identity(call=inline_call)],
    )

    async def dispatch(*, calls):
        return [_result(call) for call in calls]

    actual = asyncio.run(
        StreamAwareExecutor(current_state=lambda: state, execute_batch=dispatch).execute(
            calls=[actual_call]
        )
    )
    assert [result.source_call_id for result in actual] == ["actual"]


def test_mismatched_inline_result_counts_raise_before_dispatch():
    call = _call("shell", "once", "once")
    state = StreamExecutionState(inline_results=[_result(call)], inline_call_keys=[])
    called = []

    async def dispatch(*, calls):
        called.extend(calls)
        return [_result(item) for item in calls]

    with pytest.raises(ValueError, match="speculative"):
        asyncio.run(
            StreamAwareExecutor(current_state=lambda: state, execute_batch=dispatch).execute(
                calls=[call]
            )
        )
    assert called == []
