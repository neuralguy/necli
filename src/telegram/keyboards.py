"""Build Telegram inline and persistent reply keyboards

Constants:
    _REPLY_BUTTONS: Defines the reply keyboard layout and command mapping

Functions:
    build_inline_keyboard: Builds an inline keyboard from button rows
    back_row: Builds the standard back and close row
    _reply_labels: Returns localized labels for persistent reply buttons
    reply_aliases: Maps localized keyboard labels to bridge slash commands
    build_reply_keyboard: Builds the persistent Telegram reply keyboard
"""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from config.i18n import t as _

_REPLY_BUTTONS = (
    (("tgm.btn_new", "/new"),),
    (("tgm.btn_settings", "/settings"), ("tgm.btn_status", "/status")),
    (("tgm.btn_mode", "/mode"), ("tgm.btn_compress", "/compress")),
    (("tgm.btn_silent", "/silent"), ("tgm.btn_stop", "/stop")),
)


def build_inline_keyboard(rows: list):
    """Build an inline keyboard from button rows"""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def back_row(target: str = "menu:settings") -> list:
    """Build the standard back and close row"""
    return [
        (_(key="tgm.back"), target),
        (_(key="tgm.close"), "menu:close"),
    ]


def _reply_labels() -> dict[str, str]:
    """Return localized labels for persistent reply buttons"""
    return {button[0]: _(key=button[0]) for row in _REPLY_BUTTONS for button in row}


def reply_aliases() -> dict[str, str]:
    """Map localized keyboard labels to their bridge slash commands"""
    labels = _reply_labels()
    return {labels[key]: command for row in _REPLY_BUTTONS for key, command in row}


def build_reply_keyboard():
    """Build the persistent Telegram reply keyboard"""
    labels = _reply_labels()
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=labels[button[0]]) for button in row] for row in _REPLY_BUTTONS
        ],
        resize_keyboard=True,
        is_persistent=True,
    )
