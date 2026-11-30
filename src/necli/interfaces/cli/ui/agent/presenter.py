from __future__ import annotations

import time

from rich import box
from rich.panel import Panel
from rich.text import Text

from necli.core.models.agent_events import (
    ActivityChanged,
    AgentEvent,
    AgentNotice,
    HistoryArchived,
    PlanUpdated,
    RoundProgressEvent,
    StatusChanged,
    StatusRefreshRequested,
    StreamChunkReceived,
    StreamLifecycleEvent,
    SubagentFinished,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentStarted,
    SubagentStatusChanged,
    SubagentWorkerRegistered,
    ToolBatchFinished,
    ToolBatchStarted,
    ToolCommandReceived,
    ToolFinished,
    ToolStarted,
)
from necli.core.models.events import BackgroundJobEvent, BackgroundJobProgress
from necli.core.models.streaming import ModelRetryScheduled
from necli.interfaces.cli.ui.agent.background_view import (
    attach_background_job,
    detach_background_job,
    update_background_job,
)
from necli.interfaces.cli.ui.agent.plan_view import handle_plan_update
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.subagent_display import (
    show_subagent_done,
    show_subagent_start,
    show_subagent_status,
)
from necli.interfaces.cli.ui.agent.tool_view import (
    _w,
    print_block,
    print_static,
    render_scan_combined,
    show_command,
    show_plan_update,
    show_scan_combined,
    show_tool_combined,
)
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.shell import Shell


