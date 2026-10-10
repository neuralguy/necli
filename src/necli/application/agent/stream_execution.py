from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from necli.application.tools.tool_calls import tool_call_identity
from necli.core.models.tools import ToolCall, ToolResult


@dataclass
class StreamExecutionState:
    """Expose speculative results and identities produced by one streamed round"""

    inline_results: list[ToolResult] = field(default_factory=list)
    inline_call_keys: list[tuple[str, str]] = field(default_factory=list)
    inline_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class StreamAwareExecutor:
    """Reuse speculative results while preserving the order of model tool calls."""

    current_state: Callable[[], StreamExecutionState]
    execute_batch: Callable[..., Awaitable[list[ToolResult]]]

    async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
        """Match by call identity and ID, then fill unexecuted positions in order.

        Native responses identify tool results by call ID. Returning speculative
        results first can misattribute them when the model interleaves inline and
        deferred calls, or when speculative tasks complete out of order.
        """
        state = self.current_state()
        if len(state.inline_results) != len(state.inline_call_keys):
            raise ValueError("Mismatched speculative tool results and identities")

        # Multiple calls may share a name and arguments but have distinct IDs.
        available: dict[tuple[str, str], list[ToolResult]] = defaultdict(list)
        for identity, result in zip(state.inline_call_keys, state.inline_results, strict=True):
            available[identity].append(result)

        ordered: list[ToolResult | None] = [None] * len(calls)
        deferred: list[ToolCall] = []
        deferred_positions: list[int] = []

        for position, call in enumerate(calls):
            bucket = available.get(tool_call_identity(call=call), [])
            match = None
            if call.id:
                match = next(
                    (i for i, result in enumerate(bucket) if result.source_call_id == call.id), None
                )
                if match is None:
                    match = next(
                        (i for i, result in enumerate(bucket) if not result.source_call_id), None
                    )
            elif bucket:
                match = 0

            if match is not None:
                ordered[position] = bucket.pop(match)
            else:
                deferred.append(call)
                deferred_positions.append(position)

        if deferred:
            results = await self.execute_batch(calls=deferred)
            if len(results) != len(deferred):
                raise ValueError("Deferred tool result count does not match calls")
            for position, result in zip(deferred_positions, results, strict=True):
                ordered[position] = result

        return [result for result in ordered if result is not None]
