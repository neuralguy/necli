from __future__ import annotations

from collections.abc import Callable

from necli.core.models.agent_events import (
    AgentEvent,
    AgentNotice,
    ModelResponseReceived,
    PlanUpdated,
    RoundProgressEvent,
    StatusChanged,
    StreamChunkReceived,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
    ToolFinished,
    TurnCompleted,
)
from necli.core.models.planning import Plan
from necli.core.models.streaming import ModelRetryScheduled
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.event_mirror import (
    format_assistant,
    format_plan,
    format_reasoning,
    format_status,
    format_tool_result,
    format_user,
)
from necli.interfaces.telegram.projection import TelegramProjection


class TelegramEventHandler:
    """Mirror Telegram-relevant agent events independently"""

    def __init__(
        self,
        *,
        bridge: TelegramBridge,
        projection: TelegramProjection,
        settings: SettingsPort,
        localization: Localization,
        on_subagent_run: Callable[..., None],
    ) -> None:
        """Initialize the independent event handler"""
        self.bridge = bridge
        self.projection = projection
        self.settings = settings
        self.localization = localization
        self.on_subagent_run = on_subagent_run

    def emit(self, event: AgentEvent) -> None:
        """Route one event to Telegram"""
        self.projection.emit(event=event)

        if isinstance(event, SubagentRunStarted):
            if not self.bridge.is_silent_turn:
                self.on_subagent_run(tracker=self.projection.active_subagent_run)

            return

        if isinstance(event, (SubagentWorkerRegistered, SubagentProgressEvent, SubagentRunFinished, SubagentRunArchiveCompleted, RoundProgressEvent)):
            return

        if isinstance(event, ModelRetryScheduled):
            self.bridge.stop_typing()
            self.bridge.show_request_retry(attempt=event.attempt, total=event.total)
            return

        if isinstance(event, StreamChunkReceived):
            self.bridge.start_typing()

            if event.kind == "reasoning":
                if self.settings.get(key="telegram_show_thinking", default=True):
                    self.bridge.stream_text(text=event.text, kind="reasoning")
            elif event.kind in ("text", "finish"):
                self.bridge.stream_text(text=event.text)

            return

        if isinstance(event, ModelResponseReceived):
            if event.incomplete:
                self.bridge.finish_request_notice(text=self.localization.t(key="tgm.model_incomplete"))
            else:
                self.bridge.finish_request_notice()

            usage = event.usage or {}
            input_tokens, output_tokens = usage_parts(usage=usage)

            self.bridge.update_task_status(
                request=True,
                input_tokens=input_tokens,
                cache_tokens=cache_read_part(usage=usage),
                output_tokens=output_tokens,
            )
            self.bridge.stop_typing()

            if self.bridge.is_silent_turn:
                self.bridge.finish_stream(text=None)

                if event.cancelled:
                    self.bridge.buffer_silent_answer(text=event.text, cancelled=True)

                return

            reasoning = None

            if self.settings.get(key="telegram_show_thinking", default=True):
                reasoning = format_reasoning(text=event.reasoning)

            message = format_assistant(text=event.text, cancelled=event.cancelled, settings=self.settings)

            if not self.bridge.finish_stream(text=message, reasoning=reasoning) and message is not None:
                self.bridge.send(text=message)

            return

        if isinstance(event, TurnCompleted):
            if event.interrupted:
                self.bridge.finish_request_notice()

            if self.bridge.is_silent_turn:
                self.bridge.buffer_silent_answer(text=event.text, cancelled=event.interrupted)

            return

        if isinstance(event, ToolFinished):
            self.bridge.record_tool_result(call=event.call, result=event.result)
            self.bridge.send(
                text=format_tool_result(
                    call=event.call,
                    result=event.result,
                    settings=self.settings,
                    localization=self.localization,
                ),
                tool_result=True,
            )
            return

        if isinstance(event, PlanUpdated):
            self._on_plan_update(plan=event.plan)
            return

        if isinstance(event, StatusChanged):
            self._on_status(message=event.message, level=event.level)
            return

        if isinstance(event, AgentNotice):
            self._on_status(
                message=self.localization.t(key=event.code, **event.parameters),
                level=event.level,
            )

    def _on_plan_update(self, plan: Plan) -> None:
        """Send a non-empty plan to Telegram"""

        if plan and plan.steps:
            self.bridge.send(text=format_plan(plan=plan))

    def _on_status(self, message: str, level: str = "info") -> None:
        """Send a status message to Telegram"""
        self.bridge.send(text=format_status(message=message, level=level))

    def mirror_user(self, text: str) -> None:
        """Send terminal user input to Telegram"""
        self.bridge.send(text=format_user(text=text))

    def mirror_assistant(self, text: str, cancelled: bool = False) -> None:
        """Convert and send an assistant response to Telegram"""
        message = format_assistant(text=text, cancelled=cancelled, settings=self.settings)

        if message is not None:
            self.bridge.send(text=message)
