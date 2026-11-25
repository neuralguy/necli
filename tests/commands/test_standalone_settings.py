from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.cli.commands import slash
from necli.interfaces.cli.commands.definitions import interactive
from necli.interfaces.cli.commands.definitions.catalog import COMMAND_DEFINITIONS
from necli.interfaces.cli.commands.menus import settings as menus
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    """Provide isolated UI settings for command execution"""

    def get(self, *, key, default=None):
        """Return the selected test language or the requested default"""
        if key == "language":
            return "en"

        return default


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["mcp", "lsp", "helpers", "prompts", "params", "ui", "lang", "memory", "poke"])
async def test_registered_commands_dispatch_to_bound_sections(command):
    """Exercise the real slash registry and frontend handler"""
    open_section = AsyncMock()
    result = await slash._handle_slash(
        cmd=f"/{command}", model="model", session=SimpleNamespace(), skills=object(),
        services=SimpleNamespace(tools=object(), integrations=object(), diagnostics=SimpleNamespace(record=lambda **kwargs: None)),
        shell=None, settings_action=open_section,
    )
    open_section.assert_awaited_once_with(action=command)
    assert result.poke_question is None
    assert not {"/settings", "/themes"} & {definition.name for definition in COMMAND_DEFINITIONS}


@pytest.mark.asyncio
async def test_poke_question_keeps_side_question_path():
    """Keep questions outside the configuration callback"""
    callback = AsyncMock()
    result = await interactive.poke(context=SimpleNamespace(rest="  why  ", settings_action=callback))
    assert result.poke_question == "why"
    callback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [0, 1, None])
async def test_insights_generate_reports_and_cancel(monkeypatch, choice):
    """Exercise generation, report management, and cancellation"""
    monkeypatch.setattr(target=interactive, name="card_menu", value=AsyncMock(return_value=choice))
    generate = AsyncMock()
    monkeypatch.setattr(target=interactive, name="insights_interactive", value=generate)
    reports = AsyncMock()
    context = SimpleNamespace(
        insights_tasks=None, insights_generate=None, settings_action=reports,
        shell=SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=lambda **kwargs: kwargs["key"]))),
    )
    if choice == 0:
        context.insights_tasks = object()
        context.insights_generate = object()

    await interactive.insights(context=context)

    if choice == 0:
        generate.assert_awaited_once()
        reports.assert_not_awaited()
    elif choice == 1:
        reports.assert_awaited_once_with(action="insights_reports")
        generate.assert_not_awaited()
    else:
        generate.assert_not_awaited()
        reports.assert_not_awaited()


@pytest.mark.asyncio
async def test_ui_actual_overlay_renders_opens_section_and_cancels(monkeypatch):
    """Render the real interface overlay and dispatch a selected entry"""
    settings = Settings()
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    choices = iter([0, None])
    rendered = []

    async def run_overlay(overlay):
        """Render each real menu and return scripted user choices"""
        overlay.shell = shell
        rendered.append(overlay.render(width=100))
        return next(choices)

    shell = SimpleNamespace(
        ui=ui, overlay_budget=lambda: 25, run_overlay=run_overlay,
        overlay_buffer=SimpleNamespace(text="", cursor_position=0),
    )
    themes = AsyncMock()
    monkeypatch.setattr(target=menus, name="themes_interactive", value=themes)

    with use_ui_settings(settings=settings):
        await menus.settings_interactive(
            action="ui", services=object(), ui=ui, shell=shell,
            user_prompts=object(), notifications=object(),
            open_memory=AsyncMock(), open_insights=AsyncMock(),
        )

    themes.assert_awaited_once_with(services=themes.call_args.kwargs["services"], ui=ui, shell=shell)
    assert len(rendered) == 2
    assert "Themes" in rendered[0]
    assert "Interface settings" in rendered[0]


@pytest.mark.asyncio
async def test_unknown_section_is_not_silently_ignored():
    """Reject an internal routing error explicitly"""
    with pytest.raises(expected_exception=ValueError, match="Unknown configuration section"):
        await menus.settings_interactive(
            action="missing", services=object(), ui=object(), shell=object(),
            user_prompts=object(), notifications=object(),
            open_memory=AsyncMock(), open_insights=AsyncMock(),
        )
