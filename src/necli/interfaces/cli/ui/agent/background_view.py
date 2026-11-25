from __future__ import annotations

import asyncio
import threading
import time
from contextlib import suppress
from contextvars import copy_context

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from necli.core.models.background import BackgroundJobSnapshot
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.agent.tool_view import show_tool_combined
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.rows import RowGroup
from necli.interfaces.cli.ui.text_layout import clip_visible, visible_width

_VIEWS: dict[str, BackgroundTaskView] = {}
_VIEWS_LOCK = threading.RLock()


def _short(text: str, width: int) -> str:
    """Normalize and clip background command text to a terminal-cell width"""
    normalized = " ".join(text.split())
    return clip_visible(s=normalized, width=width)


def _elapsed(job) -> float:
    """Return elapsed runtime for a running or completed background job"""
    end = job.finished_at or time.monotonic()
    return max(0.0, end - job.started_at)


def _status(job) -> tuple[str, str]:
    """Return the current glyph and theme color for a background job"""
    if job.status == "done":
        return ui_for_render().get(path="symbols.done"), t(role="success")

    if job.status in ("error", "timeout"):
        return ui_for_render().get(path="symbols.error"), t(role="error")

    if job.status == "cancelled":
        return ui_for_render().get(path="symbols.stopped"), t(role="warning")

    return ui_for_render().get(path="symbols.pending"), t(role="warning")


class BackgroundTaskView:
    """Own the compact row and overlay lifecycle for one background job"""

    def __init__(self, job, *, cancel_job=None, snapshot_output=None, snapshot_job=None) -> None:
        """Initialize view state for one background job"""
        self.context = copy_context()
        self.job = job
        self.cancel_job = cancel_job
        self.snapshot_output = snapshot_output
        self.snapshot_job = snapshot_job
        self.shell = None
        self.overlay_task: asyncio.Task | None = None
        self._invalidate_pending = False
        self._invalidate_lock = threading.Lock()

    def attach(self) -> None:
        """Attach the compact task row to the active shell"""
        with _VIEWS_LOCK:
            if _VIEWS.get(self.job.id) is not self:
                return

            if self.job.delivered and self.job.deliver_result:
                _VIEWS.pop(self.job.id, None)
                return

        shell = get_shell()

        if shell is None:
            return

        self.shell = shell
        shell.attach_rows(
            key=f"background-{self.job.id}",
            group=RowGroup(
                label_fn=self.label,
                open_fn=self.open,
                kind="task",
                animated=True,
                cancel_fn=self.cancel,
            ),
        )

    def detach(self) -> None:
        """Detach the task row and print its final static command when finished"""
        shell = self.shell or get_shell()

        if shell is None:
            return

        finished = self.job.status != "running"
        self.shell = None
        shell.detach_rows(key=f"background-{self.job.id}")

        if finished and (self.job.deliver_result or self.job.status == "cancelled"):
            if self.job.status == "done":
                status = "ok"
            else:
                status = "error"

            result = ToolResult(
                name="shell",
                status=status,
                output=self.job.output,
                exit_code=self.job.exit_code,
                command=self.job.command,
                elapsed=_elapsed(job=self.job),
            )
            show_tool_combined(
                call=ToolCall(
                    command=self.job.command,
                    tool_name="shell",
                    args={"command": self.job.command, "background": True},
                ),
                result=result,
            )

    def label(self) -> str:
        """Build the compact task-row label"""
        glyph, _style = _status(job=self.job)
        tail = f"{self.job.id}{ui_for_render().get(path='symbols.separator')}{format_duration(seconds=_elapsed(job=self.job))}"
        # Available command width in terminal cells
        budget = max(12, 80 - visible_width(s=tail) - 8)

        if self.shell is not None:
            # Available command width in terminal cells
            budget = max(12, self.shell._width() - visible_width(s=tail) - 8)

        return f"{glyph} {ui_for_render().get(path='activity_icons.working')} {_short(text=self.job.command, width=budget)}  {tail}"

    def cancel(self) -> bool:
        """Cancel the running background command"""
        if self.cancel_job is None:
            return False
        return self.cancel_job(job_id=self.job.id)

    def open(self) -> None:
        """Open the job output overlay when one is not already active"""
        shell = self.shell

        if shell is None or (
            self.overlay_task is not None and not self.overlay_task.done()
        ):
            return

        self.overlay_task = asyncio.create_task(coro=self._show(shell=shell))

    async def _show(self, shell) -> None:
        """Run the job overlay together with its invalidation ticker"""
        ticker = asyncio.create_task(_overlay_ticker(shell=shell))

        try:
            await shell.run_overlay(overlay=BackgroundTaskOverlay(
                job=self.job, cancel_job=self.cancel_job,
                snapshot_output=self.snapshot_output, snapshot_job=self.snapshot_job,
            ))
        finally:
            ticker.cancel()

            with suppress(asyncio.CancelledError):
                await ticker

    def invalidate(self) -> None:
        """Coalesce thread-safe shell invalidation requests"""
        shell = self.shell

        if shell is None:
            return

        loop = getattr(shell, "_loop", None)

        if loop is None or not loop.is_running():
            shell.invalidate()
            return

        with self._invalidate_lock:
            if self._invalidate_pending:
                return

            self._invalidate_pending = True

        def _invalidate() -> None:
            """Clear the pending flag and invalidate the still-bound shell"""
            with self._invalidate_lock:
                self._invalidate_pending = False

            if self.shell is shell:
                shell.invalidate()

        def _schedule_invalidate() -> None:
            """Schedule the coalesced invalidation on the UI event loop"""
            loop.call_later(0.1, _invalidate)

        loop.call_soon_threadsafe(_schedule_invalidate)


