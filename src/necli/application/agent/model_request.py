from collections.abc import Callable
from dataclasses import dataclass, replace

from necli.application.agent.loop_kernel import (
    LoopStop,
    ModelEventSink,
    ModelRequestPort,
    request_stream,
)
from necli.core.models.agent_events import ModelResponseReceived
from necli.core.models.provider_messages import AIMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed, TextDelta
from necli.core.models.tools import ToolDescriptor
from necli.core.ports.model import ModelConversation


@dataclass
class CanonicalModelRequestAdapter(ModelRequestPort):
    """Prepare typed requests and adapt one canonical response for the shared loop"""

    conversation: ModelConversation
    canonical_request: ModelRequest
    on_chunk: Callable[[str], None] | None = None
    on_event: ModelEventSink | None = None

    async def request(
        self, *, schemas: list[ToolDescriptor], iteration: int
    ) -> AIMessage | LoopStop:
        """Request one response, retaining canonical request state for every iteration"""
        prepared = replace(
            self.canonical_request,
            tools=tuple(schemas),
            stream=self.on_chunk is not None,
        )

        completed = None

        async def consume_event(*, event):
            """Publish delivery events and retain the canonical terminal fields"""
            nonlocal completed

            if isinstance(event, Completed):
                completed = event

            if self.on_event is not None:
                consumed = self.on_event(event=event)

                if hasattr(consumed, "__await__"):
                    consumed = await consumed

                if consumed is False:
                    return False

            if isinstance(event, Completed) and self.on_event is not None:
                consumed = self.on_event(
                    event=ModelResponseReceived(
                        text=event.message.content,
                        usage={
                            "input_tokens": event.usage.input_tokens,
                            "output_tokens": event.usage.output_tokens,
                            "cache_read_tokens": event.usage.cache_read_tokens,
                        },
                    )
                )

                if hasattr(consumed, "__await__"):
                    consumed = await consumed

                if consumed is False:
                    return False

            if isinstance(event, TextDelta) and self.on_chunk is not None:
                self.on_chunk(event.text)

            return None

        outcome = await request_stream(
            conversation=self.conversation,
            request=prepared,
            on_event=consume_event,
        )

        if outcome.response is not None:
            response = outcome.response
            response.response_metadata["finish_reason"] = completed.stop_reason
            response.response_metadata["usage"] = (
                dict(completed.metadata.get("usage") or {}) | response.usage_metadata
            )
            return response

        if (
            outcome.stop is not None
            and outcome.stop.reason == "failed"
            and outcome.stop.error is not None
        ):
            raise outcome.stop.error

        if outcome.stop is not None:
            return LoopStop(reason=outcome.stop.reason)

        return LoopStop(reason="incomplete")
