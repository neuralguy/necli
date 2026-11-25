import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from necli.core.models.providers import ProviderCapabilities, ProviderDescriptor, UsageSnapshot
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.commands import git_status
from necli.interfaces.cli.commands.menus.statusline import (
    build_status_preview,
    statusline_interactive,
)
from necli.interfaces.cli.commands.registry import is_immediate
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization
from tests.ui.test_themes import MemorySettings


@pytest.fixture
def status_scope(tmp_path, monkeypatch):
    """Compose persisted preferences and status data with observable lookup boundaries"""
    general = MemorySettings()
    general.values.update({"active_api": "custom", "active_api_model": "model-id"})
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    settings.set_value(key="symbols", value={
        "separator": " | ", "cache_tokens": "cache=", "input_tokens": "in=",
        "output_tokens": "out=", "estimate": "~", "status_prefix": "",
    })
    provider = SimpleNamespace(
        models=(SimpleNamespace(model_id="model-id", context_window=8192),),
        descriptor=ProviderDescriptor(id="custom", name="Custom", capabilities=ProviderCapabilities()),
        authenticated=True,
    )
    providers = Mock()
    providers.get_provider.return_value = provider
    providers.usage.return_value = UsageSnapshot(provider_id="custom", values={"balance": 12.5})
    git_query = Mock(return_value="dev +3")
    context_bar = Mock(return_value="CONTEXT")
    monkeypatch.setattr(target=git_status, name="_git_section", value=git_query)
    monkeypatch.setattr(target=git_status, name="progress_bar", value=context_bar)
    monkeypatch.setattr(
        target=git_status.shutil, name="get_terminal_size",
        value=lambda **kwargs: SimpleNamespace(columns=240),
    )
    state = SimpleNamespace(
        session=SimpleNamespace(
            message_count=2, input_tokens=100, output_tokens=50, cache_read_tokens=10,
            subagent_input_tokens=200, subagent_output_tokens=70, subagent_cache_read_tokens=20,
            context_tokens=100, total_cost=3.0, subagent_cost=2.0,
        ),
        cur_model="model", mascot_hooks=Mock(), workdir=str(tmp_path),
        frontend_services=SimpleNamespace(settings=settings, providers=providers, diagnostics=Mock()),
    )
    return state, settings, general, git_query, context_bar


def test_default_status_preserves_provider_agent_usage_context_and_queue(status_scope):
    """Keep the complete existing information when all preferences are enabled"""
    state, _, _, _, _ = status_scope
    assert git_status.build_status_line(state=state, extra="queued 1") == (
        "[custom | model | 12.5$] | "
        "[🗩 2 | main cache=10 in=90 out=50 ~$1.00 | "
        "sub cache=20 in=180 out=70 ~$2.00 | CONTEXT 100/8.2K] | [dev +3] | queued 1"
    )


@pytest.mark.parametrize(("name", "expected"), [
    ("provider", "[custom]"),
    ("model", "[model]"),
    ("balance", "[12.5$]"),
    ("messages", "[🗩 2]"),
    ("main_usage", "[main cache=10 in=90 out=50 ~$1.00]"),
    ("subagent_usage", "[sub cache=20 in=180 out=70 ~$2.00]"),
    ("context", "[CONTEXT 100/8.2K]"),
    ("git", "[dev +3]"),
    ("queue", "queued 1"),
])
def test_each_status_element_can_be_shown_and_hidden_independently(status_scope, name, expected):
    """Render each element alone and omit its empty group after hiding it"""
    state, settings, _, git_query, context_bar = status_scope
    settings.set_value(key="statusline", value={
        key: key in ("enabled", name) for key in settings.get(key="statusline")
    })
    assert git_status.build_status_line(state=state, extra="queued 1") == expected

    if name != "balance":
        state.frontend_services.providers.usage.assert_not_called()

    if name != "git":
        git_query.assert_not_called()

    if name != "context":
        context_bar.assert_not_called()

    settings.set_value(key=f"statusline.{name}", value=False)
    assert git_status.build_status_line(state=state, extra="queued 1") == ""


