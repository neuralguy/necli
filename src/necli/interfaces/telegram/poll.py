from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from typing import Any

try:
    from aiogram.types import InlineKeyboardMarkup
except ModuleNotFoundError as exc:
    if exc.name != "aiogram" and not (exc.name or "").startswith("aiogram."):
        raise
    InlineKeyboardMarkup = None

from necli.core.models.interaction import PollAnswer, PollRequest
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.constants import BUTTON_LABEL_LIMIT
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import clip, escape_html

_STEP_TIMEOUT = 300.0
_WAIT_MARGIN = 30.0
_CANCELLED = "(отменено)"
_SKIPPED = "(пропущено)"


@dataclass
class _PendingPoll:
    """Store one waiting poll step with its selection state"""

    future: asyncio.Future
    question: str
    step_info: str
    options: list[str]
    multiple: bool
    message_id: int | None = None
    checked: set[int] = field(default_factory=set)
    custom_task: asyncio.Task | None = None


class TelegramPollInteraction:
    """Own Telegram poll requests and their pending callback state"""

    def __init__(self, *, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization, diagnostics: DiagnosticSink) -> None:
        """Bind the Telegram services used by this interaction"""
        self._bridge = bridge
        self._state = state
        self._localization = localization
        self._diagnostics = diagnostics
        self._pending: dict[str, _PendingPoll] = {}
        self._sequence = itertools.count(1)
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def _poll_text(self, *, question: str, step_info: str, multiple: bool, checked_count: int) -> str:
        """Format one poll step message for Telegram"""
        header = f"📊 <b>{escape_html(value=question)}</b>"

        if step_info:
            header += f" <i>({escape_html(value=step_info)})</i>"

        if multiple:
            hint = self._localization.t(key="tgm.poll_multi")

            if checked_count:
                hint = f"{hint} · {self._localization.t(key='tgm.poll_selected', n=checked_count)}"
        else:
            hint = self._localization.t(key="tgm.poll_pick")

        return f"{header}\n<i>{hint}</i>"

    def _poll_keyboard(self, *, poll_id: str, options: list[str], multiple: bool, checked: set[int]) -> InlineKeyboardMarkup:
        """Build inline answer buttons for one poll step"""
        rows: list[list[tuple[str, str]]] = []

        for index, option in enumerate(options):
            label = clip(text=option, limit=BUTTON_LABEL_LIMIT)

            if multiple:
                if index in checked:
                    label = f"✅ {label}"
                else:
                    label = f"⬜ {label}"
            else:
                label = f"💬 {label}"

            rows.append([(label, f"poll:{poll_id}:opt:{index}")])

        service = [(self._localization.t(key="tgm.poll_custom"), f"poll:{poll_id}:custom")]

        if multiple:
            service.append((self._localization.t(key="tgm.poll_done"), f"poll:{poll_id}:done"))

        rows.append(service)
        rows.append([(self._localization.t(key="tgm.poll_cancel"), f"poll:{poll_id}:cancel")])
        return build_inline_keyboard(rows=rows)

    async def _note_final(self, *, pending: _PendingPoll, suffix_html: str) -> None:
        """Replace one finished poll message with its outcome and drop its buttons"""
        if pending.message_id is None:
            return

        await self._bridge.edit_message_text_by_id(
            message_id=pending.message_id,
            text=f"{self._poll_text(question=pending.question, step_info=pending.step_info, multiple=pending.multiple, checked_count=len(pending.checked))}\n\n{suffix_html}",
            reply_markup=None,
        )

    async def _cancel_custom(self, *, pending: _PendingPoll) -> None:
        """Stop and drain the input listener owned by this step"""
        task = pending.custom_task

        if task is not None:
            pending.custom_task = None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _settle(self, *, poll_id: str, pending: _PendingPoll, answer: str | list[str], callback_query: Any = None) -> None:
        """Resolve one waiting poll step and report its answer"""
        self._pending.pop(poll_id, None)

        if not pending.future.done():
            pending.future.set_result(answer)

        await self._cancel_custom(pending=pending)

        if callback_query is not None:
            await self._bridge.answer_callback(callback_query=callback_query)

        shown = answer

        if isinstance(answer, list):
            shown = ", ".join(answer)

        await self._note_final(pending=pending, suffix_html=self._localization.t(key="tgm.poll_answered", answer=escape_html(value=shown)))

    async def _run_step(self, *, question: str, options: list[str], step_info: str, multiple: bool) -> tuple[str | list[str], bool]:
        """Run one poll step on the current event loop"""
        poll_id = str(next(self._sequence))
        pending = _PendingPoll(
            future=asyncio.get_running_loop().create_future(),
            question=question,
            step_info=step_info,
            options=list(options),
            multiple=multiple,
        )
        self._pending[poll_id] = pending

        try:
            pending.message_id = await self._bridge.send_immediate(
                text=self._poll_text(question=question, step_info=step_info, multiple=multiple, checked_count=0),
                reply_markup=self._poll_keyboard(poll_id=poll_id, options=options, multiple=multiple, checked=set()),
            )

            if pending.message_id is None:
                self._pending.pop(poll_id, None)
                return _SKIPPED, True

            try:
                answer = await asyncio.wait_for(fut=pending.future, timeout=_STEP_TIMEOUT)
            except asyncio.TimeoutError:
                self._pending.pop(poll_id, None)
                await self._cancel_custom(pending=pending)
                await self._note_final(pending=pending, suffix_html=f"<i>{self._localization.t(key='tgm.poll_skipped')}</i>")
                return _SKIPPED, True

            return answer, False
        finally:
            if self._pending.get(poll_id) is pending:
                self._pending.pop(poll_id)

            await self._cancel_custom(pending=pending)

    async def poll(self, *, request: PollRequest) -> tuple[PollAnswer, ...]:
        """Collect answers for a canonical poll request"""
        if self._closed:
            raise RuntimeError("Telegram poll interaction is closed")

        task = asyncio.current_task()
        self._tasks.add(task)

        try:
            answers: list[PollAnswer] = []

            for index, step in enumerate(request.steps):
                step_info = f"{index + 1}/{len(request.steps)}" if len(request.steps) > 1 else ""
                answer, timed_out = await self._run_step(question=step.question, options=list(step.options), step_info=step_info, multiple=step.multiple)
                selections = tuple(answer) if isinstance(answer, list) else (answer,)
                answers.append(PollAnswer(question=step.question, selections=selections))

                if timed_out:
                    answers.extend(PollAnswer(question=remaining.question, selections=(_SKIPPED,)) for remaining in request.steps[index + 1 :])
                    break

            return tuple(answers)
        finally:
            self._tasks.discard(task)

    async def handle_callback(self, *, data: str, callback_query: Any) -> None:
        """Apply one Telegram poll button press"""
        parts = data.split(":")
        poll_id = parts[1]
        action = parts[2]
        pending = self._pending.get(poll_id)

        if pending is None:
            await self._bridge.answer_callback(callback_query=callback_query, text=self._localization.t(key="tgm.poll_stale"))
            return

        if action == "opt":
            index = int(parts[3])

            if pending.multiple:
                if index in pending.checked:
                    pending.checked.discard(index)
                else:
                    pending.checked.add(index)

                await self._bridge.answer_callback(callback_query=callback_query)
                await self._bridge.edit_message_text_by_id(
                    message_id=pending.message_id,
                    text=self._poll_text(question=pending.question, step_info=pending.step_info, multiple=True, checked_count=len(pending.checked)),
                    reply_markup=self._poll_keyboard(poll_id=poll_id, options=pending.options, multiple=True, checked=pending.checked),
                )
                return

            await self._settle(poll_id=poll_id, pending=pending, answer=pending.options[index], callback_query=callback_query)
            return

        if action == "custom":
            await self._bridge.answer_callback(callback_query=callback_query, text=self._localization.t(key="tgm.poll_type_answer"))

            if self._pending.get(poll_id) is not pending:
                return

            if pending.custom_task is not None:
                pending.custom_task.cancel()

            task = asyncio.create_task(coro=ask_value(hint_html=f"✏ <b>{escape_html(value=pending.question)}</b>", bridge=self._bridge, state=self._state, localization=self._localization))
            pending.custom_task = task

            try:
                raw = await task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise

                return
            finally:
                if pending.custom_task is task:
                    pending.custom_task = None

            if self._pending.get(poll_id) is not pending:
                return

            if not raw:
                return

            if not pending.multiple:
                await self._settle(poll_id=poll_id, pending=pending, answer=raw)
                return

            pending.options.append(raw)
            pending.checked.add(len(pending.options) - 1)
            await self._bridge.edit_message_text_by_id(
                message_id=pending.message_id,
                text=self._poll_text(question=pending.question, step_info=pending.step_info, multiple=True, checked_count=len(pending.checked)),
                reply_markup=self._poll_keyboard(poll_id=poll_id, options=pending.options, multiple=True, checked=pending.checked),
            )
            return

        if action == "done":
            answers = [pending.options[index] for index in sorted(pending.checked)] or [_SKIPPED]
            await self._settle(poll_id=poll_id, pending=pending, answer=answers, callback_query=callback_query)
            return

        if action == "cancel":
            answer: str | list[str] = _CANCELLED

            if pending.multiple:
                answer = [_CANCELLED]

            await self._settle(poll_id=poll_id, pending=pending, answer=answer, callback_query=callback_query)
            return

        await self._bridge.answer_callback(callback_query=callback_query)

    @property
    def has_pending(self) -> bool:
        """Report whether switching would interrupt a poll answer"""
        return bool(self._pending)

    async def close(self) -> None:
        """Cancel pending steps and poll tasks owned by this interaction"""
        self._closed = True

        for pending in self._pending.values():
            if not pending.future.done():
                pending.future.cancel()

        self._pending.clear()

        tasks = tuple(self._tasks)

        for task in tasks:
            task.cancel()

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for result in results:
                if isinstance(result, Exception):
                    self._diagnostics.record(level="error", event_name="telegram.poll.close_failed", message=str(result), values={})
