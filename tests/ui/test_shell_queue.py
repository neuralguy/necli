from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui import shell_output
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, use_ui_settings
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.cli.ui.text_layout import visible_width


class Settings:
    """Provide owned presentation settings without persistence"""

    def __init__(self, *, language="en"):
        """Store the language for a rendering check"""
        self.values = {"language": language}

    def get(self, *, key, default=None):
        """Read a presentation setting"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Update an owned runtime setting"""
        self.values[key] = value


@pytest.fixture(autouse=True)
def appearance(tmp_path):
    """Bind isolated production appearance settings"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    with use_ui_settings(settings=settings):
        yield settings


def queue_shell(*, messages, width=60, rows=40):
    """Create a queue renderer with fixed terminal dimensions"""
    shell = ShellOutputMixin()
    shell.overlay = None
    shell.ui = SimpleNamespace(settings=current_ui_settings())
    shell._queued_messages = messages
    shell.input_buffer = Buffer()
    shell._width = lambda: width
    shell._term_rows = lambda: rows
    shell._desired_input_height = lambda: 1
    shell._below_height = lambda: 0
    return shell


@pytest.mark.parametrize("width", [1, 4, 12, 40, 80])
@pytest.mark.parametrize("count", [1, 2, 3, 5, 12])
def test_queue_rows_fit_terminal_and_match_height(width, count):
    """Keep previews and summary within the measured terminal width"""
    shell = queue_shell(messages=["多字 e\u0301\nдлинное сообщение " * 8] * count, width=width)
    fragments = shell._queued_fragments()
    lines = "".join(text for _style, text in fragments).split("\n")
    assert len(lines) == shell._queued_height()
    assert all(visible_width(s=line) <= width for line in lines)
    assert len({visible_width(s=line) for line in lines[-min(count, shell._queued_capacity()):]}) == 1


@pytest.mark.parametrize("rows,capacity", [(12, 3), (40, 4)])
def test_queue_capacity_reuses_header_row(rows, capacity):
    """Use the removed header row for one additional preview"""
    shell = queue_shell(messages=["waiting"] * 5, rows=rows)
    assert shell._queued_capacity() == capacity
    assert shell._queued_height() == capacity + 1


def test_queue_displays_newest_messages_in_fifo_order():
    """Show the newest previews in FIFO order"""
    shell = queue_shell(messages=["first", "second", "third", "fourth", "fifth"])
    fragments = shell._queued_fragments()
    text = "".join(value for _style, value in fragments)
    assert "1 more queued message" in text
    assert "first" not in text
    assert text.index("second") < text.index("third") < text.index("fourth") < text.index("fifth")
    assert shell._queued_height() == 5


@pytest.mark.parametrize("overlay,messages", [(None, []), (object(), ["waiting"])])
def test_queue_hidden_without_messages_or_under_overlay(overlay, messages):
    """Reserve no rows when there is no visible queue"""
    shell = queue_shell(messages=messages)
    shell.overlay = overlay
    assert shell._queued_fragments() == []
    assert shell._queued_height() == 0
    assert shell._queue_edit_hint() == ""


def test_unchanged_queue_reuses_previews(monkeypatch):
    """Avoid clipping unchanged messages across repeated queue renders"""
    shell = queue_shell(messages=["waiting message " * 100] * 5)
    clip = Mock(wraps=shell_output.clip_visible)
    monkeypatch.setattr(shell_output, "clip_visible", clip)
    expected = shell._queued_fragments()
    assert clip.call_count > 0
    clip.reset_mock()

    for _ in range(3):
        assert shell._queued_fragments() == expected

    clip.assert_not_called()
    shell.invalidate = Mock()
    shell.set_queued_messages(messages=list(shell._queued_messages))
    shell.invalidate.assert_not_called()
    assert shell._queued_fragments() == expected
    clip.assert_not_called()


@pytest.mark.parametrize("change", [
    "append", "remove", "edit", "width", "rows", "desired_input_height", "below_height",
    "vertical", "ellipsis", "language", "overlay", "empty",
])
def test_queue_cache_tracks_render_inputs(change, appearance, monkeypatch):
    """Match a fresh render after changing each queue rendering input"""
    shell = queue_shell(messages=[f"message {index} " * 20 for index in range(5)])
    previous = shell._queued_fragments()
    shell.invalidate = Mock()

    if change == "append":
        shell.set_queued_messages(messages=[*shell._queued_messages, "new message"])
    elif change == "remove":
        shell.set_queued_messages(messages=shell._queued_messages[1:])
    elif change == "edit":
        shell._queued_messages[-1] = "edited message"
    elif change == "width":
        shell._width = lambda: 20
    elif change == "rows":
        shell._term_rows = lambda: 12
    elif change == "desired_input_height":
        shell._desired_input_height = lambda: 12
    elif change == "below_height":
        shell._below_height = lambda: 12
    elif change == "vertical":
        appearance.set_value(key="symbols.vertical", value="!")
    elif change == "ellipsis":
        appearance.set_value(key="symbols.ellipsis", value="...")
    elif change == "language":
        appearance.set_value(key="language", value="ru")
    elif change == "overlay":
        shell.overlay = object()
    elif change == "empty":
        shell.set_queued_messages(messages=[])

    reference = queue_shell(
        messages=list(shell._queued_messages), width=shell._width(), rows=shell._term_rows(),
    )
    reference._desired_input_height = shell._desired_input_height
    reference._below_height = shell._below_height
    reference.overlay = shell.overlay
    expected = reference._queued_fragments()
    assert expected != previous
    clip = Mock(wraps=shell_output.clip_visible)
    monkeypatch.setattr(shell_output, "clip_visible", clip)
    assert shell._queued_fragments() == expected
    assert shell._queued_height() == reference._queued_height()
    clip.reset_mock()
    assert shell._queued_fragments() == expected
    clip.assert_not_called()
    shell.overlay = None
    reference.overlay = None
    assert shell._queued_fragments() == reference._queued_fragments()


@pytest.mark.parametrize("count,height", [(0, 0), (1, 1), (4, 4), (5, 5), (100, 5)])
def test_queue_height_does_not_prepare_previews(count, height, monkeypatch):
    """Measure queue height without allocating or translating visible message rows"""
    shell = queue_shell(messages=["waiting"] * count)
    visible = Mock(side_effect=AssertionError("Height must not prepare previews"))
    monkeypatch.setattr(shell, "_visible_queued_messages", visible)
    assert shell._queued_height() == height
    visible.assert_not_called()


def test_queue_hint_hidden_while_typing():
    """Hide the queue hint while typing"""
    shell = queue_shell(messages=["waiting"])
    assert shell._queue_edit_hint()
    shell.input_buffer.text = "draft"
    assert shell._queue_edit_hint() == ""


def test_queue_hint_fits_remaining_prompt_width(appearance):
    """Clip the hint after reserving the mode label and input arrow"""
    shell = ShellLayoutMixin()
    shell.overlay = None
    shell.mode = "agent"
    shell.ui = SimpleNamespace(settings=appearance)
    shell._width = lambda: 18
    shell._queue_edit_hint = lambda: "↑ edit newest"
    fragments = shell._prompt_fragments()
    assert sum(visible_width(s=text) for _style, text in fragments) < 18

    shell._width = lambda: 1
    assert shell._prompt_fragments() == []


def test_queue_renders_through_prompt_toolkit_screen(tmp_path):
    """Exercise the actual toolkit renderer with numbered queue rows"""
    shell = queue_shell(messages=["first", "second", "third", "fourth"])
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    owner = SimpleNamespace(ui=SimpleNamespace(settings=settings))
    style = Shell._style(self=owner)

    with create_pipe_input() as terminal_input:
        app = Application(
            layout=Layout(container=Window(
                content=FormattedTextControl(text=shell._queued_fragments),
                height=shell._queued_height,
                wrap_lines=False,
            )),
            input=terminal_input,
            output=DummyOutput(),
            style=style,
        )
        app.renderer.render(app=app, layout=app.layout)
        screen = app.renderer.last_rendered_screen
        assert screen is not None
        rendered = []

        for row in range(shell._queued_height()):
            rendered.append("".join(screen.data_buffer[row][column].char for column in range(60)))

        assert "first" in rendered[0]
        assert "fourth" in rendered[3]


def test_queue_cache_updates_across_toolkit_frames(monkeypatch):
    """Reuse previews between real frames and display newly queued content"""
    shell = queue_shell(messages=["first", "second"])
    shell.invalidate = Mock()
    clip = Mock(wraps=shell_output.clip_visible)
    monkeypatch.setattr(shell_output, "clip_visible", clip)

    with create_pipe_input() as terminal_input:
        app = Application(
            layout=Layout(container=Window(
                content=FormattedTextControl(text=shell._queued_fragments),
                height=shell._queued_height,
                wrap_lines=False,
            )),
            input=terminal_input,
            output=DummyOutput(),
        )

        with set_app(app=app):
            app.render_counter += 1
            app.renderer.render(app=app, layout=app.layout)
            assert clip.call_count > 0
            clip.reset_mock()
            app.render_counter += 1
            app.renderer.render(app=app, layout=app.layout)
            clip.assert_not_called()
            shell.set_queued_messages(messages=["replacement"])
            shell.invalidate.assert_called_once_with()
            app.render_counter += 1
            app.renderer.render(app=app, layout=app.layout)
            assert clip.call_count > 0
            screen = app.renderer.last_rendered_screen
            assert screen is not None
            text = "".join(screen.data_buffer[0][column].char for column in range(60))
            assert "replacement" in text
            assert "first" not in text
            assert shell._queued_height() == 1