class RichAgentPresenter:
    """Render typed agent events through the CLI projection"""

    def __init__(self, *, projection: CliAgentProjection, shell: Shell, ui, processes, mascot_hooks=None) -> None:
        """Initialize presentation dependencies and pending scan results"""
        self.projection = projection
        self.shell = shell
        self.ui = ui
        self.processes = processes
        self.mascot_hooks = mascot_hooks
        self._scan_pairs = None
        self._scan_batch = False
        self._tool_shell = None
        self._streaming_tools = False

    def _color(self, role: str) -> str:
        """Resolve a theme role against this presenter's settings."""
        return t(role=role, settings=self.ui.settings)

    def emit(self, event: AgentEvent) -> None:
        """Route one factual event to its presentation owner"""
        if isinstance(event, StreamLifecycleEvent):
            if event.kind in {"started", "preview_reset"}:
                self._flush_stream_scans()
                self._streaming_tools = True
            elif event.kind in {"finished", "completed"}:
                self._flush_stream_scans()
                self._streaming_tools = False
        elif isinstance(event, (ToolStarted, ToolFinished)) and event.call.tool_name not in {"read", "grep"}:
            self._flush_stream_scans()
        elif isinstance(event, StreamChunkReceived) and event.kind in {"text", "finish"}:
            self._flush_stream_scans()

        self.projection.stream.emit(event=event)
        self._emit_bound(event=event)

    def _emit_bound(self, event: AgentEvent) -> None:
        """Render one event while its CLI projection is bound"""
        if isinstance(event, HistoryArchived):
            self.projection.render_store.archive(session=event.session)
            self.projection.stream.text = ""
            self.projection.stream.reasoning = ""
            self.projection.stream.reasoning_item = None
            self.projection.stream.stored_text_end = 0
            self.projection.stream.block_streamer.reset()
        elif isinstance(event, StreamChunkReceived):
            if self.mascot_hooks is not None:
                self.mascot_hooks.notify_stream_chunk()
        elif isinstance(event, ModelRetryScheduled):
            if self.mascot_hooks is not None:
                self.mascot_hooks.notify_retry()
            self.projection.emit(event=RoundProgressEvent(kind="retry", attempt=event.attempt, total=event.total, error=str(event.error)))
        elif isinstance(event, RoundProgressEvent):
            self.projection.emit(event=event)
        elif isinstance(event, (SubagentRunStarted, SubagentWorkerRegistered, SubagentProgressEvent, SubagentRunFinished, SubagentRunArchiveCompleted)):
            self.projection.emit(event=event)
        elif isinstance(event, ToolBatchStarted):
            self._scan_batch = sum(call.tool_name in {"read", "grep"} for call in event.calls) >= 2
            if self._scan_pairs is None:
                self._scan_pairs = []

        elif isinstance(event, ToolBatchFinished):
            if self._streaming_tools:
                return

            if self._scan_pairs:
                self._render_scan_batch()
            self._scan_pairs = None
            self._scan_batch = False
        elif isinstance(event, ToolFinished):
            if event.call.tool_name == "poll":
                self._render_poll_answer(result=event.result)
            elif (self._scan_batch or self._streaming_tools) and event.call.tool_name in {"read", "grep"}:
                self._scan_pairs.append((event.call, event.result, event.subtitle))

                if self._streaming_tools:
                    self.shell.set_dynamic(
                        key="scans",
                        renderable=render_scan_combined(
                            pairs=[(call, result) for call, result, _ in self._scan_pairs],
                        ),
                    )
            elif event.call.tool_name == "shell" and event.call.args.get("background") is True and event.result.status == "ok":
                pass
            else:
                self._render_tool_result(event=event)

            self._clear_tool_zone()
        elif isinstance(event, ToolStarted):
            has_stream_preview = any(
                tool.name == event.call.tool_name
                for tool in self.projection.stream.native_tools.values()
            )

            if not has_stream_preview and event.call.tool_name not in {"read", "grep", "poll", "shell", "subagent"}:
                self._tool_shell = self._raise_tool_zone(call=event.call, detail=self._working_detail(call=event.call))
        elif isinstance(event, ToolCommandReceived):
            show_command(cmd=event.call.command, tool_name=event.call.tool_name, args=event.call.args, subtitle=event.subtitle)
        elif isinstance(event, PlanUpdated):
            self._on_plan_update(plan=event.plan, action=event.action, focus_index=event.focus_index)
        elif isinstance(event, StatusChanged):
            self._render_status(event=event)
        elif isinstance(event, AgentNotice):
            self._render_notice(event=event)
        elif isinstance(event, BackgroundJobProgress):
            update_background_job(job=event.job)
        elif isinstance(event, BackgroundJobEvent):
            if event.kind == "started":
                manager = getattr(self.projection.context, "background_manager", None)
                cancel_job = getattr(manager, "cancel_background", None)
                attach_background_job(job=event.job, cancel_job=cancel_job, snapshot_output=getattr(manager, "snapshot_job_output", None), snapshot_job=getattr(manager, "snapshot_job_state", None))
            elif event.kind == "updated":
                update_background_job(job=event.job)
            elif event.kind == "detached":
                detach_background_job(job_id=event.job.id)
        elif isinstance(event, StatusRefreshRequested):
            if self.projection.refresh_status is not None:
                self.projection.refresh_status()
        elif isinstance(event, ActivityChanged):
            if self.projection.refresh_activity is not None:
                self.projection.refresh_activity(activity=event.activity)
        elif isinstance(event, SubagentStarted):
            show_subagent_start(index=event.index, total=event.total, prompt=event.prompt, model_label=event.model_label)
            if event.total >= 2:
                if self.mascot_hooks is not None:
                    self.mascot_hooks.notify_subagents(total=event.total)
        elif isinstance(event, SubagentStatusChanged):
            show_subagent_status(index=event.index, message=event.message)
        elif isinstance(event, SubagentFinished):
            show_subagent_done(index=event.index, result=event.result)

    def _raise_tool_zone(self, call, detail: str):
        """Display the delayed shell indicator for an eligible running tool"""
        shell = self.shell

        started = time.monotonic()
        name = call.tool_name or "tool"

        def frame() -> Text | str:
            """Render the current tool indicator frame"""
            elapsed = time.monotonic() - started

            if elapsed < 1.5:
                return ""

            indicator = Text()
            indicator.append(self.ui.settings.get(key="symbols.calls") + " ", style=self._color("dim_text"))
            indicator.append(name, style=f"{self.ui.settings.get(key='styles.strong')} {self._color('accent')}")

            if detail:
                indicator.append(
                    f"{self.ui.settings.get(key='symbols.separator')}{detail}",
                    style=self._color("dim_text"),
                )

            indicator.append(f" {format_duration(seconds=elapsed, decimal_seconds=True)}", style=self.ui.settings.get(key="styles.secondary"))
            return indicator

        shell.set_dynamic(key="tool", renderable=frame)
        return shell

    def _working_detail(self, call) -> str:
        """Build delayed tool detail from the original call arguments"""
        if call.tool_name == "shell":
            return call.args.get("command", call.command)
        return call.args.get("path", call.args.get("pattern", ""))

    def _clear_tool_zone(self) -> None:
        """Remove the delayed shell indicator for a completed tool"""
        if self._tool_shell is not None:
            self._tool_shell.clear_dynamic(key="tool")
            self._tool_shell = None

    def _render_poll_answer(self, result) -> None:
        """Render the prompt and answer rows for a completed poll result"""
        text = Text()
        for line in result.output.strip().split("\n"):
            if line.startswith("Q: "):
                text.append(f"  {self.ui.settings.get(key='symbols.question')} ", style=f"{self.ui.settings.get(key='styles.strong')} {self._color('accent')}")
                text.append(line[3:], style=f"{self.ui.settings.get(key='styles.strong')} {self._color('accent')}")
            elif line.startswith("A: "):
                text.append(f"  {self.ui.settings.get(key='symbols.answer')} ", style=self._color("success"))
                text.append(line[3:], style=f"{self.ui.settings.get(key='styles.strong')} {self._color('success')}")
                text.append("\n")
        if text.plain.strip():
            print_block(renderable=Panel(text, box=getattr(box, self.ui.settings.get(key="borders.notice")), border_style=self._color("accent"), padding=tuple(self.ui.settings.get(key="paddings.notice")), width=_w()))

    def _flush_stream_scans(self) -> None:
        """Finalize the visible scan group before the next transcript block"""
        if not self._streaming_tools or not self._scan_pairs:
            return

        self.shell.clear_dynamic(key="scans")

        if len(self._scan_pairs) == 1:
            call, result, subtitle = self._scan_pairs.pop()
            self._render_tool_result(event=ToolFinished(call=call, result=result, subtitle=subtitle))
        else:
            self._render_scan_batch()

    def _render_scan_batch(self) -> None:
        """Render and persist queued scan completions"""
        pairs = [(call, result) for call, result, _ in self._scan_pairs]
        show_scan_combined(pairs=pairs)
        for call, result, subtitle in self._scan_pairs:
            if self.mascot_hooks is not None:
                self.mascot_hooks.notify_tool_result(result=result)
        self._scan_pairs.clear()

    def _render_notice(self, event: AgentNotice) -> None:
        """Render a localized factual application notice"""
        if event.code == "agent.interrupted" or event.code.startswith("autoprune."):
            return

        message = tr(key=event.code, **event.parameters)
        self._render_status(event=StatusChanged(message=message, level=event.level, indent=event.indent))

    def _render_tool_result(self, event: ToolFinished) -> None:
        """Render a complete tool event and update mascot state"""

        show_tool_combined(
            call=event.call,
            result=event.result,
            subtitle=event.subtitle,
        )
        if self.mascot_hooks is not None:
            self.mascot_hooks.notify_tool_result(result=event.result)

    def _on_plan_update(self, plan, action: str = "", focus_index: int | None = None) -> None:
        """Route plan changes through the live panel or static fallback renderer"""
        if handle_plan_update(plan=plan, shell=self.shell, projection=self.projection, ui=self.ui):
            return

        show_plan_update(plan=plan, action=action, focus_index=focus_index)

    def _render_status(self, event: StatusChanged) -> None:
        """Render one status event with its requested indentation and level style"""
        style = {
            "info": self.ui.settings.get(key="styles.secondary"),
            "warning": f"dim {t(role='warning', settings=self.ui.settings)}",
            "error": t(role="error", settings=self.ui.settings),
            "success": t(role="success", settings=self.ui.settings),
        }.get(event.level, self.ui.settings.get(key="styles.secondary"))

        print_static(renderable=f"{' ' * event.indent}[{style}]{event.message}[/{style}]")
