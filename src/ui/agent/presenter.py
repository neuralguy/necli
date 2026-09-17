"""Render typed agent events in the interactive terminal UI

Classes:
    RichAgentPresenter - Dispatches typed agent events to terminal renderers
        __init__ - Initializes pending tool-call rendering state
        publish - Publishes one agent event through the synchronous dispatcher
        dispatch - Routes one typed event to its terminal rendering handler
        on_tool_start - Stores the pending tool call until its result arrives
        on_tool_result - Renders a tool result paired with the pending call
        _render_tool_result - Renders a complete tool event and updates mascot state
        on_model_response - Accepts completed model responses that need no extra terminal rendering
        on_plan_update - Routes plan changes through the live panel or static fallback renderer
        _render_status - Renders one status event with its requested indentation and level style
        on_status - Renders one status message with its level-specific style
        on_subagent_start - Renders one subagent start event
        on_subagent_status - Renders one subagent status update
        on_subagent_done - Renders one completed subagent result
"""

from __future__ import annotations

from agent.events import (
    AgentEvent,
    ModelResponseReceived,
    PlanUpdated,
    StatusChanged,
    StreamChunkReceived,
    SubagentFinished,
    SubagentStarted,
    SubagentStatusChanged,
    ToolFinished,
    ToolStarted,
)
from ui import mascot_hooks
from ui.agent.plan_view import handle_plan_update
from ui.agent.subagent_display import (
    show_subagent_done,
    show_subagent_start,
    show_subagent_status,
)
from ui.agent.tool_view import print_static, show_plan_update, show_tool_combined


class RichAgentPresenter:
    """Own terminal rendering while the agent core only emits events"""

    single_line_tools = False
    is_terminal_presenter = True

    def __init__(self) -> None:
        """Initialize pending tool-call rendering state"""
        self._pending_call = None
        self._pending_subtitle = ""

    async def publish(self, event: AgentEvent) -> None:
        """Publish one agent event through the synchronous dispatcher"""
        self.dispatch(event=event)

    def dispatch(self, event: AgentEvent) -> None:
        """Route one typed event to its terminal rendering handler"""
        if isinstance(event, StreamChunkReceived):
            mascot_hooks.notify_stream_chunk()

        if isinstance(event, ToolStarted):
            self.on_tool_start(call=event.call, subtitle=event.subtitle)
        elif isinstance(event, ToolFinished):
            self._render_tool_result(event=event)
        elif isinstance(event, PlanUpdated):
            self.on_plan_update(
                plan=event.plan,
                action=event.action,
                focus_index=event.focus_index,
            )
        elif isinstance(event, StatusChanged):
            self._render_status(event=event)
        elif isinstance(event, SubagentStarted):
            self.on_subagent_start(
                index=event.index,
                total=event.total,
                prompt=event.prompt,
                model_label=event.model_label,
            )

            if event.total >= 2:
                mascot_hooks.notify_subagents(total=event.total)
        elif isinstance(event, SubagentStatusChanged):
            self.on_subagent_status(index=event.index, message=event.message)
        elif isinstance(event, SubagentFinished):
            self.on_subagent_done(index=event.index, result=event.result)
        elif isinstance(event, ModelResponseReceived):
            self.on_model_response(text=event.text, usage=event.usage)
        elif isinstance(event, StreamChunkReceived):
            return

    def on_tool_start(self, call, subtitle: str = "") -> None:
        """Store the pending tool call until its result arrives"""
        self._pending_call = call
        self._pending_subtitle = subtitle

    def on_tool_result(self, result) -> None:
        """Render a tool result paired with the pending call"""
        if self._pending_call is None:
            raise RuntimeError("Tool result received without a preceding tool call")

        self._render_tool_result(
            event=ToolFinished(
                call=self._pending_call,
                result=result,
                subtitle=self._pending_subtitle,
            )
        )

    def _render_tool_result(self, event: ToolFinished) -> None:
        """Render a complete tool event and update mascot state"""
        self._pending_call = None
        self._pending_subtitle = ""

        show_tool_combined(
            call=event.call,
            result=event.result,
            subtitle=event.subtitle,
        )
        mascot_hooks.notify_tool_result(result=event.result)

    def on_model_response(self, text: str, usage: dict | None) -> None:
        """Accept completed model responses that need no extra terminal rendering"""
        return None

    def on_plan_update(self, plan, action: str = "", focus_index: int | None = None) -> None:
        """Route plan changes through the live panel or static fallback renderer"""
        if handle_plan_update(plan=plan):
            return

        show_plan_update(plan=plan, action=action, focus_index=focus_index)

    def _render_status(self, event: StatusChanged) -> None:
        """Render one status event with its requested indentation and level style"""
        style = {
            "info": "dim",
            "warning": "dim yellow",
            "error": "red",
            "success": "green",
        }.get(event.level, "dim")

        print_static(renderable=f"{' ' * event.indent}[{style}]{event.message}[/{style}]")

    def on_status(self, message: str, level: str = "info") -> None:
        """Render one status message with its level-specific style"""
        self._render_status(event=StatusChanged(message=message, level=level))

    def on_subagent_start(
        self,
        index: int,
        total: int,
        prompt: str,
        model_label: str = "",
    ) -> None:
        """Render one subagent start event"""
        show_subagent_start(
            index=index,
            total=total,
            prompt=prompt,
            model_label=model_label,
        )

    def on_subagent_status(self, index: int, message: str) -> None:
        """Render one subagent status update"""
        show_subagent_status(index=index, message=message)

    def on_subagent_done(self, index: int, result=None) -> None:
        """Render one completed subagent result"""
        show_subagent_done(index=index, result=result)
