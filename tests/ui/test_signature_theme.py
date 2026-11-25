from io import StringIO
from pathlib import Path
from unittest.mock import Mock
from xml.etree.ElementTree import fromstring

import pytest
from pygments.token import string_to_tokentype
from rich.color import Color
from rich.console import Console
from rich.segment import ControlType
from rich.style import Style
from rich.text import Text

from necli.core.models.tools import ToolResult
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus.git import _render_diff
from necli.interfaces.cli.ui import prompt as prompt_module
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.renderer_primitives import create_background_row
from necli.interfaces.cli.ui.agent.tool_view import _compact_patch_preview
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.configuration.themes import get_active_theme_name, set_theme
from necli.interfaces.cli.ui.prompt import InputPrompt
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.syntax import highlight_lines, syntax_theme
from necli.interfaces.cli.ui.text_layout import visible_width
from scripts.theme_showcase import ShowcaseSettings, render_showcase


def luminance(*, color: str) -> float:
    """Calculate WCAG relative luminance from sRGB channels"""
    channels = []

    for channel in Color.parse(color=color).get_truecolor():
        value = channel / 255

        if value <= 0.04045:
            channels.append(value / 12.92)
        else:
            channels.append(((value + 0.055) / 1.055) ** 2.4)

    return sum(value * weight for value, weight in zip(channels, (0.2126, 0.7152, 0.0722), strict=True))


def contrast(*, foreground: str, background: str) -> float:
    """Measure a foreground/background luminance ratio"""
    values = [luminance(color=foreground), luminance(color=background)]
    return (max(values) + 0.05) / (min(values) + 0.05)


@pytest.fixture
def settings(tmp_path: Path) -> UiSettingsAdapter:
    """Select the signature bundle through the real persisted theme owner"""
    adapter = UiSettingsAdapter(general=ShowcaseSettings(), file=tmp_path / "ui.toml")
    set_theme(name="necli", settings=adapter)
    return adapter


def test_signature_inventory_and_override_persistence(settings, tmp_path: Path) -> None:
    """Cover every base color and syntax token without replacing local preferences"""
    settings.set_value(key="colors.warning", value="#ffffff")
    set_theme(name="necli", settings=settings)
    restored = UiSettingsAdapter(general=ShowcaseSettings(), file=tmp_path / "ui.toml")
    assert get_active_theme_name(settings=restored) == "necli"
    assert restored.get(key="colors.accent") == "#64dfc3"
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
    expected_bg = Color.parse(color=settings.get(key="colors.bg_input"))
    console = Console(width=40)

    for row in rows:
        parsed = Text.from_ansi(text=row)
        assert len(parsed.plain) == 40

        for offset in range(40):
            assert parsed.get_style_at_offset(console=console, offset=offset).bgcolor == expected_bg

    assert luminance(color=settings.get(key="colors.bg_input")) > luminance(color=settings.get(key="colors.bg_code"))

    if text:
        prompt._diagnostics = None
        prompt._shell = Mock()
        prompt.echo_submitted(text=text, time_str="12:34:56")
        prompt._shell.print_block_raw.assert_called_once_with(rendered)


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
    expected_bg = Color.parse(color=settings.get(key="colors.bg_input"))
    console = Console(width=width)
    assert len(rows) > len(text.split("\n")) + 2
    assert "".join(row.plain.rstrip() for row in rows[1:-1]) == prompt._mode_prefix() + text.replace("\n", "")

    for row in rows:
        assert visible_width(s=row.plain) == width

        for offset in range(len(row.plain)):
            assert row.get_style_at_offset(console=console, offset=offset).bgcolor == expected_bg


def test_signature_text_and_syntax_contrast(settings) -> None:
    """Keep readable text on normal, selected, reasoning and tinted diff surfaces"""
    colors = settings.get(key="colors")

    for background in ("bg_output", "bg_code", "bg_input", "bg_select", "bg_thinking"):
        for foreground in (
            "fg_primary", "dim_text", "dim_alt", "accent", "success", "warning",
            "error", "info", "magenta", "purple",
        ):
            assert contrast(foreground=colors[foreground], background=colors[background]) >= 4.5, (foreground, background)

    for role in ("add", "del"):
        assert contrast(foreground=colors[f"diff_{role}_fg"], background=colors[f"diff_{role}_bg"]) >= 4.5

    with use_ui_settings(settings=settings):
        configured = syntax_theme()

        for token in settings.get(key="syntax.tokens"):
            token_style = configured.get_style_for_token(token_type=string_to_tokentype(s=token))

            if token_style.color is None:
                continue

            for background in ("bg_code", "bg_thinking", "bg_select", "diff_del_bg", "diff_add_bg"):
                assert contrast(foreground=token_style.color.name, background=colors[background]) >= 4.5, (token, background)

    for name in ("secondary", "thought", "maintenance", "timer"):
        style = Style.parse(style_definition=settings.get(key=f"styles.{name}"))
        assert not style.dim
        assert style.color is not None


