from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram import Bot
from aiogram.types import Message

from necli.interfaces.cli.commands import command_dispatch
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import register_tg_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState


@pytest.mark.parametrize("choice", ["confirm", "cancel"])
async def test_telegram_compression_requires_one_current_confirmation(monkeypatch, choice):
    """Queue compression once on confirmation and never on cancellation or expiry"""
    send = AsyncMock(side_effect=[SimpleNamespace(message_id=40), SimpleNamespace(message_id=41)])
    edit = AsyncMock()
    monkeypatch.setattr(target=Bot, name="get_me", value=AsyncMock(return_value=SimpleNamespace(id=123, username="test")))
    monkeypatch.setattr(target=Bot, name="delete_webhook", value=AsyncMock())
    monkeypatch.setattr(target=Bot, name="send_message", value=send)
    monkeypatch.setattr(target=Bot, name="edit_message_text", value=edit)
    monkeypatch.setattr(target=TelegramBridge, name="_run_polling", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="_run_sender", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="set_bot_commands_sync", value=Mock())
    services = SimpleNamespace(settings=SimpleNamespace(get=lambda **kwargs: kwargs.get("default")))
    localization = Localization(settings=SimpleNamespace(get=lambda **kwargs: "ru"))
    diagnostics = Mock()
    bridge = TelegramBridge(services=services, localization=localization, diagnostics=diagnostics)
    started, _ = await bridge.start(token="123:token", chat_id=7)
    assert started

    try:
        register_tg_menu(
            bridge=bridge, state=TelegramMenuState(diagnostics=diagnostics), services=services,
            localization=localization, subagent_views=Mock(), poll=Mock(), remote=None,
            user_prompts=Mock(), diagnostics=diagnostics,
        )

        for message_id, text in ((1, "/compress"), (2, localization.t(key="tgm.btn_compress"))):
            message = Message.model_validate(obj={
                "message_id": message_id, "date": 1, "chat": {"id": 7, "type": "private"}, "text": text,
            })
            await bridge._dp.message.handlers[0].callback(message=message)

        assert bridge.incoming_queue.empty()
        buttons = send.await_args.kwargs["reply_markup"].inline_keyboard[0]
        assert [button.callback_data for button in buttons] == ["compress:confirm", "compress:cancel"]
        callback = bridge._dp.callback_query.handlers[0].callback
        click = SimpleNamespace(data=f"compress:{choice}", message=SimpleNamespace(message_id=40), answer=AsyncMock())
        await callback(cb=click)
        click.answer.assert_awaited_once()
        assert click.answer.await_args.kwargs["show_alert"] is True
        assert bridge.incoming_queue.empty()
        edit.assert_not_awaited()

        click.message.message_id = 41
        await callback(cb=click)
        edited = edit.await_args.kwargs
        assert edited["message_id"] == 41
        assert edited["reply_markup"] is None

        if choice == "confirm":
            assert bridge.incoming_queue.get_nowait().text == "__tg_action__:compress:41"

        await callback(cb=click)
        assert edit.await_count == 1
        assert bridge.incoming_queue.empty()
    finally:
        await bridge.stop()


async def test_terminal_bridge_reports_compression_failure_once(monkeypatch):
    """Show the localized failure message without adding a second prefix"""
    compress = AsyncMock(return_value=None)
    monkeypatch.setattr(target=command_dispatch, name="_handle_compress", value=compress)
    localization = Localization(settings=SimpleNamespace(get=lambda **kwargs: "ru"))
    bridge = SimpleNamespace(is_running=True, localization=localization, replace_message_text=AsyncMock())
    state = SimpleNamespace(telegram_bridge=bridge)

    await command_dispatch._apply_tg_action(state=state, action="compress:41")

    compress.assert_awaited_once_with(state=state)
    bridge.replace_message_text.assert_awaited_once()
    assert bridge.replace_message_text.await_args.kwargs["message_id"] == 41
