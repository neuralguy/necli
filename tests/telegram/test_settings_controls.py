import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.commands import cmd_settings
from necli.interfaces.telegram.keyboards import build_inline_keyboard, build_reply_keyboard, build_settings_keyboard, reply_aliases
from necli.interfaces.telegram.menu_state import TelegramMenuState


def test_main_keyboard_groups_session_actions_without_silent_toggle():
    """Keep session actions together and silent delivery out of the main controls"""
    localization = Localization(settings=SimpleNamespace(get=lambda *, key, default=None: "ru"))
    aliases = reply_aliases(localization=localization)
    markup = build_reply_keyboard(localization=localization)
    commands = [[aliases.get(button.text, button.text) for button in row] for row in markup.keyboard]

    assert commands == [
        ["/new", "/stop"],
        ["/settings", "/status"],
        ["/mode", "/compress"],
        [localization.t(key="tgm.btn_sessions"), "/control"],
    ]
    assert "/silent" not in aliases.values()
    assert markup.keyboard[0][0].text.split(maxsplit=1)[1] == "Новый чат"
    assert markup.keyboard[3][0].text.split(maxsplit=1)[1] == "Сессии"


def test_inline_keyboard_capitalizes_first_letter_without_changing_callback():
    """Keep the rest of a dynamic label and its callback intact"""
    markup = build_inline_keyboard(rows=[[('✓ 2. python3', 'model:1')]])
    button = markup.inline_keyboard[0][0]
    assert button.text.split(maxsplit=1)[1] == "2. Python3"
    assert button.callback_data == "model:1"


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("ru", ["Хелперы", "Сжатие", "Права", "Скиллы", "Субагенты"]),
        ("en", ["Helpers", "Compression", "Permissions", "Skills", "Subagents"]),
    ],
)
def test_settings_keyboard_uses_short_menu_labels(*, language, expected):
    """Show the localized short names on their settings actions"""
    localization = Localization(settings=SimpleNamespace(get=lambda *, key, default=None: language))
    markup = build_settings_keyboard(silent_enabled=False, localization=localization)
    labels = {button.callback_data: button.text.split(maxsplit=1)[1] for row in markup.inline_keyboard for button in row}
    assert [labels[action] for action in ("menu:helpers", "menu:autoprune", "menu:permissions", "menu:skills", "menu:agents")] == expected


@pytest.mark.parametrize(
    ("language", "titles"),
    [
        ("ru", ["Модели", "Провайдеры", "Параметры", "Роль", "Хелперы", "Сжатие", "Инструменты", "Права", "Скиллы", "Плагины", "MCP", "LSP", "Субагенты", "Тихий режим"]),
        ("en", ["Models", "Providers", "Parameters", "Role", "Helpers", "Compression", "Tools", "Permissions", "Skills", "Plugins", "MCP", "LSP", "Subagents", "Silent mode"]),
    ],
)
async def test_settings_message_separates_each_section_into_a_paragraph(*, language, titles):
    """Show one paragraph per setting in the localized command response"""
    settings = SimpleNamespace(get=lambda *, key, default=None: {"language": language}.get(key, default))
    localization = Localization(settings=settings)
    bridge = SimpleNamespace(services=SimpleNamespace(settings=settings), send_immediate=AsyncMock())

    await cmd_settings(arg="", message=None, bridge=bridge, localization=localization)

    paragraphs = bridge.send_immediate.await_args.kwargs["text"].split("\n\n")
    assert [paragraph.split(" — ", 1)[0] for paragraph in paragraphs[2:-1]] == titles


