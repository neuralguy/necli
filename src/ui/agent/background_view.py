"""Render background-task rows and their interactive output overlay

Constants:
    _SPIN - Supplies spinner frames for running background tasks

Objects:
    _VIEWS - Maps active background job identifiers to their terminal views
    _VIEWS_LOCK - Synchronizes background view registration across worker and UI threads

Classes:
    BackgroundTaskView - Owns the compact row and overlay lifecycle for one background job
        __init__ - Initializes view state for one background job
        attach - Attaches the compact task row to the active shell
        detach - Detaches the task row and prints its final static command when finished
        label - Builds the compact task-row label
        cancel - Cancels the running background command
        open - Opens the job output overlay when one is not already active
        _show - Runs the job overlay together with its invalidation ticker
        invalidate - Coalesces thread-safe shell invalidation requests
    BackgroundTaskOverlay - Renders and navigates the full background-job output view
        __init__ - Initializes overlay scrolling and follow state
        version - Returns the render version used to refresh live job output
        _lines - Builds wrapped command and output lines for the current job snapshot
        render - Builds the paginated background-job output panel
        hint - Returns localized navigation and cancellation hints
        handle_key - Applies navigation, cancellation, and close keys to the overlay

Functions:
    _short - Normalizes and clips background command text to a terminal-cell width
    _elapsed - Returns elapsed runtime for a running or completed background job
    _status - Returns the current glyph and theme color for a background job
    _overlay_ticker - Invalidates the shell while a background overlay is open
    _schedule_view - Executes a background-view action on the shell event loop when available
    attach_background_job - Registers and attaches a background-job row when the job is still relevant
    update_background_job - Updates or finalizes the registered view for a background job
    detach_background_job - Removes and detaches a registered background-job view
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import suppress

from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from config.i18n import format_duration
from config.i18n import t as tr
from config.themes import t
from tools.runtime.background import cancel_background_job
from tools.runtime.models import ToolCall, ToolResult
from ui.agent.tool_view import show_tool_combined
from ui.overlay import Overlay
from ui.rows import RowGroup
from ui.shell import get_shell
from ui.text_layout import clip_visible, visible_width

_VIEWS: dict[str, BackgroundTaskView] = {}
_VIEWS_LOCK = threading.RLock()
_SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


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
        return "✓", t(role="success")

    if job.status in ("error", "timeout"):
        return "✗", t(role="error")

    if job.status == "cancelled":
        return "■", t(role="warning")

    frame = int(time.monotonic() * 10) % len(_SPIN)
    return _SPIN[frame], t(role="warning")


class BackgroundTaskView:
    """Own the compact row and overlay lifecycle for one background job"""

    def __init__(self, job) -> None:
        """Initialize view state for one background job"""
        self.job = job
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

        if finished and self.job.deliver_result:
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
        tail = f"{self.job.id} · {format_duration(seconds=_elapsed(job=self.job))}"
        # Available command width in terminal cells
        budget = max(12, 80 - visible_width(s=tail) - 8)

        if self.shell is not None:
            # Available command width in terminal cells
            budget = max(12, self.shell._width() - visible_width(s=tail) - 8)

        return f"{glyph} ⚙︎ {_short(text=self.job.command, width=budget)}  {tail}"

    def cancel(self) -> bool:
        """Cancel the running background command"""
        return cancel_background_job(job=self.job)

    def open(self) -> None:
        """Open the job output overlay when one is not already active"""
        shell = self.shell

        if shell is None or (
            self.overlay_task is not None and not self.overlay_task.done()
        ):
            return

        self.overlay_task = asyncio.create_task(self._show(shell=shell))

    async def _show(self, shell) -> None:
        """Run the job overlay together with its invalidation ticker"""
        ticker = asyncio.create_task(_overlay_ticker(shell=shell))

        try:
            await shell.run_overlay(overlay=BackgroundTaskOverlay(job=self.job))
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

    def __init__(self, job) -> None:
        """Initialize overlay scrolling and follow state"""
        super().__init__()
        self.job = job
        self.offset = 0
        self.page = 1
        self.follow = True
        self.total = 0

    def version(self):
        """Return the render version used to refresh live job output"""
        tick = 0

        if self.job.status == "running":
            # Overlay refresh tick in fifths of a second
            tick = int(time.monotonic() * 5)

        return (self.job.revision, self.offset, self.follow, tick)

    def _lines(self, width: int) -> list[Text]:
        """Build wrapped command and output lines for the current job snapshot"""
        from tools.runtime.background import snapshot_job_output

        # Inner output width in terminal cells
        inner = max(20, width - 6)
        lines = [Text("Command", style=f"bold {t(role='accent')}")]
        command = self.job.command

        for raw in command.splitlines() or [""]:
            while len(raw) > inner:
                lines.append(Text("  " + raw[:inner], style=t(role="fg_primary")))
                raw = raw[inner:]

            lines.append(Text("  " + raw, style=t(role="fg_primary")))

        lines.extend([Text(""), Text("Output", style=f"bold {t(role='warning')}")])
        output = snapshot_job_output(
            job=self.job,
            max_chars=50_000,
        )

        if not output:
            lines.append(Text("  " + tr(key="background.no_output"), style="dim"))
        else:
            for raw in output.rstrip().splitlines():
                if not raw:
                    lines.append(Text(""))
                    continue

                while len(raw) > inner:
                    lines.append(Text("  " + raw[:inner], style=t(role="dim_text")))
                    raw = raw[inner:]

                lines.append(Text("  " + raw, style=t(role="dim_text")))

        return lines

    def render(self, width: int):
        """Build the paginated background-job output panel"""
        budget = 20

        if self.shell is not None:
            budget = self.shell.overlay_budget()

        lines = self._lines(width=width)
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
        title = f" {glyph} Background · {self.job.id} "
        subtitle = f" {self.job.status} · {format_duration(seconds=_elapsed(job=self.job))} "
        return Panel(
            Group(*visible),
            title=title,
            title_align="left",
            subtitle=subtitle,
            subtitle_align="right",
            border_style=color,
            padding=(0, 1),
            width=width,
            height=max(3, budget),
        )

    def hint(self) -> str:
        """Return localized navigation and cancellation hints"""
        hint = tr(key="background.task_hint")

        if self.job.status == "running":
            hint += f" · {tr(key='background.cancel_hint')}"

        return hint

    def handle_key(self, key: str, event) -> bool:
        """Apply navigation, cancellation, and close keys to the overlay"""
        del event

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "c-x" and self.job.status == "running":
            cancel_background_job(job=self.job)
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
        loop.call_soon_threadsafe(action)
    else:
        action()


def attach_background_job(job) -> None:
    """Register and attach a background-job row when the job is still relevant"""
    view = BackgroundTaskView(job=job)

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