class BackgroundTaskOverlay(Overlay):
    """Render and navigate the full background-job output view"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(self, job, *, cancel_job=None, snapshot_output=None, snapshot_job=None) -> None:
        """Initialize overlay scrolling and follow state"""
        super().__init__()
        self.job = job
        self.cancel_job = cancel_job
        self.snapshot_output = snapshot_output
        self.snapshot_job = snapshot_job
        self.offset = 0
        self.page = 1
        self.follow = True
        self.total = 0
        self._lines_key = None
        self._cached_lines: list[Text] | None = None

    def version(self):
        """Return the render version used to refresh live job output"""
        if self.snapshot_job is not None:
            snapshot = self.snapshot_job(job_id=self.job.id)

            if snapshot is not None:
                self.job = snapshot

        tick = 0

        if self.job.status == "running":
            # Overlay refresh tick in fifths of a second
            tick = int(time.monotonic() * 5)

        return (self.job.revision, self.offset, self.follow, tick)

    def _lines(self, width: int) -> list[Text]:
        """Build wrapped command and output lines for the current job snapshot"""
        # Inner output width in terminal cells
        inner = max(20, width - 6)
        style = ui_for_render()
        strong = style.get(path="styles.strong")
        primary = t(role="fg_primary")
        muted = t(role="dim_text")
        lines = [Text("Command", style=f"{strong} {t(role='accent')}")]
        command = self.job.command

        for raw in command.splitlines() or [""]:
            while len(raw) > inner:
                lines.append(Text("  " + raw[:inner], style=primary))
                raw = raw[inner:]
            lines.append(Text("  " + raw, style=primary))

        lines.extend([Text(""), Text("Output", style=f"{strong} {t(role='warning')}")])
        if self.snapshot_output is not None:
            output = self.snapshot_output(job_id=self.job.id, max_chars=50_000)
        elif isinstance(self.job, BackgroundJobSnapshot):
            output = self.job.output[-50_000:]
        else:
            output = ""

        if not output:
            lines.append(Text("  " + tr(key="background.no_output"), style=style.get(path="styles.secondary")))
        else:
            for raw in output.rstrip().splitlines():
                if not raw:
                    lines.append(Text(""))
                    continue

                while len(raw) > inner:
                    lines.append(Text("  " + raw[:inner], style=muted))
                    raw = raw[inner:]

                lines.append(Text("  " + raw, style=muted))

        return lines

    def render(self, width: int):
        """Build the paginated background-job output panel"""
        budget = 20

        if self.shell is not None:
            budget = self.shell.overlay_budget()

        settings = current_ui_settings()
        appearance = getattr(settings, "appearance_revision", None)
        theme = appearance() if callable(appearance) else None
        # Refresh only when output or its wrapping/theme changes, not just
        # because the elapsed-time header ticks five times a second.
        key = (width, self.job.revision, id(settings), theme)
        if self._lines_key != key or self._cached_lines is None:
            self._cached_lines = self._lines(width=width)
            self._lines_key = key
        lines = self._cached_lines
        self.total = len(lines)
        # Visible output page height in terminal rows
        self.page = max(1, budget - 4)
        max_offset = max(0, len(lines) - self.page)

        if self.follow:
            self.offset = max_offset
        else:
            self.offset = max(0, min(self.offset, max_offset))

        visible = lines[self.offset : self.offset + self.page]

        while len(visible) < self.page:
            visible.append(Text(""))

        glyph, color = _status(job=self.job)
        title = f" {glyph} Background{ui_for_render().get(path='symbols.separator')}{self.job.id} "
        subtitle = f" {self.job.status}{ui_for_render().get(path='symbols.separator')}{format_duration(seconds=_elapsed(job=self.job))} "
        return Panel(
            Group(*visible),
            box=getattr(box, ui_for_render().get(path="borders.subagent")),
            title=title,
            title_align="left",
            subtitle=subtitle,
            subtitle_align="right",
            border_style=color,
            padding=tuple(ui_for_render().get(path="paddings.subagent_panel")),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return localized navigation and cancellation hints"""
        hint = tr(key="background.task_hint")

        if self.job.status == "running":
            hint += f"{ui_for_render().get(path='symbols.separator')}{tr(key='background.cancel_hint')}"

        return hint

    def handle_key(self, key: str, event) -> bool:
        """Apply navigation, cancellation, and close keys to the overlay"""
        del event

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "c-x" and self.job.status == "running":
            if self.cancel_job is not None:
                self.cancel_job(job_id=self.job.id)
        elif key in ("up", "k", "c-p"):
            self.follow = False
            self.offset = max(0, self.offset - 1)
        elif key in ("down", "j", "c-n"):
            self.offset += 1

            if self.offset >= max(0, self.total - self.page):
                self.follow = True
        elif key == "pageup":
            self.follow = False
            self.offset = max(0, self.offset - self.page)
        elif key == "pagedown":
            self.offset += self.page
        elif key == "home":
            self.follow = False
            self.offset = 0
        elif key == "end":
            self.follow = True

        return True