def test_hiding_status_preserves_preferences_and_mascot_context_updates(status_scope):
    """Keep context hooks active and restore individual choices after master enablement"""
    state, settings, _, git_query, context_bar = status_scope
    settings.set_value(key="statusline.provider", value=False)
    settings.set_value(key="statusline.enabled", value=False)
    assert git_status.build_status_line(state=state, extra="queued 1") == ""
    state.mascot_hooks.context_ratio.assert_called_once_with(ratio=100 / 8192)
    state.frontend_services.providers.usage.assert_not_called()
    git_query.assert_not_called()
    context_bar.assert_not_called()
    settings.set_value(key="statusline.enabled", value=True)
    assert git_status.build_status_line(state=state) == (
        "[model | 12.5$] | [🗩 2 | main cache=10 in=90 out=50 ~$1.00 | "
        "sub cache=20 in=180 out=70 ~$2.00 | CONTEXT 100/8.2K] | [dev +3]"
    )


@pytest.mark.parametrize(("hidden", "expected"), [
    (("model", "context", "balance", "provider"), ""),
    (("model", "context", "balance"), "[custom]"),
    (("provider", "context", "balance"), "[model]"),
    (("model", "provider", "balance"), "[CONTEXT 100/8.2K]"),
])
def test_narrow_fallback_does_not_restore_hidden_elements(status_scope, monkeypatch, hidden, expected):
    """Preserve visibility choices when overflow forces the fallback layout"""
    state, settings, _, _, _ = status_scope

    for name in hidden:
        settings.set_value(key=f"statusline.{name}", value=False)

    monkeypatch.setattr(
        target=git_status.shutil, name="get_terminal_size",
        value=lambda **kwargs: SimpleNamespace(columns=10),
    )
    assert git_status.build_status_line(state=state, extra="queued " * 30) == expected


@pytest.mark.parametrize("capabilities", [
    ProviderCapabilities(composite=True),
    ProviderCapabilities(usage_reporting=True),
])
def test_hidden_balance_skips_router_and_subscription_usage_lookups(status_scope, capabilities):
    """Avoid requesting balance data that cannot be displayed"""
    state, settings, _, _, _ = status_scope
    state.frontend_services.providers.get_provider.return_value.descriptor = ProviderDescriptor(
        id="custom", name="Custom", capabilities=capabilities,
    )
    settings.set_value(key="statusline.balance", value=False)
    assert git_status.build_status_line(state=state) == (
        "[custom | model] | [🗩 2 | main cache=10 in=90 out=50 ~$1.00 | "
        "sub cache=20 in=180 out=70 ~$2.00 | CONTEXT 100/8.2K] | [dev +3]"
    )
    state.frontend_services.providers.usage.assert_not_called()
    state.frontend_services.providers.routers.assert_not_called()
    state.frontend_services.providers.execute.assert_not_called()


