"""Defines typed event contracts at the application and presentation boundary.

Classes:
    AgentEvent - Provides the common base type for published application events
    ToolStarted - Describes the start of a tool call
    ToolFinished - Describes the completion of a tool call
    ModelResponseReceived - Describes a completed model response
    PlanUpdated - Describes a change to the active plan
    StatusChanged - Describes a presentation status update
    SubagentStarted - Describes the start of a subagent task
    SubagentStatusChanged - Describes a subagent status update
    SubagentFinished - Describes the completion of a subagent task
    StreamChunkReceived - Describes an incremental model stream chunk
    EventSink - Defines asynchronous event publication
    AgentEventHandler - Defines the synchronous callback adapter contract
    NullEventSink - Discards events when no presentation is configured
        publish - Discards a published event

Functions:
    dispatch_event - Sends an event through a synchronous dispatcher or callback adapter
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from agent.planner import Plan
from tools.runtime.models import ToolCall, ToolResult


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """Provide the common base type for published application events"""


@dataclass(frozen=True, slots=True)
class ToolStarted(AgentEvent):
    """Describe the start of a tool call"""

    call: ToolCall
    subtitle: str = ""


@dataclass(frozen=True, slots=True)
class ToolFinished(AgentEvent):
    """Describe the completion of a tool call"""

    call: ToolCall
    result: ToolResult
    subtitle: str = ""


@dataclass(frozen=True, slots=True)
class ModelResponseReceived(AgentEvent):
    """Describe a completed model response"""

    text: str
    usage: dict | None = None
    reasoning: str = ""
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class PlanUpdated(AgentEvent):
    """Describe a change to the active plan"""

    plan: Plan
    action: str = ""
    focus_index: int | None = None


@dataclass(frozen=True, slots=True)
class StatusChanged(AgentEvent):
    """Describe a presentation status update"""

    message: str
    level: str = "info"
    indent: int = 2


@dataclass(frozen=True, slots=True)
class SubagentStarted(AgentEvent):
    """Describe the start of a subagent task"""

    index: int
    total: int
    prompt: str
    model_label: str = ""


@dataclass(frozen=True, slots=True)
class SubagentStatusChanged(AgentEvent):
    """Describe a subagent status update"""

    index: int
    message: str


@dataclass(frozen=True, slots=True)
class SubagentFinished(AgentEvent):
    """Describe the completion of a subagent task"""

    index: int
    result: object = None


@dataclass(frozen=True, slots=True)
class StreamChunkReceived(AgentEvent):
    """Describe an incremental model stream chunk"""

    text: str
    kind: str = "text"
    message_id: str | None = None


@runtime_checkable
class EventSink(Protocol):
    """Define asynchronous event publication"""

    async def publish(self, event: AgentEvent) -> None:
        """Publish an application event"""
        ...


@runtime_checkable
class AgentEventHandler(Protocol):
    """Define the synchronous callback adapter contract"""

    def on_tool_start(self, call: ToolCall, subtitle: str = "") -> None:
        """Handle the start of a tool call"""
        ...

    def on_tool_result(self, result: ToolResult) -> None:
        """Handle the completion result of a tool call"""
        ...

    def on_model_response(self, text: str, usage: dict | None) -> None:
        """Handle a completed model response"""
        ...

    def on_plan_update(
        self, plan: Plan, action: str = "", focus_index: int | None = None
    ) -> None:
        """Handle a change to the active plan"""
        ...

    def on_status(self, message: str, level: str = "info") -> None:
        """Handle a presentation status update"""
        ...

    def on_subagent_start(
        self,
        index: int,
        total: int,
        prompt: str,
        model_label: str = "",
    ) -> None:
        """Handle the start of a subagent task"""
        ...

    def on_subagent_status(self, index: int, message: str) -> None:
        """Handle a subagent status update"""
        ...

    def on_subagent_done(self, index: int, result: object = None) -> None:
        """Handle the completion of a subagent task"""
        ...


class NullEventSink:
    """Discard events when no presentation is configured"""

    async def publish(self, event: AgentEvent) -> None:
        """Discard a published event"""
        return None


def dispatch_event(sink: object | None, event: AgentEvent) -> None:
    """Send an event through a synchronous dispatcher or callback adapter"""
    if sink is None:
        return

    dispatch = getattr(sink, "dispatch", None)

    if callable(dispatch):
        dispatch(event=event)
        return

    if isinstance(event, ToolStarted):
        callback = getattr(sink, "on_tool_start", None)

        if callable(callback):
            callback(call=event.call, subtitle=event.subtitle)

        return

    if isinstance(event, ToolFinished):
        callback = getattr(sink, "on_tool_result", None)

        if callable(callback):
            callback(result=event.result)

        return

    if isinstance(event, ModelResponseReceived):
        callback = getattr(sink, "on_model_response", None)

        if callable(callback):
            callback(text=event.text, usage=event.usage)

        return

    if isinstance(event, PlanUpdated):
        callback = getattr(sink, "on_plan_update", None)

        if callable(callback):
            callback(
                plan=event.plan,
                action=event.action,
                focus_index=event.focus_index,
            )

        return

    if isinstance(event, StatusChanged):
        callback = getattr(sink, "on_status", None)

        if callable(callback):
            callback(message=event.message, level=event.level)

        return

    if isinstance(event, SubagentStarted):
        callback = getattr(sink, "on_subagent_start", None)

        if callable(callback):
            callback(
                index=event.index,
                total=event.total,
                prompt=event.prompt,
                model_label=event.model_label,
            )

        return

    if isinstance(event, SubagentStatusChanged):
        callback = getattr(sink, "on_subagent_status", None)

        if callable(callback):
            callback(index=event.index, message=event.message)

        return

    if isinstance(event, SubagentFinished):
        callback = getattr(sink, "on_subagent_done", None)

        if callable(callback):
            callback(index=event.index, result=event.result)

        return

    if isinstance(event, StreamChunkReceived):
        callback = getattr(sink, "emit_stream_chunk", None)

        if callable(callback):
            if event.message_id is not None:
                callback(text=event.text, kind=event.kind, message_id=event.message_id)
            else:
                callback(text=event.text, kind=event.kind)

        return

    return
