from collections.abc import Callable
from contextlib import aclosing

from necli.core.models.agent import ModelSelection
from necli.core.models.provider_messages import AIMessage, BaseMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, Failed, TextDelta
from necli.core.ports.events import EventSink
from necli.core.ports.model import ModelGateway


class ApplicationModelAccess:
    """Supply tool schemas and normalized responses without billing"""

    def __init__(self, *, schema_provider: Callable, gateway: ModelGateway) -> None:
        """Create auxiliary access from injected catalog and gateway contracts"""
        self._schema_provider = schema_provider
        self._gateway = gateway

    def schemas(self, *, mode: str) -> list[dict]:
        """Return provider tool schemas for an execution mode"""
        return self._schema_provider(mode=mode)

    async def request(
        self,
        *,
        selection: ModelSelection,
        messages: list[BaseMessage],
        tools: list[dict],
        on_chunk: Callable[[str], None] | None = None,
        event_sink: EventSink | None = None,
        generation_options: dict | None = None,
    ) -> AIMessage:
        """Execute an unbilled request and forward cumulative text"""
        conversation = self._gateway.open(selection=selection)
        event_request = ModelRequest(
            messages=(),
            system_prompt="",
            native_messages=tuple(messages),
            metadata={"provider_tools": tuple(tools)},
            stream=on_chunk is not None,
            throttle_text=False,
            bill_usage=False,
            report_round_model=False,
            generation_options=generation_options or {},
            event_sink=event_sink,
        )
        completed = None

        async with aclosing(thing=conversation.events(request=event_request)) as events:
            async for event in events:
                if isinstance(event, TextDelta) and on_chunk is not None:
                    on_chunk(event.text)
                elif isinstance(event, Completed):
                    completed = event
                elif isinstance(event, Failed):
                    raise event.error

        if completed is None:
            raise RuntimeError("Model conversation ended without a terminal response")

        metadata = completed.metadata
        return AIMessage(
            content=str(metadata.get("text", "")),
            tool_calls=list(metadata.get("tool_calls", ())),
            additional_kwargs={"reasoning_content": metadata.get("reasoning_content", "")},
            usage_metadata=dict(metadata.get("usage_metadata") or {}),
            response_metadata={"finish_reason": metadata.get("finish_reason", "")},
        )
