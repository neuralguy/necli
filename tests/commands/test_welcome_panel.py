import subprocess
from functools import partial
from importlib.metadata import version
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.interfaces.cli.commands import helpers
from necli.interfaces.cli.ui.configuration.themes import list_themes, set_theme, t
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


def test_welcome_uses_selected_theme_and_continuous_divider(bound_ui_settings, tmp_path, monkeypatch):
    """Render each bundled theme with a full-height divider and localized metadata"""
    monkeypatch.setattr(helpers.time, "time", lambda: 1000)
    recent = [{"title": "привет", "updated_at": 999}]

    for theme in list_themes(settings=bound_ui_settings):
        set_theme(name=theme, settings=bound_ui_settings)
        console, panel, ansi, events = render_panel(
            settings=bound_ui_settings, workdir=tmp_path, width=240, recent=recent,
        )
        plain = text_output(console=console, panel=panel)
        assert f"v{version(distribution_name='necli')}" in plain
        assert "███╗   ██╗" in plain
        assert "test-model · test-provider" in plain
        assert "ctrl+d чтобы выйти" in plain
        assert "agent/plan/swarm" in plain
        assert "0m привет" in plain
        assert "mcp  2 сервера готовы" in plain
        assert "lsp  2 сервера готовы (lazy)" in plain
        assert "just now" not in plain
        assert "\x1b[" in ansi
        assert panel.border_style == t(role="accent", settings=bound_ui_settings)
        rows = plain.splitlines()[2:-2]
        assert all(row.count("│") == 3 for row in rows)
        assert all(len(row) <= 240 for row in plain.splitlines())
        assert events == []


@pytest.mark.parametrize("width", [24, 60, 88])
def test_welcome_stacks_on_narrow_terminals(bound_ui_settings, tmp_path, width):
    """Keep essential metadata and tips readable without an internal divider"""
    console, panel, _, events = render_panel(
        settings=bound_ui_settings, workdir=tmp_path, width=width, language="en",
    )
    plain = text_output(console=console, panel=panel)
    assert "test-model" in plain
    assert "ctrl+d" in plain
    assert all(row.count("│") == 2 for row in plain.splitlines()[1:-1])
    assert all(len(row) <= width for row in plain.splitlines())
    assert events == []


@pytest.mark.parametrize("width", [160, 240])
def test_welcome_sizes_columns_to_content(bound_ui_settings, width):
    """Keep exact gaps after the longest line in each column"""
    console, panel, _, _ = render_panel(
        settings=bound_ui_settings, workdir="/tmp/workspace", width=width,
    )
    plain = text_output(console=console, panel=panel)
    columns = [row.split("│") for row in plain.splitlines()[2:-2]]
    assert all(len(parts) == 4 for parts in columns)
    left_gaps = [len(parts[1]) - len(parts[1].rstrip()) for parts in columns]
    right_gaps = [len(parts[2]) - len(parts[2].rstrip()) for parts in columns]
    assert min(left_gaps) == 5
    assert min(right_gaps) == 2
    assert len(plain.splitlines()[0]) < width


def test_welcome_queries_real_git_and_handles_non_repository(bound_ui_settings, tmp_path):
    """Show a real branch and omit Git information outside a repository"""
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(args=["git", "init", "--initial-branch=welcome-test", str(repository)], check=True, capture_output=True)
    console, panel, _, events = render_panel(settings=bound_ui_settings, workdir=repository, width=118)
    assert "welcome-test" in text_output(console=console, panel=panel)
    metadata = list(panel.renderable.left.renderables)[1]
    branch_offset = metadata.plain.index("welcome-test")
    branch_style = metadata.get_style_at_offset(console=console, offset=branch_offset)
    label_style = metadata.get_style_at_offset(console=console, offset=metadata.plain.index("lsp  "))
    assert branch_style == label_style
    assert events == []
    console, panel, _, events = render_panel(settings=bound_ui_settings, workdir=tmp_path, width=118)
    assert "welcome-test" not in text_output(console=console, panel=panel)
    assert events == []


@pytest.mark.parametrize(("age", "expected"), [(0, "0m"), (60, "1m"), (3600, "1h"), (86400, "1d"), (-60, "0m")])
def test_compact_session_age(monkeypatch, age, expected):
    """Use compact ages and clamp future timestamps to the current minute"""
    monkeypatch.setattr(helpers.time, "time", lambda: 100000)
    assert helpers._format_relative_time(timestamp=100000 - age) == expected