async def _overlay_ticker(shell) -> None:
    """Invalidate the shell while a background overlay is open"""
    while True:
        await asyncio.sleep(0.1)
        shell.invalidate()


def _schedule_view(view: BackgroundTaskView, action) -> None:
    """Execute a background-view action on the shell event loop when available"""
    shell = view.shell or get_shell()

    if shell is not None:
        loop = getattr(shell, "_loop", None)
    else:
        loop = None

    if loop is not None and loop.is_running():
        loop.call_soon_threadsafe(action, context=view.context.copy())
    else:
        view.context.copy().run(action)


def attach_background_job(job, *, cancel_job=None, snapshot_output=None, snapshot_job=None) -> None:
    """Register and attach a background-job row when the job is still relevant"""
    view = BackgroundTaskView(job=job, cancel_job=cancel_job, snapshot_output=snapshot_output, snapshot_job=snapshot_job)

    with _VIEWS_LOCK:
        _VIEWS[job.id] = view
        finished = job.status != "running"

        if finished:
            _VIEWS.pop(job.id, None)

    if finished:
        action = view.detach
    else:
        action = view.attach

    _schedule_view(view=view, action=action)


def update_background_job(job) -> None:
    """Update or finalize the registered view for a background job"""
    with _VIEWS_LOCK:
        view = _VIEWS.get(job.id)

        if view is not None:
            view.job = job

        finished = job.status != "running"

        if view is not None and finished:
            _VIEWS.pop(job.id, None)

    if view is not None:
        if finished:
            _schedule_view(view=view, action=view.detach)
        else:
            view.invalidate()


def detach_background_job(job_id: str) -> None:
    """Remove and detach a registered background-job view"""
    with _VIEWS_LOCK:
        view = _VIEWS.pop(job_id, None)

    if view is None:
        return

    _schedule_view(view=view, action=view.detach)