@pytest.mark.parametrize(("key", "value", "error"), [
    ("statusline.git", "off", "invalid type for statusline.git"),
    ("statusline.unknown", True, "unknown UI setting statusline.unknown"),
])
def test_invalid_status_preferences_are_not_saved(status_scope, tmp_path, key, value, error):
    """Reject invalid overrides without changing the persisted UI document"""
    _, settings, _, _, _ = status_scope
    file = tmp_path / "ui.toml"
    before = file.read_text(encoding="utf-8")

    with pytest.raises(expected_exception=ValueError) as raised:
        settings.set_value(key=key, value=value)

    assert str(raised.value) == f"{file}: {error}"
    assert file.read_text(encoding="utf-8") == before


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "labels"), [
    ("en", [
        "Show status line", "Provider", "Model", "Balance and subscription limits", "Message count",
        "Main-agent tokens and cost", "Subagent tokens and cost", "Context usage",
        "Git branch and changes", "Queue summary",
    ]),
    ("ru", [
        "Показывать строку статуса", "Провайдер", "Модель", "Баланс и лимиты подписки",
        "Количество сообщений", "Токены и стоимость основного агента", "Токены и стоимость субагентов",
        "Использование контекста", "Ветка и изменения Git", "Сводка очереди",
    ]),
])
async def test_statusline_menu_toggles_and_persists_every_choice(status_scope, tmp_path, language, labels):
    """Drive real overlays with Enter and reload the saved preferences after every toggle"""
    _, settings, general, _, _ = status_scope
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    ui.localization.set_lang(lang=language)
    entries = list(settings.get(key="statusline"))
    visits = []
    shell = SimpleNamespace(overlay_budget=lambda: 30, overlay_buffer=SimpleNamespace(text=""))

    async def run_overlay(overlay):
        """Inspect persisted state and confirm one row without separate checkboxes"""
        index = len(visits)
        assert [item["label"] for item in overlay.items] == labels
        expected_cursor = 0

        if index:
            expected_cursor = index - 1

        assert overlay.selected == expected_cursor
        assert overlay.show_status is True
        assert overlay.status_text == build_status_preview(ui=ui)
        restored = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
        assert restored.get(key="statusline") == {
            name: position >= index for position, name in enumerate(entries)
        }
        visits.append(overlay.selected)

        if index == len(entries):
            return None

        overlay.selected = index
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell.run_overlay = run_overlay

    with use_ui_settings(settings=settings):
        await statusline_interactive(
            services=SimpleNamespace(settings=settings), ui=ui, shell=shell,
        )

    assert len(visits) == len(entries) + 1
    assert is_immediate(name="/statusline") is True
    restored = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    assert restored.get(key="statusline") == dict.fromkeys(entries, False)


@pytest.mark.asyncio
async def test_cancelling_statusline_menu_does_not_change_saved_preferences(status_scope, tmp_path):
    """Close the menu without rewriting settings when no row was selected"""
    _, settings, _, _, _ = status_scope
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    shell = SimpleNamespace(
        overlay_budget=lambda: 30, overlay_buffer=SimpleNamespace(text=""),
        run_overlay=AsyncMock(return_value=None),
    )
    before = (tmp_path / "ui.toml").read_text(encoding="utf-8")

    with use_ui_settings(settings=settings):
        await statusline_interactive(
            services=SimpleNamespace(settings=settings), ui=ui, shell=shell,
        )
    assert (tmp_path / "ui.toml").read_text(encoding="utf-8") == before


@pytest.mark.parametrize(("name", "expected"), [
    ("provider", "[demo-provider]"),
    ("model", "[demo-model]"),
    ("balance", "[42.5$]"),
    ("messages", "[🗩 12]"),
    ("main_usage", "[main cache=24.0K in=8.0K out=3.0K ~$0.1500]"),
    ("subagent_usage", "[sub cache=6.0K in=2.0K out=1.0K ~$0.0400]"),
    ("git", "[demo-branch +10 ~3 -2]"),
    ("queue", "[queued 2]"),
])
def test_preview_always_shows_enabled_sections_with_fictional_data(status_scope, name, expected):
    """Show sample values regardless of the current session or provider state"""
    state, settings, _, _, _ = status_scope
    state.session.message_count = 0
    settings.set_value(key="statusline", value={
        key: key in ("enabled", name) for key in settings.get(key="statusline")
    })
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())

    with use_ui_settings(settings=settings):
        assert build_status_preview(ui=ui) == expected
        settings.set_value(key=f"statusline.{name}", value=False)
        assert build_status_preview(ui=ui) == ""

    state.frontend_services.providers.usage.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("columns", [40, 120])
