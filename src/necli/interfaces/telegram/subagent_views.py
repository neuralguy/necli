from __future__ import annotations

import asyncio

from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import VIEW_OUTPUT_BUDGET
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.view_helpers import clip, escape_html, fit_head


def _buffer_response(buffer) -> str:
    """Return the latest non-empty response for a subagent buffer"""

    if buffer.streaming_text.strip():
        return buffer.streaming_text

    for text in reversed(buffer.response_history.values()):
        if text.strip():
            return text

    return ""


def _tool_log(buffer, limit: int = 6) -> list[str]:
    """Render recent tool events for a subagent buffer"""
    lines = []

    for event in buffer.tool_events[-limit:]:
        mark = {"done": "✓", "error": "✗"}.get(event.status, "⏳")
        lines.append(
            f"{mark} {escape_html(value=event.emoji)} {escape_html(value=clip(text=event.command, limit=60))}"
        )

    return lines


class _SubsView:
    """Manage one navigable subagent run Telegram card"""

    def __init__(self, *, owner: TelegramSubagentViews, tracker) -> None:
        """Initialize a navigable view for one subagent tracker"""
        self.owner = owner
        self.tracker = tracker
        self.message_id: int | None = None
        self.agent_index = 0
        self.last_text = ""
        self.finalized = False

    def _buffers(self) -> list:
        """Collect tracker buffers through its phase interface"""
        buffers = []

        for phase in self.tracker.phase_names():
            buffers.extend(self.tracker.phase_buffers(phase=phase))

        return buffers

    def _phase_pos(self) -> int:
        """Return the phase position for the selected subagent"""
        phases = self.tracker.phase_names()
        buffers = self._buffers()

        if self.agent_index >= len(buffers):
            return len(phases) - 1

        phase = buffers[self.agent_index].phase

        if not phase:
            phase = phases[0]

        if phase in phases:
            return phases.index(phase)

        return 0

    def _jump_phase(self, offset: int) -> None:
        """Move the selected subagent to an adjacent phase"""
        phases = self.tracker.phase_names()
        pos = max(0, min(len(phases) - 1, self._phase_pos() + offset))
        target_phase = phases[pos]
        phase_buffers = self.tracker.phase_buffers(phase=target_phase)

        if phase_buffers:
            first = phase_buffers[0].index
            buffers = self._buffers()
            matching_buffer = next(buffer for buffer in buffers if buffer.index == first)
            self.agent_index = buffers.index(matching_buffer)

    def _render(self) -> str:
        """Render the selected subagent state as Telegram HTML"""
        tracker = self.tracker
        buffers = self._buffers()
        total = len(buffers)
        done = sum(1 for b in buffers if b.status in ("done", "error"))
        failed = sum(1 for b in buffers if b.status == "error")
        phases = tracker.phase_names()
        pos = self._phase_pos()
        agent_index = max(0, min(self.agent_index, total - 1))
        self.agent_index = agent_index
        buffer = buffers[agent_index]

        header = f"🤖 <b>{self.owner.localization.t(key='tgm.sub_pinned')}</b> · {escape_html(value=tracker.name)} · {done}/{total}"

        if failed:
            header += f" · ✗{failed}"

        phase_label = self.owner.localization.t(key="tgm.sub_phase_n", i=pos + 1, n=len(phases))
        agent_no = next(i + 1 for i, b in enumerate(buffers) if b.index == buffer.index)
        lines = [
            header,
            (
                f"{phase_label} · <b>{self.owner.localization.t(key='tgm.sub_agent_n', i=agent_no, n=total)}</b>: "
                f"{escape_html(value=buffer.label or f'Sub{buffer.index + 1}')}"
            ),
            (
                f"{self.owner.localization.t(key=f'tgm.sub_status_{buffer.status}')} · "
                f"{self.owner.localization.format_duration(seconds=buffer.elapsed)} · {buffer.total_tokens} tok"
            ),
        ]

        if buffer.prompt:
            lines.append(
                f"<blockquote>{escape_html(value=clip(text=buffer.prompt, limit=300))}</blockquote>"
            )

        log = _tool_log(buffer=buffer)

        if log:
            lines.append("<i>" + "<br>".join(log) + "</i>")

        if buffer.error:
            lines.append(f"✗ <b>{escape_html(value=clip(text=buffer.error, limit=300))}</b>")

        response = _buffer_response(buffer=buffer)

        if response.strip():
            lines.append(
                f"<pre>{escape_html(value=fit_head(text=response, budget=VIEW_OUTPUT_BUDGET - 600, localization=self.owner.localization))}</pre>"
            )

        return "\n".join(lines)

    def _keyboard(self):
        """Build navigation buttons for the subagent card"""
        return build_inline_keyboard(
            rows=[
                [
                    (self.owner.localization.t(key="tgm.sub_prev_agent"), "subv:pa"),
                    (self.owner.localization.t(key="tgm.sub_next_agent"), "subv:na"),
                ],
                [
                    (self.owner.localization.t(key="tgm.sub_prev_phase"), "subv:pp"),
                    (self.owner.localization.t(key="tgm.sub_next_phase"), "subv:np"),
                ],
            ]
        )

    def _revision(self) -> tuple:
        """Return the state markers used to detect card changes"""
        return tuple(buffer.revision for buffer in self._buffers()), self.tracker.running

    def _release(self) -> None:
        """Clear this view from active navigation"""
        self.owner._view = None

    async def _setup(self) -> None:
        """Create and pin the initial subagent card"""
        bridge = self.owner.bridge

        if not bridge.is_running:
            return

        if bridge.is_silent_turn:
            self.owner._spawn(coro=self._poll())
            return

        self.last_text = self._render()
        self.message_id = await bridge.send_immediate(
            text=self.last_text,
            reply_markup=self._keyboard(),
        )

        if self.message_id is not None:
            await bridge.pin_message_by_id(message_id=self.message_id)
            self.owner._spawn(coro=self._poll())

    async def _poll(self) -> None:
        """Refresh the subagent card until the tracker finishes"""
        bridge = self.owner.bridge
        seen = self._revision()

        while self.tracker.running:
            await asyncio.sleep(delay=1.2)

            if not bridge.is_running:
                self._release()
                return

            current = self._revision()

            if current != seen:
                seen = current
                await self._refresh()

        await self._finalize()

    async def _refresh(self) -> None:
        """Edit the card when the selected subagent state changes"""

        if self.message_id is None:
            return

        text = self._render()

        if text == self.last_text:
            return

        self.last_text = text
        await self.owner.bridge.edit_message_text_by_id(
            message_id=self.message_id,
            text=text,
            reply_markup=self._keyboard(),
        )

    async def navigate(self, action: str) -> None:
        """Apply a navigation action and refresh the card"""

        if action == "pa":
            self.agent_index = max(0, self.agent_index - 1)
        elif action == "na":
            self.agent_index = min(len(self._buffers()) - 1, self.agent_index + 1)
        elif action == "pp":
            self._jump_phase(offset=-1)
        elif action == "np":
            self._jump_phase(offset=1)

        await self._refresh()

    async def _finalize(self) -> None:
        """Unpin the final card and send the subagent summary"""

        if self.finalized:
            return

        self.finalized = True
        bridge = self.owner.bridge
        buffers = self._buffers()
        failed = any(buffer.status == "error" for buffer in buffers)

        if failed:
            title = "tgm.sub_finished_fail"
            glyph = "❌"
        else:
            title = "tgm.sub_finished_ok"
            glyph = "✅"

        if self.message_id is not None:
            await bridge.edit_message_text_by_id(
                message_id=self.message_id,
                text=self._render(),
                reply_markup=self._keyboard(),
            )
            await bridge.unpin_message_by_id(message_id=self.message_id)

        self._release()

        if not bridge.is_running:
            return

        lines = [
            (
                f"{glyph} <b>{self.owner.localization.t(key=title)}</b> · {escape_html(value=self.tracker.name)} · "
                f"{self.owner.localization.format_duration(seconds=self.tracker._total_elapsed())}"
            )
        ]

        for buffer in buffers:
            name = buffer.label or f"Sub{buffer.index + 1}"

            if buffer.status == "error":
                lines.append(
                    f"  ✗ <b>{escape_html(value=name)}</b>: "
                    f"{escape_html(value=clip(text=buffer.error, limit=200))}"
                )
            else:
                preview = clip(
                    text=_buffer_response(buffer=buffer),
                    limit=160,
                )
                suffix = ""

                if preview:
                    suffix = f" — <i>{escape_html(value=preview)}</i>"
                lines.append(
                    f"  ✓ {escape_html(value=name)} · {self.owner.localization.format_duration(seconds=buffer.elapsed)}{suffix}"
                )

        bridge.send(text="\n".join(lines))


