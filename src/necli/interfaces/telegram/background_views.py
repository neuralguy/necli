from __future__ import annotations

import asyncio
import time

from necli.core.models.background import BackgroundJobSnapshot
from necli.core.ports.background import BackgroundProcessControl
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import VIEW_OUTPUT_BUDGET
from necli.interfaces.telegram.view_helpers import clip, escape_html, fit_head


class TelegramBackgroundViews:
    """Own Telegram cards and refresh tasks for background processes"""

    def __init__(
        self,
        *,
        bridge: TelegramBridge,
        localization: Localization,
        processes: BackgroundProcessControl,
        diagnostics: DiagnosticSink,
    ) -> None:
        """Initialize injected dependencies and empty instance-owned state"""
        self.bridge = bridge
        self.localization = localization
        self.processes = processes
        self.diagnostics = diagnostics
        self._views: dict[str, dict] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    async def close(self) -> None:
        """Cancel and await this instance's refresh tasks"""
        self._closed = True
        tasks = tuple(self._tasks)

        for task in tasks:
            task.cancel()

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for result in results:
                if isinstance(result, Exception):
                    self.diagnostics.record(
                        level="ERROR",
                        event_name="telegram_background_view",
                        message=str(result),
                        values={},
                    )

    def _on_event(self, snapshot: BackgroundJobSnapshot, event: str) -> None:
        """Handle lifecycle snapshots for a managed background process"""
        if not self.bridge.is_running:
            return

        view = self._views.get(snapshot.id)

        if view is None:
            view = {"snapshot": snapshot, "message_id": None, "last_text": ""}
            self._views[snapshot.id] = view

        view["snapshot"] = snapshot

        if event == "started":
            task = self.bridge.schedule_coro(coro=self._setup(job_id=snapshot.id))
            if isinstance(task, asyncio.Task):
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            return

        if event == "finished":
            task = self.bridge.schedule_coro(coro=self._finalize(job_id=snapshot.id))
            if isinstance(task, asyncio.Task):
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    def _render(self, *, snapshot: BackgroundJobSnapshot) -> str:
        """Render a background process snapshot as Telegram HTML"""
        labels = {
            "running": "job_running",
            "done": "job_done",
            "error": "job_error",
            "timeout": "job_timeout",
            "cancelled": "job_cancelled",
        }
        label = self.localization.t(key=f"tgm.{labels.get(snapshot.status, snapshot.status)}")
        end = snapshot.finished_at or time.monotonic()
        elapsed = max(0.0, end - snapshot.started_at)
        glyph = "✓"

        if snapshot.status in ("error", "timeout"):
            glyph = "✗"
        elif snapshot.status == "cancelled":
            glyph = "■"
        elif snapshot.status == "running":
            glyph = "⏳"

        lines = [
            f"<b>{self.localization.t(key='tgm.bg_started')}</b> · <code>{escape_html(value=snapshot.id)}</code>",
            f"<pre>${escape_html(value=clip(text=snapshot.command, limit=400))}</pre>",
            f"{glyph} {label} · {self.localization.format_duration(seconds=elapsed)}",
        ]
        output = self.processes.snapshot_job_output(
            job_id=snapshot.id, max_chars=VIEW_OUTPUT_BUDGET
        )

        if output.strip() and output.strip() != "(no output)":
            lines.append(
                f"<pre>{escape_html(value=fit_head(text=output, budget=VIEW_OUTPUT_BUDGET, localization=self.localization))}</pre>"
            )

        if snapshot.status == "running":
            lines.append(f"<i>{self.localization.t(key='tgm.bg_pinned')}</i>")

        return "\n".join(lines)

    async def _setup(self, *, job_id: str) -> None:
        """Create and pin the initial background process card"""
        snapshot = self.processes.snapshot(job_id=job_id)

        if snapshot is None or not self.bridge.is_running or self.bridge.is_silent_turn:
            return

        view = self._views[job_id]
        view["last_text"] = self._render(snapshot=snapshot)
        view["message_id"] = await self.bridge.send_immediate(text=view["last_text"])

        if view["message_id"] is not None:
            await self.bridge.pin_message_by_id(message_id=view["message_id"])
            task = asyncio.create_task(coro=self._poll(job_id=job_id))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _poll(self, *, job_id: str) -> None:
        """Refresh a background card while its process is running"""
        while self.bridge.is_running:
            snapshot = self.processes.snapshot(job_id=job_id)

            if snapshot is None or snapshot.status != "running":
                return

            await asyncio.sleep(delay=1.2)
            view = self._views.get(job_id)

            if view is None:
                return

            text = self._render(snapshot=self.processes.snapshot(job_id=job_id) or snapshot)

            if text != view["last_text"] and view["message_id"] is not None:
                view["last_text"] = text
                await self.bridge.edit_message_text_by_id(
                    message_id=view["message_id"], text=text, reply_markup=None
                )

    async def _finalize(self, *, job_id: str) -> None:
        """Update and summarize a completed background process"""
        view = self._views.pop(job_id, None)
        snapshot = self.processes.snapshot(job_id=job_id)

        if view is None or snapshot is None:
            return

        message_id = view["message_id"]

        if message_id is not None:
            await self.bridge.edit_message_text_by_id(
                message_id=message_id, text=self._render(snapshot=snapshot), reply_markup=None
            )
            await self.bridge.unpin_message_by_id(message_id=message_id)

        if not self.bridge.is_running:
            return

        title = "tgm.bg_finished_ok" if snapshot.status == "done" else "tgm.bg_finished_fail"
        output = self.processes.snapshot_job_output(job_id=job_id, max_chars=VIEW_OUTPUT_BUDGET)
        end = snapshot.finished_at or time.monotonic()
        elapsed = max(0.0, end - snapshot.started_at)
        self.bridge.send(
            text=f"<b>{self.localization.t(key=title)}</b> · <code>{escape_html(value=job_id)}</code> · {self.localization.t(key='tgm.exit_code', code=snapshot.exit_code)} · {self.localization.format_duration(seconds=elapsed)}\n<pre>${escape_html(value=clip(text=snapshot.command, limit=300))}</pre>\n<pre>{escape_html(value=fit_head(text=output, budget=VIEW_OUTPUT_BUDGET, localization=self.localization))}</pre>"
        )
