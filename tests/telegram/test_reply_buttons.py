from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram import Bot
from aiogram.types import Message

from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.keyboards import build_control_keyboard, build_reply_keyboard, control_aliases, reply_aliases


async def test_reply_buttons_ignore_case_without_lowercasing_chat_input(*, monkeypatch):
    """Dispatch reply actions in either case while preserving unrelated text"""
    monkeypatch.setattr(target=Bot, name="get_me", value=AsyncMock(return_value=SimpleNamespace(id=123, username="test")))
    monkeypatch.setattr(target=Bot, name="delete_webhook", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="_run_polling", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="_run_sender", value=AsyncMock())
    labels = {"tgm.btn_new": "💬 новый чат", "tgm.btn_screen": "📸 скрин"}
    localization = SimpleNamespace(t=lambda *, key: labels.get(key, key))
    bridge = TelegramBridge(services=MagicMock(), localization=localization, diagnostics=MagicMock())
    started, _ = await bridge.start(token="123:token", chat_id=7)
    assert started

    async def deliver(*, text):
        """Pass one text message to the registered Telegram message handler"""
        message = Message.model_validate(obj={
            "message_id": 1, "date": 1, "chat": {"id": 7, "type": "private"}, "text": text,
        })
        await bridge._dp.message.handlers[0].callback(message=message)
        return message

    try:
        bridge.register_button_aliases(aliases=reply_aliases(localization=localization))
        bridge.register_button_aliases(aliases=control_aliases(localization=localization))
        main = build_reply_keyboard(localization=localization)
        control = build_control_keyboard(localization=localization)

        for markup, command, expected in ((main, "/new", "Новый чат"), (control, "/screen", "Скрин")):
            handler = AsyncMock()
            bridge.register_command(cmd=command, handler=handler)
            label = markup.keyboard[0][0].text
            assert label.split(maxsplit=1)[1] == expected

            for text in (label, label.lower(), label.upper()):
                message = await deliver(text=text)
                handler.assert_awaited_once_with("", message)
                handler.reset_mock()

        assert bridge.incoming_queue.empty()
        await deliver(text="Mixed Case")
        assert bridge.incoming_queue.get_nowait().text == "Mixed Case"
    finally:
        await bridge.stop()
