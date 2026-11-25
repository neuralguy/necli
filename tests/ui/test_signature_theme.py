from io import StringIO
from pathlib import Path
from unittest.mock import Mock
from xml.etree.ElementTree import fromstring

import pytest
from rich.console import Console
from rich.segment import ControlType
from rich.text import Text

from necli.core.models.tools import ToolResult
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui import prompt as prompt_module
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.renderer_primitives import create_background_row
from necli.interfaces.cli.ui.agent.tool_view import _compact_patch_preview
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.configuration.themes import get_active_theme_name, set_theme
from necli.interfaces.cli.ui.prompt import InputPrompt
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.cli.ui.text_layout import visible_width
from scripts.theme_showcase import ShowcaseSettings


@pytest.fixture
def settings(tmp_path: Path) -> UiSettingsAdapter:
    """Select the signature bundle through the real persisted theme owner"""
    adapter = UiSettingsAdapter(general=ShowcaseSettings(), file=tmp_path / "ui.toml")
    set_theme(name="necli", variant="dark", settings=adapter)
    return adapter


def test_theme_selection_preserves_persisted_override(settings, tmp_path: Path) -> None:
    """Preserve local preferences when selecting the theme."""
    settings.set_value(key="colors.warning", value="#ffffff")
    set_theme(name="necli", variant="dark", settings=settings)
    restored = UiSettingsAdapter(general=ShowcaseSettings(), file=tmp_path / "ui.toml")
    assert get_active_theme_name(settings=restored) == "necli"
    assert restored.get(key="colors.warning") == "#ffffff"


@pytest.mark.parametrize("text", ["hello", "first\nsecond", ""])
def test_submitted_prompt_background_includes_padding_and_timestamp(settings, monkeypatch, text) -> None:
    """Render full-width input padding and its right-aligned timestamp through the echo sink"""
    monkeypatch.setattr(target=prompt_module, name="_get_term_width", value=lambda: 40)
    prompt = InputPrompt.__new__(InputPrompt)
    prompt._settings = settings
    prompt._shell = None
    prompt._mode = "agent"
    prompt.pending_images = []
    rendered = prompt.render_echo(text=text, time_str="12:34:56")
    rows = rendered.splitlines()
    assert len(rows) == len(text.split("\n")) + 2
    assert Text.from_ansi(text=rows[0]).plain == " " * 40
    assert Text.from_ansi(text=rows[-1]).plain == " " * 32 + "12:34:56"
    for row in rows:
        parsed = Text.from_ansi(text=row)
        assert len(parsed.plain) == 40

    if text:
        prompt._diagnostics = None
        prompt._shell = Mock()
        prompt.echo_submitted(text=text, time_str="12:34:56")
        prompt._shell.print_block_raw.assert_called_once_with(text=rendered)
        prompt._shell.ensure_static_blank.assert_called_once_with()


@pytest.mark.parametrize("text", ["hello", "first\nsecond"])
def test_submitted_prompt_separates_scrollback_from_dynamic_area(settings, monkeypatch, text):
    """Leave one unstyled blank row after submitted input in terminal scrollback"""
    output = StringIO()
    monkeypatch.setattr(target=prompt_module.sys, name="__stdout__", value=output)
    shell = ShellOutputMixin()
    shell.app = None
    shell.term = Console(file=output, width=80, color_system=None)
    shell._static_tail_blank = True
    shell.mode = "agent"
    prompt = InputPrompt.__new__(InputPrompt)
    prompt._settings = settings
    prompt._shell = shell
    prompt._mode = "agent"
    prompt.pending_images = []
    prompt.echo_submitted(text=text, time_str="12:34:56")

    assert output.getvalue().endswith("\n\n")
    assert not output.getvalue().endswith("\n\n\n")
    assert Text.from_ansi(text=output.getvalue()).plain.splitlines()[-2].strip() == "12:34:56"
    assert shell.static_tail_blank()


@pytest.mark.parametrize("width", [20, 40, 80])
@pytest.mark.parametrize("text", ["x" * 161, "界" * 81, "e\u0301" * 161, "first\n" + "я" * 161])
def test_submitted_prompt_wrapped_rows_fill_background(settings, monkeypatch, width, text) -> None:
    """Fill every physical input row while preserving Unicode text and mode prefix"""
    monkeypatch.setattr(target=prompt_module, name="_get_term_width", value=lambda: width)
    prompt = InputPrompt.__new__(InputPrompt)
    prompt._settings = settings
    prompt._shell = None
    prompt._mode = "agent"
    prompt.pending_images = []
    rendered = prompt.render_echo(text=text, time_str="12:34:56")
    rows = [Text.from_ansi(text=row) for row in rendered.splitlines()]
    assert len(rows) > len(text.split("\n")) + 2
    assert "".join(row.plain.rstrip() for row in rows[1:-1]) == prompt._mode_prefix() + text.replace("\n", "")

    for row in rows:
        assert visible_width(s=row.plain) == width


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
@pytest.mark.parametrize("width", [58, 100])
def test_patch_context_occurrences(settings, monkeypatch, mode: str, width: int) -> None:
    """Preserve context on both sides through terminal ANSI rendering"""
    settings.set_value(key="diff.mode", value=mode)
    console = Console(width=width)
    monkeypatch.setattr(target=tool_view, name="console", value=console)
    source = ["def process():", "    value = 2", "    return value"]

    with use_ui_settings(settings=settings):
        rows = _compact_patch_preview(
            args={"path": "sample.py"},
            result=ToolResult(
                name="patch_file", status="ok", output="saved",
                patch_changes=[{
                    "old_start": 2, "new_start": 2,
                    "old_lines": ["    value = 1"], "new_lines": [source[1]],
                    "before_start": 1, "before_new_start": 1,
                    "before_lines": [source[0]],
                    "after_old_start": 3, "after_new_start": 3,
                    "after_lines": [source[2]],
                }],
            ),
        )
        rendered = [
            Text.from_ansi(text=RichBridge().to_ansi(renderable=row, width=width))
            for row in rows
        ]

    for token in ("def", "return"):
        row = next(row for row in rendered if token in row.plain)
        start = 0
        occurrences = 0

        while token in row.plain[start:]:
            offset = row.plain.index(token, start)
            start = offset + len(token)
            occurrences += 1

        if mode == "side_by_side" and width >= 72:
            assert occurrences == 2
        else:
            assert occurrences == 1


def test_background_erase_is_nonprinting_and_keeps_terminal_sequence(settings) -> None:
    """Preserve terminal erase behavior without treating ANSI controls as visible text"""
    console = Console(file=StringIO(), force_terminal=True, color_system="truecolor", record=True, width=100)

    with use_ui_settings(settings=settings):
        renderable = create_background_row(
            prefix=Text(text="  ⎿ "), text=Text(text="source"), width=20, console=console,
        )

    controls = [segment for segment in renderable.segments if segment.control]
    assert len(controls) == 1
    assert controls[0].control == ((ControlType.ERASE_IN_LINE, 0),)
    assert controls[0].cell_length == 0
    console.print(renderable)
    assert "\x1b[0K" in console.file.getvalue()
    assert "\x1b" not in console.export_text(clear=False)
    assert fromstring(text=console.export_svg(clear=False)).tag.endswith("svg")
