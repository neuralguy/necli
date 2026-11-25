import subprocess
from functools import partial
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from necli.interfaces.cli.commands import helpers
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.shared.localization import Localization


def render_panel(*, settings, workdir, width, language="ru"):
    """Render the production welcome panel with isolated presentation settings"""
    output = StringIO()
    localization = Localization(settings=SimpleNamespace(get=lambda **kwargs: language))
    panel = helpers._build_welcome_panel(
        model="test-model",
        session=SimpleNamespace(message_count=0),
        workdir=str(workdir),
        n_lsp=2,
        n_mcp=2,
        localize=localization.t,
        active_api="test-provider",
        colors=partial(t, settings=settings),
    )
    console = Console(file=output, width=width, color_system=None)
    console.print(panel)
    return output.getvalue()


def test_welcome_tips_follow_custom_shortcuts(bound_ui_settings, monkeypatch):
    """Show configured shortcuts and omit disabled actions in startup guidance"""
    def get(*, key, default=None):
        """Provide only the general shortcuts override for the appearance adapter"""
        if key == "keybinds":
            return {"mode": "f2", "interrupt": "off", "exit": "alt+q"}

        return default

    monkeypatch.setattr(target=bound_ui_settings._general, name="get", value=get)
    content = helpers._build_right_content(
        localize=Localization(settings=bound_ui_settings).t,
        colors=partial(t, settings=bound_ui_settings),
    )
    tips = content.renderables[0].plain
    assert "f2" in tips
    assert "alt+q" in tips
    assert "ctrl+c" not in tips
    assert "ctrl+d" not in tips


@pytest.mark.parametrize("language", ["en", "ru"])
def test_welcome_shows_model_and_provider_without_listing_sessions(bound_ui_settings, tmp_path, monkeypatch, language):
    """Render welcome metadata without querying saved conversations"""
    listing = Mock(side_effect=AssertionError("Welcome must not list sessions"))
    monkeypatch.setattr(target=helpers.FrontendSessionService, name="list_sessions", value=listing)
    plain = render_panel(
        settings=bound_ui_settings, workdir=tmp_path, width=240, language=language,
    )
    assert "test-model" in plain
    assert "test-provider" in plain
    assert "Recent sessions" not in plain
    assert "Недавние сессии" not in plain
    assert "/sessions" not in plain
    listing.assert_not_called()


@pytest.mark.parametrize("width", [24, 60, 88])
def test_welcome_keeps_model_visible_on_narrow_terminals(bound_ui_settings, tmp_path, width):
    """Keep model metadata readable when welcome columns are stacked"""
    plain = render_panel(
        settings=bound_ui_settings, workdir=tmp_path, width=width, language="en",
    )
    assert "test-model" in plain


def test_welcome_skips_git_in_repository_and_non_repository(bound_ui_settings, tmp_path, monkeypatch):
    """Render welcome metadata without querying Git in any workspace"""
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(args=["git", "init", "--initial-branch=welcome-test", str(repository)], check=True, capture_output=True)
    run = Mock(side_effect=AssertionError("Welcome must not run subprocesses"))
    monkeypatch.setattr(target=subprocess, name="run", value=run)
    plain = render_panel(settings=bound_ui_settings, workdir=repository, width=118)
    assert "welcome-test" not in plain
    plain = render_panel(settings=bound_ui_settings, workdir=tmp_path, width=118)
    assert "welcome-test" not in plain
    run.assert_not_called()
