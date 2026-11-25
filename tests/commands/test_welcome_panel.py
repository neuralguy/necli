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


def render_panel(*, settings, workdir, width, language="ru", recent=None):
    """Render the production welcome panel with isolated presentation settings"""
    output = StringIO()
    events = []
    localization = Localization(settings=SimpleNamespace(get=lambda **kwargs: language))
    panel = helpers._build_welcome_panel(
        model="test-model",
        session=SimpleNamespace(message_count=0),
        workdir=str(workdir),
        n_lsp=2,
        n_mcp=2,
        sessions=SimpleNamespace(list_sessions=lambda **kwargs: recent or []),
        localize=localization.t,
        active_api="test-provider",
        colors=partial(t, settings=settings),
        diagnostics=SimpleNamespace(record=lambda **event: events.append(event)),
    )
    console = Console(file=output, width=width, color_system="truecolor", force_terminal=True)
    console.print(panel)
    return console, panel, output.getvalue(), events


def text_output(*, console, panel):
    """Capture a renderable without terminal color sequences"""
    output = StringIO()
    Console(file=output, width=console.width, color_system=None).print(panel)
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
        sessions=SimpleNamespace(list_sessions=lambda **kwargs: []),
        localize=Localization(settings=bound_ui_settings).t,
        colors=partial(t, settings=bound_ui_settings),
        diagnostics=SimpleNamespace(record=lambda **kwargs: None),
    )
    tips = content.renderables[0].plain
    assert "f2" in tips
    assert "alt+q" in tips
    assert "ctrl+c" not in tips
    assert "ctrl+d" not in tips


def test_welcome_shows_model_provider_and_recent_session(bound_ui_settings, tmp_path, monkeypatch):
    monkeypatch.setattr(helpers.time, "time", lambda: 1000)
    recent = [{"title": "привет", "updated_at": 999}]
    console, panel, _, events = render_panel(
        settings=bound_ui_settings, workdir=tmp_path, width=240, recent=recent,
    )
    plain = text_output(console=console, panel=panel)
    assert "test-model" in plain
    assert "test-provider" in plain
    assert "0m привет" in plain
    assert events == []


@pytest.mark.parametrize("width", [24, 60, 88])
def test_welcome_keeps_model_visible_on_narrow_terminals(bound_ui_settings, tmp_path, width):
    console, panel, _, events = render_panel(
        settings=bound_ui_settings, workdir=tmp_path, width=width, language="en",
    )
    plain = text_output(console=console, panel=panel)
    assert "test-model" in plain
    assert events == []


def test_welcome_skips_git_in_repository_and_non_repository(bound_ui_settings, tmp_path, monkeypatch):
    """Render welcome metadata without querying Git in any workspace"""
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(args=["git", "init", "--initial-branch=welcome-test", str(repository)], check=True, capture_output=True)
    run = Mock(side_effect=AssertionError("Welcome must not run subprocesses"))
    monkeypatch.setattr(target=subprocess, name="run", value=run)
    console, panel, _, events = render_panel(settings=bound_ui_settings, workdir=repository, width=118)
    assert "welcome-test" not in text_output(console=console, panel=panel)
    assert events == []
    console, panel, _, events = render_panel(settings=bound_ui_settings, workdir=tmp_path, width=118)
    assert "welcome-test" not in text_output(console=console, panel=panel)
    assert events == []
    run.assert_not_called()


@pytest.mark.parametrize(("age", "expected"), [(0, "0m"), (60, "1m"), (3600, "1h"), (86400, "1d"), (-60, "0m")])
def test_session_age_formats_elapsed_time_and_clamps_future_timestamps(monkeypatch, age, expected):
    """Use compact ages and clamp future timestamps to the current minute"""
    monkeypatch.setattr(helpers.time, "time", lambda: 100000)
    assert helpers._format_relative_time(timestamp=100000 - age) == expected