@pytest.mark.parametrize("width", [58, 100])
def test_real_showcase_handles_normal_and_error_states(settings, width: int) -> None:
    """Exercise actual rendering with isolated settings and no model or tool execution"""
    output = StringIO()
    console = Console(
        file=output, width=width, force_terminal=True, color_system="truecolor",
        record=True, style=settings.get(key="styles.plain"),
    )
    render_showcase(console=console, settings=settings, theme="necli")
    rendered = output.getvalue()
    plain = Text.from_ansi(text=rendered).plain

    for text in ("THEME LAB", "Connection refused", "Review palette", "Thinking", "Plan", "MENU / INPUT", "BUILT-IN THEME PREVIEW"):
        assert text in plain

    assert "38;2;100;223;195" in rendered
    assert "48;2;38;57;74" in rendered
    assert fromstring(text=console.export_svg(clear=False)).tag.endswith("svg")


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
def test_patch_and_git_share_diff_palette(settings, mode: str) -> None:
    """Use the same palette in both renderers despite legacy patch overrides"""
    settings.set_value(key="diff.mode", value=mode)

    for key in ("bg_delete", "bg_add", "fg_delete", "fg_add"):
        settings.set_value(key=f"diff_colors.{key}", value="#010203")

    console = Console(width=100)

    with use_ui_settings(settings=settings):
        patch_rows = _compact_patch_preview(
            args={"path": "sample.txt"},
            result=ToolResult(
                name="patch_file", status="ok", output="saved",
                patch_changes=[{
                    "old_start": 1, "new_start": 1,
                    "old_lines": ["old value"], "new_lines": ["new value"],
                }],
            ),
        )
        git_rows = _render_diff(
            raw="@@ -1 +1 @@\n-old value\n+new value\n", path="sample.txt",
            bridge=RichBridge(), width=100, diagnostics=Mock(),
        )

    for source, marker, role in (("old value", "-", "del"), ("new value", "+", "add")):
        expected_bg = Color.parse(color=settings.get(key=f"colors.diff_{role}_bg"))
        expected_fg = Color.parse(color=settings.get(key=f"colors.diff_{role}_fg"))

        for rows in (patch_rows, [Text.from_ansi(text=row) for row in git_rows]):
            row = next(row for row in rows if source in row.plain)
            body_style = row.get_style_at_offset(console=console, offset=row.plain.index(source))
            marker_style = row.get_style_at_offset(console=console, offset=row.plain.index(marker))
            assert body_style.bgcolor == expected_bg
            assert marker_style.color == expected_fg


@pytest.mark.parametrize("mode", ["inline", "side_by_side"])
@pytest.mark.parametrize("width", [58, 100])
def test_patch_context_preserves_syntax_colors(settings, monkeypatch, mode: str, width: int) -> None:
    """Keep syntax colors on both context sides through terminal ANSI rendering"""
    settings.set_value(key="diff.mode", value=mode)
    console = Console(width=width)
    monkeypatch.setattr(target=tool_view, name="console", value=console)
    source = ["def process():", "    value = 2", "    return value"]

    with use_ui_settings(settings=settings):
        expected = highlight_lines(lines=source, lexer="python")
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

    for index, token in ((0, "def"), (2, "return")):
        expected_style = expected[index].get_style_at_offset(
            console=console, offset=source[index].index(token),
        )
        row = next(row for row in rendered if token in row.plain)
        start = 0
        occurrences = 0

        while token in row.plain[start:]:
            offset = row.plain.index(token, start)
            actual_style = row.get_style_at_offset(console=console, offset=offset)
            assert actual_style.color == expected_style.color
            assert actual_style.bgcolor == expected_style.bgcolor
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
    assert "\x1b[48;2;25;37;48m\x1b[0K\x1b[0m" in console.file.getvalue()
    assert "\x1b" not in console.export_text(clear=False)
    assert fromstring(text=console.export_svg(clear=False)).tag.endswith("svg")
