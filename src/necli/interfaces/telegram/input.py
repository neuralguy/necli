from __future__ import annotations

import asyncio

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.menu_state import PendingInput, TelegramMenuState


async def ask_value(
    hint_html: str,
    *,
    bridge: TelegramBridge,
    state: TelegramMenuState,
    localization: Localization,
) -> str | None:
    """Wait for user text and cancel when a command or reply button arrives"""
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    pending = PendingInput(future=future)
    previous = state.pending

    if previous is not None and not previous.future.done():
        previous.future.set_result(None)

    state.pending = pending

    try:
        pending.hint_message_id = await bridge.send_immediate(
            text=f"{hint_html}\n<i>{localization.t(key='tgm.waiting_value')}</i>"
        )

        try:
            return await asyncio.wait_for(fut=future, timeout=600.0)
        except asyncio.TimeoutError:
            bridge.send(text=f"<i>{localization.t(key='tgm.cancel_input')}</i>")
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
) -> bool:
    """Route commands onward and deliver ordinary text to pending menu input"""
    pending = state.pending

    if text.startswith("/"):
        if pending is not None and not pending.future.done():
            pending.future.set_result(None)

            if pending.hint_message_id is not None:
                await bridge.edit_message_text_by_id(
                    message_id=pending.hint_message_id,
                    text=f"<i>{localization.t(key='tgm.cancel_input')}</i>",
                )

        return False

    if pending is None or pending.future.done():
        return False

    pending.future.set_result(text.strip())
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
