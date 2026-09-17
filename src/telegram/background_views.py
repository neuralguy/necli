"""Render and update Telegram cards for background shell jobs

Objects:
    _BG_VIEWS: Maps background job identifiers to their active card views

Classes:
    _BgJobView: Manages one background job Telegram card
        __init__: Initializes a view for one background job
        _setup: Creates and pins the initial background job card
        _poll: Refreshes the background card while its job is running
        _finalize: Updates, unpins, and summarizes the completed background job

Functions:
    _job_glyph: Returns the status glyph used in a background job card
    _job_elapsed: Returns elapsed seconds for a background job
    _render_bg_card: Renders the current state of a background job as Telegram HTML
    _on_bg_event: Handles background job events emitted by the runtime
    register_observer: Registers the background job observer
"""

from __future__ import annotations

import asyncio
import time

from config.i18n import format_duration
from config.i18n import t as _
from telegram.bridge import get_bridge
from telegram.constants import VIEW_OUTPUT_BUDGET
from telegram.menu_state import spawn
from telegram.view_helpers import clip, escape_html, fit_head
from tools.runtime.background import add_job_observer, snapshot_job_output

_BG_VIEWS: dict[str, _BgJobView] = {}


def _job_glyph(status: str) -> str:
    """Return the status glyph used in a background job card"""

    if status == "done":
        return "✓"

    if status in ("error", "timeout"):
        return "✗"

    if status == "cancelled":
        return "■"

    return "⏳"


def _job_elapsed(job) -> float:
    """Return elapsed seconds for a background job"""
    end = job.finished_at or time.monotonic()
    return max(0.0, end - job.started_at)


def _render_bg_card(job) -> str:
    """Render the current state of a background job as Telegram HTML"""
    status = job.status
    status_label = {
        "running": _(key="tgm.job_running"),
        "done": _(key="tgm.job_done"),
        "error": _(key="tgm.job_error"),
        "timeout": _(key="tgm.job_timeout"),
        "cancelled": _(key="tgm.job_cancelled"),
    }.get(status, status)
    lines = [
        f"<b>{_(key='tgm.bg_started')}</b> · <code>{escape_html(value=job.id)}</code>",
        f"<pre>${escape_html(value=clip(text=job.command, limit=400))}</pre>",
        (
            f"{_job_glyph(status=status)} {status_label} · "
            f"{format_duration(seconds=_job_elapsed(job=job))}"
        ),
    ]
    output = snapshot_job_output(
        job=job,
        max_chars=VIEW_OUTPUT_BUDGET,
    )
    normalized_output = output.strip()

    if normalized_output and normalized_output != "(no output)":
        lines.append(f"<pre>{escape_html(value=fit_head(text=output))}</pre>")

    if status == "running":
        lines.append(f"<i>{_(key='tgm.bg_pinned')}</i>")

    return "\n".join(lines)


class _BgJobView:
    """Manage one background job Telegram card"""

    def __init__(self, job) -> None:
        """Initialize a view for one background job"""
        self.job = job
        self.message_id: int | None = None
        self.last_text = ""

    async def _setup(self) -> None:
        """Create and pin the initial background job card"""
        bridge = get_bridge()

        if not bridge.is_running:
            return

        if bridge.is_silent_turn:
            return

        self.last_text = _render_bg_card(job=self.job)
        self.message_id = await bridge.send_immediate(text=self.last_text)

        if self.message_id is not None:
            await bridge.pin_message_by_id(message_id=self.message_id)
            spawn(coro=self._poll())

    async def _poll(self) -> None:
        """Refresh the background card while its job is running"""
        bridge = get_bridge()

        while self.job.status == "running":
            await asyncio.sleep(delay=1.2)

            if not bridge.is_running:
                return

            text = _render_bg_card(job=self.job)

            if text != self.last_text and self.message_id is not None:
                self.last_text = text
                await bridge.edit_message_text_by_id(
                    message_id=self.message_id,
                    text=text,
                    reply_markup=None,
                )

    async def _finalize(self) -> None:
        """Update, unpin, and summarize the completed background job"""
        bridge = get_bridge()

        if self.message_id is not None:
            await bridge.edit_message_text_by_id(
                message_id=self.message_id,
                text=_render_bg_card(job=self.job),
                reply_markup=None,
            )
            await bridge.unpin_message_by_id(message_id=self.message_id)

        if not bridge.is_running:
            return

        if self.job.status == "done":
            title = "tgm.bg_finished_ok"
        else:
            title = "tgm.bg_finished_fail"

        output = snapshot_job_output(
            job=self.job,
            max_chars=VIEW_OUTPUT_BUDGET,
        )
        parts = [
            (
                f"{_job_glyph(status=self.job.status)} <b>{_(key=title)}</b>"
                f" · <code>{escape_html(value=self.job.id)}</code>"
                f" · {_(key='tgm.exit_code', code=self.job.exit_code)}"
                f" · {format_duration(seconds=_job_elapsed(job=self.job))}"
            ),
            f"<pre>${escape_html(value=clip(text=self.job.command, limit=300))}</pre>",
        ]

        if output.strip():
            parts.append(f"<pre>{escape_html(value=fit_head(text=output))}</pre>")

        bridge.send(text="\n".join(parts))


def _on_bg_event(job, event: str) -> None:
    """Handle background job events emitted by the runtime"""
    bridge = get_bridge()

    if not bridge.is_running:
        return

    view = _BG_VIEWS.get(job.id)

    if view is None:
        view = _BgJobView(job=job)
        _BG_VIEWS[job.id] = view

    if event == "started":
        bridge.schedule_coro(coro=view._setup())
        return

    if event == "finished":
        bridge.schedule_coro(coro=view._finalize())
        _BG_VIEWS.pop(job.id, None)


def register_observer() -> None:
    """Register the background job observer"""
    add_job_observer(callback=_on_bg_event)
