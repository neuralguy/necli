"""Coordinate agent event delegation and Telegram event mirroring

Classes:
    TelegramEventHandler: Delegates agent events and mirrors selected events to Telegram
        __init__: Initializes the event handler with an optional base handler
        publish: Publishes an agent event through the dispatcher
        dispatch: Delegates and mirrors an agent event
        on_tool_start: Records and delegates a tool start event
        on_tool_result: Delegates and mirrors a tool result
        on_model_response: Ignores the protocol response callback
        on_plan_update: Delegates and mirrors a plan update
        on_status: Delegates and mirrors a status update
        on_subagent_start: Delegates a subagent start event
        on_subagent_status: Delegates a subagent status event
        on_subagent_done: Delegates a subagent completion event
        mirror_user: Mirrors terminal user input
        mirror_assistant: Formats and mirrors an assistant response
        mirror_reasoning: Formats and mirrors assistant reasoning
"""

from __future__ import annotations

import config
import tools
from agent.events import (
    AgentEvent,
    AgentEventHandler,
    ModelResponseReceived,
    PlanUpdated,
    StatusChanged,
    StreamChunkReceived,
    SubagentFinished,
    SubagentStarted,
    SubagentStatusChanged,
    ToolFinished,
    ToolStarted,
    dispatch_event,
)
from agent.planner import Plan
from telegram.bridge import get_bridge
from telegram.event_mirror import (
    format_assistant,
    format_plan,
    format_reasoning,
    format_status,
    format_tool_result,
    format_user,
)


class TelegramEventHandler:
    """Delegate agent events to the base handler and mirror selected events"""

    def __init__(self, base: AgentEventHandler | None):
        """Initialize the decorator with an optional base event handler"""
        self._base = base
        self._pending_call: tools.ToolCall | None = None

    async def publish(self, event: AgentEvent) -> None:
        """Publish an event through the Telegram-aware dispatcher"""
        self.dispatch(event=event)

    def dispatch(self, event: AgentEvent) -> None:
        """Delegate an event and mirror Telegram-relevant event types"""

        if isinstance(event, StreamChunkReceived):
            get_bridge().start_typing()
            dispatch_event(sink=self._base, event=event)
            return

        if isinstance(event, ModelResponseReceived):
            dispatch_event(sink=self._base, event=event)
            get_bridge().stop_typing()

            if event.reasoning:
                if config.get_telegram_show_thinking():
                    self.mirror_reasoning(text=event.reasoning)

            self.mirror_assistant(text=event.text, cancelled=event.cancelled)
            return

        if isinstance(event, ToolStarted):
            self.on_tool_start(call=event.call, subtitle=event.subtitle)
        elif isinstance(event, ToolFinished):
            if self._base is not None:
                self._base.on_tool_result(result=event.result)

            get_bridge().send(text=format_tool_result(call=event.call, result=event.result))
        elif isinstance(event, PlanUpdated):
            self.on_plan_update(plan=event.plan, action=event.action, focus_index=event.focus_index)
        elif isinstance(event, StatusChanged):
            self.on_status(message=event.message, level=event.level)
        elif isinstance(event, SubagentStarted):
            self.on_subagent_start(
                index=event.index,
                total=event.total,
                prompt=event.prompt,
                model_label=event.model_label,
            )
        elif isinstance(event, SubagentStatusChanged):
            self.on_subagent_status(index=event.index, message=event.message)
        elif isinstance(event, SubagentFinished):
            self.on_subagent_done(index=event.index, result=event.result)

    def on_tool_start(self, call: tools.ToolCall, subtitle: str = "") -> None:
        """Record a tool call and delegate its start event to the base handler"""

        if self._base is not None:
            self._base.on_tool_start(call=call, subtitle=subtitle)

        self._pending_call = call

    def on_tool_result(self, result: tools.ToolResult) -> None:
        """Delegate a tool result and render its Telegram summary"""
        call = self._pending_call

        if self._base is not None:
            self._base.on_tool_result(result=result)

        self._pending_call = None
        get_bridge().send(text=format_tool_result(call=call, result=result))

    def on_model_response(self, text: str, usage: dict | None) -> None:
        """Ignore the protocol callback because final responses are mirrored separately"""
        return None

    def on_plan_update(
        self,
        plan: Plan,
        action: str = "",
        focus_index: int | None = None,
    ) -> None:
        """Delegate a plan update and send the current plan to Telegram"""

        if self._base is not None:
            self._base.on_plan_update(plan=plan, action=action, focus_index=focus_index)

        if not plan or not plan.steps:
            return

        get_bridge().send(text=format_plan(plan=plan))

    def on_status(self, message: str, level: str = "info") -> None:
        """Delegate a status update and mirror it to Telegram"""

        if self._base is not None:
            self._base.on_status(message=message, level=level)

        get_bridge().send(text=format_status(message=message, level=level))

    def on_subagent_start(
        self,
        index: int,
        total: int,
        prompt: str,
        model_label: str = "",
    ) -> None:
        """Delegate the start of a subagent run to the base handler"""

        if self._base is not None:
            self._base.on_subagent_start(
                index=index,
                total=total,
                prompt=prompt,
                model_label=model_label,
            )

    def on_subagent_status(self, index: int, message: str) -> None:
        """Delegate a subagent status update to the base handler"""

        if self._base is not None:
            self._base.on_subagent_status(index=index, message=message)

    def on_subagent_done(self, index: int, result=None) -> None:
        """Delegate the completion of a subagent run to the base handler"""

        if self._base is not None:
            self._base.on_subagent_done(index=index, result=result)

    def mirror_user(self, text: str) -> None:
        """Send terminal user input to Telegram"""
        get_bridge().send(text=format_user(text=text))

    def mirror_assistant(self, text: str, cancelled: bool = False) -> None:
        """Convert and send an assistant response to Telegram"""
        message = format_assistant(text=text, cancelled=cancelled)

        if message is not None:
            get_bridge().send(text=message)

    def mirror_reasoning(self, text: str) -> None:
        """Send assistant reasoning to Telegram when configured"""
        message = format_reasoning(text=text)

        if message is not None:
            get_bridge().send(text=message)
