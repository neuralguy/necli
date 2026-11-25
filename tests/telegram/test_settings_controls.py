import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.commands import cmd_settings
from necli.interfaces.telegram.keyboards import build_reply_keyboard, reply_aliases
from necli.interfaces.telegram.menu_state import TelegramMenuState


def test_main_keyboard_groups_session_actions_without_silent_toggle():
    """Keep session actions together and silent delivery out of the main controls"""
    localization = SimpleNamespace(t=lambda *, key: key)
    aliases = reply_aliases(localization=localization)
    markup = build_reply_keyboard(localization=localization)
    commands = [[aliases[button.text] for button in row] for row in markup.keyboard]

    assert commands == [
        ["/new", "/stop"],
        ["/settings", "/status"],
        ["/mode", "/compress"],
        ["/control"],
    ]
    assert "/silent" not in aliases.values()


@pytest.mark.parametrize("initial_enabled", [False, True])
async def test_settings_callback_toggles_delivery_and_refreshes_menu(*, initial_enabled):
    """Exercise settings entry and callback delivery through the real bridge"""
    values = {"telegram_silent_mode": initial_enabled}
    settings = SimpleNamespace(
        get=lambda *, key, default=None: values.get(key, default),
        set_value=lambda *, key, value: values.update({key: value}),
    )
    localization = SimpleNamespace(t=lambda *, key: key, get_lang=lambda: "en")
    services = SimpleNamespace(settings=settings, runtime=None)
    bridge = TelegramBridge(
        services=services,
        localization=localization,
        diagnostics=SimpleNamespace(),
    )
    bridge.send_immediate = AsyncMock()
    bridge.edit_inline_message = AsyncMock()
    bridge._send_queue = asyncio.Queue()
    bridge.begin_turn()
    bridge._silent_buffer.append(("pending reply", None))
    state = TelegramMenuState(diagnostics=SimpleNamespace())
    callback_query = object()

    await cmd_settings(arg="", message=None, bridge=bridge, localization=localization)
    initial_markup = bridge.send_immediate.call_args.kwargs["reply_markup"]
    assert [[button.callback_data for button in row] for row in initial_markup.inline_keyboard] == [
        ["menu:models", "menu:providers"],
        ["menu:params", "menu:role"],
        ["settings:silent"],
        ["menu:close"],
    ]

    for enabled in [not initial_enabled, initial_enabled]:
        await route_callback(
            data="settings:silent",
            cb=callback_query,
            bridge=bridge,
            state=state,
            services=services,
            localization=localization,
            subagent_views=None,
            poll=None,
            user_prompts=None,
        )

        assert values["telegram_silent_mode"] is enabled
        assert bridge.is_silent_turn is enabled
        edited = bridge.edit_inline_message.call_args.kwargs
        assert edited["callback_query"] is callback_query
        expected_status = "tgm.disabled"

        if enabled:
            expected_status = "tgm.enabled"

        assert edited["reply_markup"].inline_keyboard[2][0].text == f"tgm.btn_silent: {expected_status}"

    assert bridge._silent_buffer == []
    assert bridge._send_queue.get_nowait() == ("pending reply", None)
    assert bridge._send_queue.empty()
