from __future__ import annotations

from necli.application.agent.context import get_current_context
from necli.application.agent.working import background_work_pending
from necli.core.models.agent_events import (
    AgentEvent,
    AgentNotice,
    ModelResponseReceived,
    PlanUpdated,
    RoundProgressEvent,
    StatusChanged,
    StreamChunkReceived,
    StreamLifecycleEvent,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
    ToolBatchStarted,
    ToolFinished,
    ToolStarted,
    TurnCompleted,
    WorkflowPhaseChanged,
)
from necli.core.models.events import BackgroundJobEvent
from necli.core.models.streaming import ModelRetryScheduled
from necli.core.models.tools import ToolCall
from necli.core.models.usage import cache_read_part, usage_parts
from necli.core.ports.settings import SettingsPort
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.event_mirror import (
    format_reasoning,
    format_status,
)
from necli.interfaces.telegram.projection import TelegramProjection
from necli.interfaces.telegram.rich_format import Answer


def _tool_action(*, call: ToolCall) -> str:
    """Classify a tool invocation by the action visible to the user"""
    if call.tool_name == "finish":
        return "answer"

    if call.tool_name in {"read", "grep", "web_search", "web_fetch", "read_file", "search_sessions", "skill", "expand_tool_result"}:
        return "research"

    if call.tool_name == "shell":
        command = str(call.args.get("command", call.command))
        words = {word.strip(";|&()\"'").rsplit("/", 1)[-1] for word in command.split()}

        if words & {"pytest", "unittest", "vitest", "jest", "ctest", "ruff", "mypy", "pyright"} or "test" in words and words & {"npm", "pnpm", "yarn", "make", "cargo", "go", "uv", "dotnet"}:
            return "testing"

        if words & {"ls", "rg", "grep", "find", "head", "tail", "wc", "which", "pwd"} or "git" in words and words & {"status", "diff", "log", "show"}:
            return "research"

    if call.tool_name in {"docx", "pptx"} and call.args.get("action") in {"inspect", "validate", "export_json"}:
        return "research"

    return "work"


