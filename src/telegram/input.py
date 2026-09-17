"""Handle Telegram text input and multi-step menu input sequences

Functions:
    ask_value: Wait for one user value or cancel the pending input
    text_listener: Delivers ordinary text to pending menu input
    input_sequence: Collects several values in sequence
"""

from __future__ import annotations

import asyncio

from config.i18n import t as _
from telegram.bridge import get_bridge
from telegram.menu_state import MENU, PendingInput


async def ask_value(hint_html: str) -> str | None:
    """Wait for user text and cancel when a command or reply button arrives"""
    bridge = get_bridge()
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    pending = PendingInput(future=future)
    MENU.pending = pending

    try:
        pending.hint_message_id = await bridge.send_immediate(
            text=f"{hint_html}\n<i>{_(key='tgm.waiting_value')}</i>"
        )

        try:
            return await asyncio.wait_for(fut=future, timeout=600.0)
        except asyncio.TimeoutError:
            bridge.send(text=f"<i>{_(key='tgm.cancel_input')}</i>")
            return None
    finally:
        if MENU.pending is pending:
            MENU.pending = None


async def text_listener(text: str) -> bool:
    """Route commands onward and deliver ordinary text to pending menu input"""
    pending = MENU.pending

    if text.startswith("/"):
        if pending is not None and not pending.future.done():
            pending.future.set_result(None)

            if pending.hint_message_id is not None:
                await get_bridge().edit_message_text_by_id(
                    message_id=pending.hint_message_id,
                    text=f"<i>{_(key='tgm.cancel_input')}</i>",
                )

        return False

    if pending is None or pending.future.done():
        return False

    pending.future.set_result(text.strip())
    return True


async def input_sequence(prompts: list[str]) -> list[str] | None:
    """Collect several values in sequence and return None when any step is canceled"""
    answers: list[str] = []

    for prompt in prompts:
        raw = await ask_value(hint_html=prompt)

        if raw is None:
            return None

        answers.append(raw.strip())

    return answers
