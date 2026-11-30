from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Protocol

from necli.application.tools.tool_calls import native_tool_calls_to_calls
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, Failed, ModelEvent
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolResult
from necli.core.ports.model import ModelConversation
from necli.core.ports.tools import ToolCatalog


def has_work_calls(*, calls: list[ToolCall], catalog: ToolCatalog) -> bool:
    """Distinguish task work from turn-control operations using catalog policy"""
    for call in calls:
        descriptor = catalog.get(name=call.tool_name)

        if descriptor is None or descriptor.category != "control":
            return True

    return False


def finish_text(*, results: list[ToolResult]) -> str | None:
    """Read explicit completion text only from a successful tool result"""
    for result in results:
        if result.name == "finish" and result.status == "ok":
            return result.output

    return None


@dataclass(frozen=True)
class LoopStop:
    """Represent a policy-driven stop before a model request"""

    reason: str


class ModelRequestPort(Protocol):
    """Request one normalized assistant response"""

    async def request(self, *, schemas: list[ToolDescriptor], iteration: int) -> AIMessage | LoopStop:
        """Request a response using the supplied schemas for the current iteration"""
        ...


class ModelEventSink(Protocol):
    """Consume canonical events without binding to a provider or presentation layer"""

    def __call__(self, *, event: ModelEvent) -> Awaitable[bool | None] | bool | None:
        """Consume one model event and optionally stop consuming"""
        ...


@dataclass(frozen=True)
class StreamStop:
    """Report a failed, incomplete, or consumer-stopped canonical response"""

    reason: str
    error: Exception | None = None


@dataclass(frozen=True)
class StreamRequestOutcome:
    """Report a completed response or an explicit stream stop"""

    response: AIMessage | None
    stop: StreamStop | None = None


class ToolExecutionPort(Protocol):
    """Execute tool calls selected by the model"""

    async def execute(self, *, calls: list[ToolCall]) -> list[ToolResult]:
        """Execute calls and return results in call order"""
        ...


class ConversationPort(Protocol):
    """Append canonical assistant and tool messages to the conversation"""

    def append_assistant(self, *, response: AIMessage) -> None:
        """Append the assistant response before any tool results"""
        ...

    def append_tool_results(
        self,
        *,
        native_calls: list[dict],
        results: list[ToolResult],
        calls: list[ToolCall],
    ) -> None:
        """Append formatted tool results in native call order"""
        ...

    def append_assistant_only(self, *, response: AIMessage) -> None:
        """Append an assistant response that requires a policy continuation"""
        ...


class LoopPolicy(Protocol):
    """Decide whether to request, continue, or stop the loop"""

    def before_request(self, *, iteration: int) -> LoopStop | None:
        """Return a stop before the request when a policy bound is reached"""
        ...

    def should_continue(self, *, response: AIMessage, calls: list[ToolCall]) -> bool:
        """Return whether the conversation requires another model request"""
        ...

    def after_tools(
        self,
        *,
        response: AIMessage,
        calls: list[ToolCall],
        results: list[ToolResult],
    ) -> LoopStop | None:
        """Stop after an appended tool batch or allow the next request"""
        ...


@dataclass(frozen=True)
class RunBudget:
    """Bound the number of model/tool iterations"""

    max_iterations: int | None


@dataclass(frozen=True)
class RunProfile:
    """Identify the worker and its request, execution, and continuation contracts"""

    name: str
    model: ModelRequestPort
    executor: ToolExecutionPort
    policy: LoopPolicy
    conversation: ConversationPort
    has_tool_results: Callable[[], bool] | None = None


@dataclass(frozen=True)
class ToolCatalogView:
    """Supply current canonical tool descriptors to model requests"""

    get_schemas: Callable[[], list[dict] | tuple[ToolDescriptor, ...]]


@dataclass(frozen=True)
class LoopOutcome:
    """Report the final assistant response, iteration count, and stop reason"""

    response: AIMessage
    iterations: int
    stop_reason: str
    error: Exception | None = None


async def request_stream(
    *,
    conversation: ModelConversation,
    request: ModelRequest,
    on_event: ModelEventSink | None = None,
) -> StreamRequestOutcome:
    """Consume one canonical response and close its iterator on every exit"""
    events = conversation.events(request=request)
    completed: Completed | None = None

    try:
        async for event in events:
            if on_event is not None:
                consumed = on_event(event=event)

                if hasattr(consumed, "__await__"):
                    consumed = await consumed

                if consumed is False:
                    return StreamRequestOutcome(response=None, stop=StreamStop(reason="consumer_stopped"))

            if isinstance(event, Failed):
                return StreamRequestOutcome(response=None, stop=StreamStop(reason="failed", error=event.error))

            if isinstance(event, Completed):
                completed = event
    finally:
        await events.aclose()

    if completed is None:
        return StreamRequestOutcome(response=None, stop=StreamStop(reason="incomplete"))

    return StreamRequestOutcome(
        response=AIMessage(
            content=completed.message.content,
            tool_calls=[{"id": call.id, "name": call.tool_name, "args": call.args} for call in completed.message.tool_calls],
            usage_metadata=asdict(completed.usage),
            response_metadata=dict(completed.metadata),
        ),
    )


class ModelToolLoop:
    """Own model/tool continuation for main and auxiliary agent runs"""

    async def run(
        self,
        *,
        profile: RunProfile,
        catalog: ToolCatalogView,
        budget: RunBudget,
    ) -> LoopOutcome:
        """Run requests and tool execution until completion or budget exhaustion"""
        response = AIMessage(content="")
        iteration = 0

        while budget.max_iterations is None or iteration < budget.max_iterations:
            iteration += 1
            stop = profile.policy.before_request(iteration=iteration)

            if stop is not None:
                return LoopOutcome(response=response, iterations=iteration, stop_reason=stop.reason)

            request = await profile.model.request(schemas=catalog.get_schemas(), iteration=iteration)

            if isinstance(request, LoopStop):
                return LoopOutcome(response=response, iterations=iteration, stop_reason=request.reason)

            response = request
            profile.conversation.append_assistant(response=response)
            calls = native_tool_calls_to_calls(native_calls=response.tool_calls)

            if not profile.policy.should_continue(response=response, calls=calls):
                return LoopOutcome(response=response, iterations=iteration, stop_reason="complete")

            has_tool_results = False

            if profile.has_tool_results is not None:
                has_tool_results = profile.has_tool_results()

            if calls or has_tool_results:
                results = await profile.executor.execute(calls=calls)
                profile.conversation.append_tool_results(
                    native_calls=response.tool_calls,
                    results=results,
                    calls=calls,
                )
                stop = profile.policy.after_tools(response=response, calls=calls, results=results)

                if stop is not None:
                    return LoopOutcome(response=response, iterations=iteration, stop_reason=stop.reason)

            else:
                profile.conversation.append_assistant_only(response=response)


        return LoopOutcome(response=response, iterations=iteration, stop_reason="budget")