class TelegramSubagentViews:
    """Own navigation and refresh tasks for Telegram subagent cards"""

    def __init__(
        self, *, bridge: TelegramBridge, localization: Localization, diagnostics: DiagnosticSink
    ) -> None:
        """Initialize injected dependencies and empty instance-owned state"""
        self.bridge = bridge
        self.localization = localization
        self.diagnostics = diagnostics
        self._view: _SubsView | None = None
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def _spawn(self, *, coro) -> asyncio.Task:
        """Schedule and retain a task owned by this view instance"""
        if self._closed:
            coro.close()
            raise RuntimeError("Telegram subagent views are closed")

        task = asyncio.create_task(coro=coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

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
                        event_name="telegram_subagent_view",
                        message=str(result),
                        values={},
                    )

    def on_subagent_run(self, *, tracker) -> None:
        """Handle a newly started subagent run"""
        if not self.bridge.is_running:
            return

        self._view = _SubsView(owner=self, tracker=tracker)
        self._spawn(coro=self._view._setup())

    async def handle_callback(self, *, data: str, callback_query) -> None:
        """Handle navigation callbacks for this instance's active card"""
        if self._view is None:
            await self.bridge.answer_callback(
                callback_query=callback_query, text=self.localization.t(key="tgm.sub_none")
            )
            return

        await self._view.navigate(action=data.split(":", 1)[1])