class TelegramEventHandler:
    """Mirror Telegram-relevant agent events independently"""

    def __init__(
        self,
        *,
        bridge: TelegramBridge,
        projection: TelegramProjection,
        settings: SettingsPort,
        localization: Localization,
    ) -> None:
        """Initialize the independent event handler"""
        self.bridge = bridge
        self.projection = projection
        self.settings = settings
        self.localization = localization
        self._last_answer: Answer | None = None
        self._response_text = ""
        self._logged_text = ""

    def _record_intermediate_text(self) -> None:
        """Add only the newly produced part of the current model response"""
        text = self._response_text.removeprefix(self._logged_text).strip()

        if text:
            self.bridge.record_agent_message(text=text)

        self._logged_text = self._response_text

    def emit(self, event: AgentEvent) -> None:
        """Route one event to Telegram"""
        self.projection.emit(event=event)

        if isinstance(event, BackgroundJobEvent):
            self.bridge.show_background_job(event=event)
            return

        if isinstance(event, SubagentRunStarted):
            self.bridge.show_subagent_run(run_id=event.run_id, tracker=self.projection.subagent_runs[event.run_id])
            return

        if isinstance(event, SubagentRunFinished):
            self.bridge.finish_subagent_run(run_id=event.run_id)
            return

        if isinstance(event, RoundProgressEvent):
            if event.kind in {"start", "continue"}:
                if event.kind == "continue" and self.bridge.has_task_preview:
                    self._record_intermediate_text()

                self._response_text = ""
                self._logged_text = ""
                self._last_answer = None
                self.bridge.discard_draft()
                self.bridge.show_action(action="research", can_stop=True)
            elif event.kind == "waiting":
                if self.bridge.has_task_preview and event.text:
                    self._response_text = event.text
                    self._record_intermediate_text()
                    self.bridge.discard_stream()

                self.bridge.show_action(action="waiting", can_stop=False)
            elif event.kind == "stream" and event.call == "finish":
                self.bridge.show_action(action="answer", can_stop=True)

            return

        if isinstance(event, (SubagentWorkerRegistered, SubagentProgressEvent, SubagentRunArchiveCompleted, WorkflowPhaseChanged)):
            return

        if isinstance(event, ModelRetryScheduled):
            self._response_text = ""
            self._logged_text = ""
            self.bridge.stop_typing()
            self.bridge.discard_stream()
            self.bridge.show_request_retry(attempt=event.attempt, total=event.total)
            return

        if isinstance(event, StreamLifecycleEvent) and event.kind == "restarted":
            self.bridge.discard_stream()
            return

        if isinstance(event, StreamChunkReceived):
            self.bridge.finish_request_notice()
            self.bridge.start_typing()

            if event.kind == "reasoning":
                if not self.bridge.rich_messages and self.settings.get(key="telegram_show_thinking", default=True):
                    self.bridge.stream_text(text=event.text, kind="reasoning")
            elif event.kind in ("text", "finish"):
                if event.kind == "text":
                    self._response_text = event.text
                else:
                    self.bridge.show_action(action="answer", can_stop=True)

                context = get_current_context()

                if not (self.bridge.has_task_preview and context is not None and background_work_pending(ctx=context)):
                    self.bridge.stream_text(text=event.text)

            return

        if isinstance(event, ModelResponseReceived):
            if event.incomplete:
                self.bridge.finish_request_notice(text=self.localization.t(key="tgm.model_incomplete"), terminal=True)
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

            if self.bridge.has_task_preview and not event.cancelled and not event.recorded:
                self._response_text = event.text

                if any(call.get("name") != "finish" for call in event.calls):
                    self._record_intermediate_text()

            if self.bridge.is_silent_turn:
                if event.cancelled:
                    self.bridge.buffer_silent_answer(text=event.text, cancelled=True)

                return

            reasoning = None

            if not self.bridge.rich_messages and self.settings.get(key="telegram_show_thinking", default=True):
                reasoning = format_reasoning(text=event.reasoning, localization=self.localization)

            message = Answer.from_model(text=event.text, cancelled=event.cancelled)

            if self.bridge.has_task_preview:
                if event.cancelled:
                    self._last_answer = message
                    self.bridge.finish_stream(text=message, reasoning=reasoning, final=True)
                elif reasoning is not None:
                    self.bridge.finish_reasoning(text=reasoning)
            else:
                self._last_answer = message
                self.bridge.finish_stream(text=message, reasoning=reasoning)

            return

        if isinstance(event, TurnCompleted):
            self._response_text = ""
            self._logged_text = ""
            last_answer, self._last_answer = self._last_answer, None

            if event.interrupted:
                self.bridge.finish_request_notice()

            if self.bridge.is_silent_turn:
                self.bridge.buffer_silent_answer(text=event.text, cancelled=event.interrupted)
            else:
                message = Answer.from_model(text=event.text, cancelled=event.interrupted)

                if message != last_answer and not (event.interrupted and last_answer is not None and last_answer.cancelled):
                    self.bridge.finish_stream(text=message, final=True)
                else:
                    self.bridge.discard_draft()

            return

        if isinstance(event, ToolBatchStarted) and event.calls:
            self.bridge.show_action(action=_tool_action(call=event.calls[0]), can_stop=False)
            return

        if isinstance(event, ToolStarted):
            self.bridge.show_action(action=_tool_action(call=event.call), can_stop=False)

            if self.bridge.has_task_preview:
                self._record_intermediate_text()

            return

        if isinstance(event, ToolFinished):
            self.bridge.record_tool_result(call=event.call, result=event.result)

            if (event.result.data.get("wait_for_background") or event.result.data.get("background_task_id")) and self.bridge.has_task_preview:
                return

            self.bridge.send_tool_result(call=event.call, result=event.result)
            return

        if isinstance(event, PlanUpdated):
            self.bridge.show_task_plan(plan=event.plan)
            return

        if isinstance(event, StatusChanged):
            self._on_status(message=event.message, level=event.level)
            return

        if isinstance(event, AgentNotice):
            self._on_status(
                message=self.localization.t(key=event.code, **event.parameters),
                level=event.level,
            )

    def _on_status(self, message: str, level: str = "info") -> None:
        """Put task errors in the preview and send other status messages"""
        if level == "error" and self.bridge.has_task_preview:
            self.bridge.finish_request_notice(text=message)
            return

        self.bridge.send(text=format_status(message=message, level=level, localization=self.localization))
