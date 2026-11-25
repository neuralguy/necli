import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.commands import register_tg_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState


@pytest.mark.parametrize("desktop_control", [False, True])
async def test_session_catalog_search_pin_continue_and_expired_callbacks(tmp_path, desktop_control):
    """Select by stored session ID rather than by title or by an expired menu index"""
    workspace = tmp_path / "local"
    sessions = [
        {"id": f"saved-{index}", "title": f"Conversation {index}", "working_dir": str(workspace),
         "updated_at": datetime(2026, 6, index + 1).timestamp()}
        for index in range(9)
    ]
    sessions.insert(0, {**sessions[0], "id": "foreign", "title": "Foreign", "working_dir": str(tmp_path / "foreign")})
    pinned = set()

    def toggle(*, sid):
        """Change the saved pin state"""
        pinned.symmetric_difference_update({sid})
        return sid in pinned
    services = SimpleNamespace(
        runtime=SimpleNamespace(working_directory=workspace, session=SimpleNamespace(id="saved-0")),
        sessions=SimpleNamespace(list_sessions=Mock(return_value=sessions), load=Mock(return_value=SimpleNamespace(
            updated_at=sessions[-1]["updated_at"], message_count=3, total_tokens=700,
            subagent_input_tokens=100, subagent_output_tokens=50, total_cost=0.042,
        ))),
        pinned=SimpleNamespace(get_pinned=lambda: pinned.copy(), toggle=toggle),
    )
    diagnostics = Mock()
    state = TelegramMenuState(diagnostics=diagnostics)
    localization = Localization(settings=SimpleNamespace(get=lambda **kwargs: "en"))
    bridge = SimpleNamespace(
        is_running=True, chat_id=9, incoming_queue=asyncio.Queue(),
        register_command=Mock(), register_button_aliases=Mock(), register_text_listener=Mock(),
        register_callback_handler=Mock(), set_bot_commands_sync=Mock(),
        send_immediate=AsyncMock(), answer_callback=AsyncMock(), edit_inline_message=AsyncMock(),
    )
    remote = None

    if desktop_control:
        remote = Mock()

    register_tg_menu(
        bridge=bridge, state=state, services=services, localization=localization,
        subagent_views=Mock(), poll=Mock(), remote=remote, user_prompts=Mock(), diagnostics=diagnostics,
    )
    aliases = bridge.register_button_aliases.call_args.kwargs["aliases"]
    button = localization.t(key="tgm.btn_sessions")
    assert button not in aliases
    commands = {call.kwargs["cmd"] for call in bridge.register_command.call_args_list}
    assert "/sessions" not in commands
    listener = bridge.register_text_listener.call_args.kwargs["handler"]
    assert not await listener(text="/sessions")
    bridge.send_immediate.assert_not_awaited()
    assert await listener(text=button.lower())
    first = bridge.send_immediate.await_args.kwargs["reply_markup"].inline_keyboard
    assert [item.text for item in first[0]] == [localization.t(key="tgm.sessions_search_title"), localization.t(key="tgm.sessions_search_date")]
    selectable = first[1][0].callback_data
    callback = bridge.register_callback_handler.call_args.kwargs["handler"]
    cb = object()
    await callback(data=first[-1][0].callback_data, cb=cb)
    second = bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard
    assert len(second) == 3
    assert await listener(text=button.upper())
    await callback(data=selectable, cb=cb)
    bridge.answer_callback.assert_awaited_with(callback_query=cb, text="This menu is outdated. Please open it again", show_alert=True)
    assert bridge.incoming_queue.empty()

    latest = bridge.send_immediate.await_args.kwargs["reply_markup"].inline_keyboard
    for button, value in zip(latest[0], ("CONVERSATION", "2026-06-09"), strict=True):
        await callback(data=button.callback_data, cb=cb)
        await asyncio.sleep(0)
        assert await listener(text=value)
        await asyncio.gather(*state._tasks)

    matches = bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard
    assert [item[0].callback_data.rsplit(":", 2)[-2:] for item in matches[2:]] == [["open", "8"]]
    await callback(data=matches[2][0].callback_data, cb=cb)
    services.sessions.load.assert_called_once_with(session_id="saved-8")
    assert bridge.edit_inline_message.await_args.kwargs["text"] == (
        "<b>Conversation 8</b>\n\n<b>Last activity:</b> 2026-06-09 00:00:00\n"
        "<b>Tasks:</b> 3\n<b>Total tokens:</b> 850\n<b>Estimated cost:</b> $0.0420"
    )
    actions = bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert [item.text for item in actions] == [localization.t(key="tgm.session_pin"), localization.t(key="tgm.session_continue")]
    await callback(data=actions[0].callback_data, cb=cb)
    assert pinned == {"saved-8"}
    assert bridge.incoming_queue.empty()
    actions = bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard[0]
    assert actions[0].text == localization.t(key="tgm.session_unpin")
    await callback(data=actions[1].callback_data, cb=cb)
    assert bridge.incoming_queue.get_nowait().text == "__tg_action__:switch_session:saved-8"
    await callback(data=actions[1].callback_data, cb=cb)
    assert bridge.incoming_queue.empty()
    diagnostics.record.assert_not_called()
