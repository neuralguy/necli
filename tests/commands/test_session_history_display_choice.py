import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.session import Message
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands import slash_handler
from necli.interfaces.cli.commands.command_dispatch import _apply_tg_action
from necli.interfaces.cli.commands.history_display import choose_history_start
from necli.interfaces.cli.ui.agent import replay as history
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


@pytest.mark.parametrize(
    ("keys", "expected"),
    [(["enter"], "tail"), (["down", "enter"], 0), (["down", "down", "enter"], None), (["escape"], "tail"), (["c-c"], "tail")],
)
def test_history_choice_uses_actual_selection_overlay(tmp_path, keys, expected):
    """Exercise menu navigation and cancellation through the real overlay"""
    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default), file=tmp_path / "ui.toml",
    )
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    opened = []

    async def run_overlay(*, overlay):
        """Drive actual selection keys without decorative rendering assertions"""
        opened.append(overlay)
        overlay.future = asyncio.get_running_loop().create_future()

        for key in keys:
            assert overlay.handle_key(key=key, event=None)

        return await overlay.future

    shell = SimpleNamespace(ui=ui, run_overlay=run_overlay)
    sessions = SimpleNamespace(history_size=lambda *, session_id: 1_000_001)
    assert asyncio.run(choose_history_start(sessions=sessions, session_id="saved", shell=shell)) == expected
    assert len(opened) == 1


@pytest.mark.parametrize(("keys", "expected_count"), [(["enter"], 2), (["down", "enter"], 2), (["down", "down", "enter"], 0), (None, 2)])
def test_session_switch_replays_chosen_range(monkeypatch, bound_ui_settings, keys, expected_count):
    """Switch sessions through the real choice and asynchronous replay pipeline"""
    ui = UiDependencies(
        settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None,
    )
    selected = []
    loaded = []
    output = []
    notices = []
    expect_overlay = int(keys is not None)

    async def run_overlay(*, overlay):
        """Complete the actual selection overlay with navigation keys"""
        assert state.session.id == "old"
        assert not loaded
        selected.append(overlay)
        overlay.future = asyncio.get_running_loop().create_future()

        for key in keys:
            assert overlay.handle_key(key=key, event=None)

        return await overlay.future

    shell = SimpleNamespace(ui=ui, run_overlay=run_overlay, set_mentor=lambda *, text: None)
    messages = [
        Message(role="system", content="ignored"),
        Message(role="user", content="old-prefix" + "x" * 1_000_000),
        Message(role="assistant", content="recent-answer"),
    ]
    session = SimpleNamespace(
        id="restored", title="Restored <session>", messages=messages, compression_round_count=0, message_count=3,
        latest_compression=None,
    )

    async def switch_session(*, agent_run, session_id):
        """Return persisted state through the frontend service contract"""
        assert agent_run is state.agent_run
        assert session_id == session.id
        assert len(selected) == expect_overlay
        loaded.append(session_id)
        return session

    async def detach(*, state):
        """Record the required previous-session detachment"""
        assert state.session.id == "old"

    state = SimpleNamespace(
        shell=shell, session=SimpleNamespace(id="old"), agent_run=object(),
        frontend_sessions=SimpleNamespace(switch_session=switch_session, history_size=lambda *, session_id: 1_000_001),
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        projection=CliAgentProjection(), save_session=lambda: None,
        mentor_pending_messages=[], mentor_session=None,
        telegram_bridge=SimpleNamespace(is_running=True, send_session_history=lambda *, session: notices.append(session.id)),
    )
    state.projection.render_store.add_user(text="previous session output")
    monkeypatch.setattr(slash_handler, "_detach_previous_session_background", detach)
    monkeypatch.setattr(slash_handler, "restore_session_plan", lambda *, state: None)
    monkeypatch.setattr(slash_handler, "clear_terminal", lambda: None)
    monkeypatch.setattr(history, "_raw", lambda *, text: output.append(text))
    if keys is None:
        asyncio.run(_apply_tg_action(state=state, action="switch_session:restored"))
        assert notices == ["restored"]
    else:
        asyncio.run(slash_handler._handle_switch_session(
            act=SimpleNamespace(switch_session=session.id), state=state,
        ))

    assert len(selected) == expect_overlay
    assert len(state.projection.render_store.items) == expected_count
    assert state.session is session
    assert state.session.messages is messages

    if expected_count == 0:
        assert output == []
        assert state.projection.render_store.items == []
        return

    assert "recent-answer" in "".join(output)

    if keys is None or keys == ["enter"]:
        assert "old-prefix" not in "".join(output)
        assert state.projection.render_store.items[0].payload == {"count": 2}
    else:
        assert "old-prefix" in "".join(output)
        assert state.projection.render_store.items[0].kind == "user"


def test_small_history_does_not_open_menu():
    """Keep ordinary session loading free of additional interaction"""
    sessions = SimpleNamespace(history_size=lambda *, session_id: 100)
    assert asyncio.run(choose_history_start(sessions=sessions, session_id="small", shell=object())) == 0
