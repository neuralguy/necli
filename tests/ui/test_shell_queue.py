from types import SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput

from necli.infrastructure.configuration.ui import UiSettingsAdapter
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
    shell._input_height = lambda: 1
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


def test_queue_positions_summary_and_uniform_style():
    """Show the newest previews in FIFO order with a shared card style"""
    shell = queue_shell(messages=["first", "second", "third", "fourth", "fifth"])
    fragments = shell._queued_fragments()
    text = "".join(value for _style, value in fragments)
    assert "Queue" not in text
    assert "1 more queued message" in text
    assert "first" not in text
    assert text.index("│ 2  second") < text.index("│ 3  third") < text.index("│ 4  fourth") < text.index("│ 5  fifth")
    assert shell._queued_height() == 5
    assert [style for style, _text in fragments if style.startswith("class:queue.card") and "number" not in style] == [
        "class:queue.card", "class:queue.card", "class:queue.card", "class:queue.card",
    ]


@pytest.mark.parametrize("overlay,messages", [(None, []), (object(), ["waiting"])])
def test_queue_hidden_without_messages_or_under_overlay(overlay, messages):
    """Reserve no rows when there is no visible queue"""
    shell = queue_shell(messages=messages)
    shell.overlay = overlay
    assert shell._queued_fragments() == []
    assert shell._queued_height() == 0
    assert shell._queue_edit_hint() == ""


def test_queue_hint_localization_and_typing():
    """Describe newest-message recall and hide the hint while typing"""
    shell = queue_shell(messages=["waiting"])

    with use_ui_settings(settings=Settings(language="ru")):
        assert "Очередь" not in "".join(text for _style, text in shell._queued_fragments())
        assert shell._queue_edit_hint() == "↑ изменить последнее"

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
    assert sum(visible_width(s=text) for _style, text in fragments) <= 18


def test_queue_background_matches_theme_selection(tmp_path):
    """Use each configured theme's queue style for every queue fragment"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    themes = settings.get(key="ui.themes")
    assert themes
    shell = queue_shell(messages=["first", "second", "third", "fourth"])

    for theme in themes.values():
        owner = SimpleNamespace(ui=SimpleNamespace(settings=Settings()))
        owner.ui.settings.values = {"colors": theme["colors"], "terminal_styles": theme["terminal_styles"]}
        style = Shell._style(self=owner)
        expected = style.get_attrs_for_style_str(style_str="class:queue.card").bgcolor
        assert expected == theme["colors"]["bg_select"].lstrip("#")
        for fragment_style, _text in shell._queued_fragments():
            if "class:queue.card" in fragment_style:
                assert style.get_attrs_for_style_str(style_str=fragment_style).bgcolor == expected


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

        assert "│ 1  first" in rendered[0]
        assert "│ 4  fourth" in rendered[3]
        assert "queue.card" in screen.data_buffer[0][2].style
        assert style.get_attrs_for_style_str(
            style_str=screen.data_buffer[0][2].style
        ).bgcolor == style.get_attrs_for_style_str(
            style_str=screen.data_buffer[3][2].style
        ).bgcolor