@pytest.mark.parametrize("initial_enabled", [False, True])
async def test_silent_submenu_explains_mode_and_saves_controls(*, initial_enabled):
    """Open silent settings without mutating them, then change delivery and return"""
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
    state = TelegramMenuState(diagnostics=SimpleNamespace())
    callback_query = object()

    await cmd_settings(arg="", message=None, bridge=bridge, localization=localization)
    initial_message = bridge.send_immediate.await_args.kwargs
    assert initial_message["text"].endswith("\n\ntgm.settings_guide")
    initial_markup = initial_message["reply_markup"]
    assert [[button.callback_data for button in row] for row in initial_markup.inline_keyboard] == [
        ["menu:models", "menu:providers"],
        ["menu:params", "menu:role"],
        ["menu:helpers", "menu:autoprune"],
        ["menu:tools", "menu:permissions"],
        ["menu:skills", "menu:plugins"],
        ["menu:mcp", "menu:lsp"],
        ["menu:agents"],
        ["settings:silent"],
    ]

    async def select(*, data):
        """Dispatch the selected inline action and read the replacement menu"""
        await route_callback(
            data=data,
            cb=callback_query,
            bridge=bridge,
            state=state,
            services=services,
            localization=localization,
            subagent_views=None,
            poll=None,
            user_prompts=None,
        )

        edited = bridge.edit_inline_message.await_args.kwargs
        assert edited["callback_query"] is callback_query
        return edited

    submenu = await select(data="settings:silent")
    expected_status = "tgm.silent_disabled"

    if initial_enabled:
        expected_status = "tgm.silent_enabled"

    assert submenu["text"] == f"<b>{expected_status}</b>\n\ntgm.silent_description"
    assert [[button.callback_data for button in row] for row in submenu["reply_markup"].inline_keyboard] == [
        ["silent:toggle"], ["silent:tools", "silent:answer"], ["menu:settings"],
    ]
    assert values == {"telegram_silent_mode": initial_enabled}
    assert bridge.silent_tool_dump is True

    await select(data="silent:answer")
    assert values["telegram_silent_tool_dump"] is False
    await select(data="silent:toggle")
    assert bridge.is_silent_turn is not initial_enabled
    assert values["telegram_silent_tool_dump"] is False
    await select(data="silent:tools")
    assert values["telegram_silent_tool_dump"] is True

    root = await select(data="menu:settings")
    assert root["text"] == initial_message["text"]
    assert root["reply_markup"].inline_keyboard[-1][0].callback_data == "settings:silent"


async def test_parameters_submenu_returns_to_settings():
    """Keep Back as the only navigation button in the parameters submenu"""
    localization = SimpleNamespace(t=lambda *, key: key)
    services = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key, default=None: default), runtime=None)
    bridge = SimpleNamespace(edit_inline_message=AsyncMock())
    state = TelegramMenuState(diagnostics=SimpleNamespace())
    callback_query = object()

    data = "menu:params"

    for expected in (
        [["par:effort"], ["par:temp"], ["par:tokens"], ["par:pro", "par:fast"], ["menu:settings"]],
        [
            ["menu:models", "menu:providers"], ["menu:params", "menu:role"],
            ["menu:helpers", "menu:autoprune"], ["menu:tools", "menu:permissions"],
            ["menu:skills", "menu:plugins"], ["menu:mcp", "menu:lsp"], ["menu:agents"], ["settings:silent"],
        ],
    ):
        await route_callback(
            data=data,
            cb=callback_query,
            bridge=bridge,
            state=state,
            services=services,
            localization=localization,
            subagent_views=None,
            poll=None,
            user_prompts=None,
        )
        markup = bridge.edit_inline_message.await_args.kwargs["reply_markup"]
        assert [[button.callback_data for button in row] for row in markup.inline_keyboard] == expected
        data = markup.inline_keyboard[-1][0].callback_data


async def test_generation_modes_toggle_independently():
    """Store both mode preferences independently without replacing the conversation"""
    values = {}
    services = SimpleNamespace(
        settings=SimpleNamespace(get=lambda *, key, default=None: values.get(key, default), set_value=lambda *, key, value: values.update({key: value})),
        runtime=SimpleNamespace(invalidate_model=Mock()),
    )
    localization = SimpleNamespace(t=lambda *, key: key)
    bridge = SimpleNamespace(edit_inline_message=AsyncMock())
    state = TelegramMenuState(diagnostics=Mock())

    for data, expected in (("par:pro", {"pro": True}), ("par:fast", {"pro": True, "fast": True}), ("par:pro", {"pro": False, "fast": True})):
        await route_callback(data=data, cb=object(), bridge=bridge, state=state, services=services, localization=localization, subagent_views=None, poll=None, user_prompts=None)
        assert values == expected

    assert services.runtime.invalidate_model.call_count == 3
