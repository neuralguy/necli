"""Render and update Telegram cards for subagent runs

Objects:
    _SUBS_VIEW: Stores the active subagent run view

Classes:
    _SubsView: Manages one navigable subagent run card
        __init__: Initializes a view for one subagent tracker
        _buffers: Collects tracker buffers through its phase interface
        _phase_pos: Returns the selected subagent phase position
        _jump_phase: Moves selection to an adjacent phase
        _render: Renders the selected subagent state as Telegram HTML
        _keyboard: Builds navigation buttons for the card
        _revision: Returns state markers used to detect card changes
        _release: Clears this view from active navigation
        _setup: Creates and pins the initial card
        _poll: Refreshes the card until the tracker finishes
        _refresh: Edits the card when selected state changes
        navigate: Applies a navigation action and refreshes the card
        _finalize: Unpins the final card and sends the run summary

Functions:
    _buffer_response: Returns the latest non-empty subagent response
    _tool_log: Renders recent subagent tool events
    _on_subagent_run: Handles a newly started subagent run
    handle_callback: Handles navigation callbacks for the active card
    register_observer: Registers the subagent run observer
"""

from __future__ import annotations

import asyncio

from config.i18n import format_duration
from config.i18n import t as _
from telegram.bridge import get_bridge
from telegram.constants import VIEW_OUTPUT_BUDGET
from telegram.keyboards import build_inline_keyboard
from telegram.menu_state import spawn
from telegram.view_helpers import clip, escape_html, fit_head
from ui.agent.subagent_view import add_run_observer

_SUBS_VIEW: _SubsView | None = None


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

    def __init__(self, tracker) -> None:
        """Initialize a navigable view for one subagent tracker"""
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

        header = (
            f"🤖 <b>{_(key='tgm.sub_pinned')}</b> · {escape_html(value=tracker.name)} · {done}/{total}"
        )

        if failed:
            header += f" · ✗{failed}"

        phase_label = _("tgm.sub_phase_n", i=pos + 1, n=len(phases))
        agent_no = next(i + 1 for i, b in enumerate(buffers) if b.index == buffer.index)
        lines = [
            header,
            (
                f"{phase_label} · <b>{_('tgm.sub_agent_n', i=agent_no, n=total)}</b>: "
                f"{escape_html(value=buffer.label or f'Sub{buffer.index + 1}')}"
            ),
            (
                f"{_(f'tgm.sub_status_{buffer.status}')} · "
                f"{format_duration(seconds=buffer.elapsed)} · {buffer.total_tokens} tok"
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
                f"<pre>{escape_html(value=fit_head(text=response, budget=VIEW_OUTPUT_BUDGET - 600))}</pre>"
            )

        return "\n".join(lines)

    def _keyboard(self):
        """Build navigation buttons for the subagent card"""
        return build_inline_keyboard(
            rows=[
                [
                    (_("tgm.sub_prev_agent"), "subv:pa"),
                    (_("tgm.sub_next_agent"), "subv:na"),
                ],
                [
                    (_("tgm.sub_prev_phase"), "subv:pp"),
                    (_("tgm.sub_next_phase"), "subv:np"),
                ],
            ]
        )

    def _revision(self) -> tuple:
        """Return the state markers used to detect card changes"""
        return tuple(buffer.revision for buffer in self._buffers()), self.tracker.running

    def _release(self) -> None:
        """Clear this view from active navigation"""
        global _SUBS_VIEW

        if _SUBS_VIEW is self:
            _SUBS_VIEW = None

    async def _setup(self) -> None:
        """Create and pin the initial subagent card"""
        global _SUBS_VIEW
        bridge = get_bridge()

        if not bridge.is_running:
            return

        _SUBS_VIEW = self

        if bridge.is_silent_turn:
            spawn(coro=self._poll())
            return

        self.last_text = self._render()
        self.message_id = await bridge.send_immediate(
            text=self.last_text,
            reply_markup=self._keyboard(),
        )

        if self.message_id is not None:
            await bridge.pin_message_by_id(message_id=self.message_id)
            spawn(coro=self._poll())

    async def _poll(self) -> None:
        """Refresh the subagent card until the tracker finishes"""
        bridge = get_bridge()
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
        await get_bridge().edit_message_text_by_id(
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
        bridge = get_bridge()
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
                f"{glyph} <b>{_(title)}</b> · {escape_html(value=self.tracker.name)} · "
                f"{format_duration(seconds=self.tracker._total_elapsed())}"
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
                    f"  ✓ {escape_html(value=name)} · {format_duration(seconds=buffer.elapsed)}{suffix}"
                )

        bridge.send(text="\n".join(lines))


def _on_subagent_run(tracker) -> None:
    """Handle notifications for newly started subagent runs"""
    bridge = get_bridge()

    if not bridge.is_running:
        return

    view = _SubsView(tracker=tracker)
    spawn(coro=view._setup())


async def handle_callback(data: str, cb) -> None:
    """Handle navigation callbacks for the active subagent card"""
    view = _SUBS_VIEW

    if view is None:
        await get_bridge().answer_callback(
            callback_query=cb,
            text=_("tgm.sub_none"),
        )
        return

    await view.navigate(action=data.split(":", 1)[1])


def register_observer() -> None:
    """Register the subagent run observer"""
    add_run_observer(callback=_on_subagent_run)
