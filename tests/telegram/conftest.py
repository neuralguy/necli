from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def optional_aiogram_keyboard(monkeypatch):
    """Permit unit tests to inspect Telegram menu payloads without aiogram."""
    import necli.interfaces.telegram.keyboards as keyboards

    if keyboards.InlineKeyboardMarkup is not None:
        return

    def marker(**fields):
        return SimpleNamespace(**fields)

    for field in (
        "InlineKeyboardButton",
        "InlineKeyboardMarkup",
        "KeyboardButton",
        "ReplyKeyboardMarkup",
    ):
        monkeypatch.setattr(keyboards, field, marker)
