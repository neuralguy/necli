from __future__ import annotations

import asyncio
import secrets
from enum import Enum

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.menu_state import PendingInput, TelegramMenuState


class InputAction(str, Enum):
    """Distinguish stepping back from text input and cancellation"""

    BACK = "back"


async def ask_value(
    hint_html: str,
    *,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
    inline: bool = False,
    optional: bool = False,
    choices: dict[str, str] | None = None,
    back_value: InputAction | None = None,
    secret: bool = False,
) -> str | None:
    """Wait for text or an inline choice until the input is answered or canceled"""
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    pending = PendingInput(future=future, accepts_text=choices is None, secret=secret)
    previous = state.pending

    if previous is not None and not previous.future.done():
        previous.future.set_result(None)

    state.pending = pending

    try:
        text = hint_html

        if pending.accepts_text:
            text += f"\n\n<i>{localization.t(key='tgm.waiting_value')}</i>"

        if inline or choices is not None:
            prefix = f"cfginput:{secrets.token_hex(8)}"
            rows = []

            if choices is not None:
                for index, (value, label) in enumerate(choices.items()):
                    callback = f"{prefix}:{index}"
                    pending.callbacks[callback] = value
                    rows.append([(label, callback)])

            back = f"{prefix}:back"
            pending.callbacks[back] = back_value
            row = [(localization.t(key="tgm.back"), back)]

            if optional:
                skip = f"{prefix}:skip"
                pending.callbacks[skip] = ""
                row.append((f"↪ {localization.t(key='tgm.settings_skip')}", skip))

            rows.append(row)
            pending.hint_message_id = await bridge.send_immediate(text=text, reply_markup=build_inline_keyboard(rows=rows))
        else:
            pending.hint_message_id = await bridge.send_immediate(text=text)

        if pending.hint_message_id is None:
            return None

        try:
            return await asyncio.wait_for(fut=future, timeout=600.0)
        except asyncio.TimeoutError:
            bridge.send(text=f"<i>{localization.t(key='tgm.cancel_input')}</i>", bypass_silent=True)
            return None
    finally:
        if state.pending is pending:
            state.pending = None


async def text_listener(
    text: str,
    *,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
    menu_button: bool = False,
    message_id: int | None = None,
) -> bool:
    """Route commands onward and deliver ordinary text to pending menu input"""
    pending = state.pending

    if menu_button or text.startswith("/"):
        if pending is not None and not pending.future.done():
            pending.future.set_result(None)

            if pending.hint_message_id is not None:
                state.spawn(coro=bridge.edit_message_text_by_id(
                    message_id=pending.hint_message_id,
                    text=f"<i>{localization.t(key='tgm.cancel_input')}</i>",
                ))

        return False

    if pending is None or pending.future.done():
        return False

    if pending.accepts_text:
        pending.future.set_result(text.strip())

        if pending.secret and message_id is not None:
            state.spawn(coro=bridge.delete_message(message_id=message_id))

    return True


async def input_sequence(
    prompts: list[str],
    *,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> list[str] | None:
    """Collect several values in sequence and return None when any step is canceled"""
    answers: list[str] = []

    for prompt in prompts:
        raw = await ask_value(
            hint_html=prompt,
            bridge=bridge,
            state=state,
            localization=localization,
        )

        if raw is None:
            return None

        answers.append(raw.strip())

    return answers