async def test_statusline_preview_renders_each_toggle_before_menu_closes(status_scope, tmp_path, monkeypatch, columns):
    """Render saved visibility changes in the real layout while the menu stays open"""
    state, settings, _, git_query, _ = status_scope
    state.session.message_count = 0
    settings.set_value(key="mascot.enabled", value=False)
    settings.set_value(key="statusline", value={
        name: name in ("enabled", "provider", "model") for name in settings.get(key="statusline")
    })
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    shell = Shell(
        working_dir=str(tmp_path), ui=ui, slash_commands=[], history_path=tmp_path / "history",
        log_debug=Mock(), log_warning=Mock(), atomic_write=atomic_write_text,
    )
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=24, columns=columns), enable_cpr=False,
    )

    def rendered_status(*, app):
        """Read semantic status cells from the actual terminal screen"""
        app.render_counter += 1
        app.renderer.render(app=app, layout=shell.layout)
        screen = app.renderer._last_screen
        return "".join(
            char.char for _, row in sorted(screen.data_buffer.items())
            for _, char in sorted(row.items()) if "class:status" in char.style
        ).strip()

    shell.set_status(text="REAL_SESSION_STATUS")

    with create_pipe_input() as pipe, use_ui_settings(settings=settings):
        app = Application(layout=shell.layout, key_bindings=shell.kb, input=pipe, output=output)
        shell.app = app

        with set_app(app=app):
            task = asyncio.create_task(coro=statusline_interactive(
                services=state.frontend_services, ui=ui, shell=shell,
            ))

            try:
                await asyncio.sleep(delay=0)
                shell._notice_text = "Earlier command feedback"
                assert shell.overlay.show_status is True
                assert shell._input_height() == 0
                assert rendered_status(app=app) == "[demo-provider | demo-model]"

                for choice, expected in (
                    (1, "[demo-model]"), (0, ""), (1, ""), (0, "[demo-provider | demo-model]"),
                    (2, "[demo-provider]"), (1, ""), (4, "[🗩 12]"),
                ):
                    shell.overlay.selected = choice
                    shell.overlay.handle_key(key="enter", event=None)
                    await asyncio.sleep(delay=0)
                    assert not task.done()
                    assert shell._status_height() == 1
                    assert shell._frame_height() == 0
                    assert rendered_status(app=app) == expected

                settings.set_value(key="statusline", value={
                    name: name != "messages" for name in settings.get(key="statusline")
                })
                shell.overlay.selected = 4
                shell.overlay.handle_key(key="enter", event=None)
                await asyncio.sleep(delay=0)
                assert rendered_status(app=app) == (
                    "[demo-provider | demo-model | 42.5$] | "
                    "[🗩 12 | main cache=24.0K in=8.0K out=3.0K ~$0.1500 | "
                    "sub cache=6.0K in=2.0K out=1.0K ~$0.0400 |  32.0K/128.0K] | "
                    "[demo-branch +10 ~3 -2] | [queued 2]"
                )
                assert shell._status_height() > 1
                state.frontend_services.providers.get_provider.assert_not_called()
                state.frontend_services.providers.usage.assert_not_called()
                git_query.assert_not_called()
                assert shell._status_text == "REAL_SESSION_STATUS"
                redraw = Mock()

                with monkeypatch.context() as scoped:
                    scoped.setattr(target=shell, name="invalidate", value=redraw)
                    shell.set_status(text="updated while visible")
                    redraw.assert_called_once_with()

                shell.overlay.finish(result=None)
                await task
                assert shell.overlay is None
                shell._notice_text = ""
                assert rendered_status(app=app) == "updated while visible"
                assert shell._status_height() == 1
                shell.overlay = Overlay()
                assert shell._status_height() == 0
                redraw.reset_mock()

                with monkeypatch.context() as scoped:
                    scoped.setattr(target=shell, name="invalidate", value=redraw)
                    shell.set_status(text="updated behind another menu")
                    redraw.assert_not_called()

            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

                await app.cancel_and_wait_for_background_tasks()
