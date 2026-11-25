from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.color import Color

from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.commands.git_status import _visible_len
from necli.interfaces.cli.ui.constants import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
)
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.formatting import progress_bar
from necli.interfaces.cli.ui.prompt import separator_fragments
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization


@pytest.mark.parametrize(("current", "total", "filled"), [
    (0, 1_000_000, 1),
    (10_000, 1_000_000, 1),
    (49_999, 1_000_000, 1),
    (50_000, 1_000_000, 2),
    (99_999, 1_000_000, 2),
    (100_000, 1_000_000, 3),
    (149_999, 1_000_000, 3),
    (150_000, 1_000_000, 4),
    (299_999, 1_000_000, 4),
    (300_000, 1_000_000, 5),
    (499_999, 1_000_000, 5),
    (500_000, 1_000_000, 6),
    (649_999, 1_000_000, 6),
    (650_000, 1_000_000, 7),
    (799_999, 1_000_000, 7),
    (800_000, 1_000_000, 8),
    (899_999, 1_000_000, 8),
    (900_000, 1_000_000, 9),
    (999_999, 1_000_000, 9),
    (1_000_000, 1_000_000, 10),
    (2_000_000, 1_000_000, 10),
    (-10, 1_000_000, 1),
    (10, 0, 1),
    (10, -1, 1),
])
def test_context_fill_uses_usage_thresholds(bound_ui_settings, current, total, filled):
    """Activate segments at usage thresholds and clamp out-of-range usage"""
    settings = bound_ui_settings
    bar = progress_bar(current=current, total=total, width=10)
    marked_filled, empty = bar.split(sep=BAR_FILLED_END + BAR_EMPTY_START)
    plain_filled = "".join(
        text for _, text in to_formatted_text(value=ANSI(value=marked_filled.removeprefix(BAR_FILLED_START)))
    )
    assert plain_filled == settings.get(key="symbols.progress_filled") * filled
    assert empty == settings.get(key="symbols.progress_empty") * (10 - filled) + BAR_EMPTY_END
    assert _visible_len(value=bar) == _visible_len(value=plain_filled + empty.removesuffix(BAR_EMPTY_END))
    assert "\x1b" not in empty


@pytest.mark.parametrize("width", [0, -1])
def test_nonpositive_bar_width_has_no_visible_output(bound_ui_settings, width):
    """Preserve the empty protocol envelope when no segments fit"""
    assert progress_bar(current=50, total=100, width=width) == (
        BAR_FILLED_START + BAR_FILLED_END + BAR_EMPTY_START + BAR_EMPTY_END
    )


@pytest.mark.parametrize("variant", ["dark", "light"])
@pytest.mark.parametrize(("current", "start_role", "end_role", "blend"), [
    (0, "success", "warning", 0.2),
    (25, "success", "warning", 0.8),
    (30, "success", "warning", 1.0),
    (80, "warning", "error", 0.6),
    (100, "warning", "error", 1.0),
])
def test_context_color_uses_filled_fraction_and_theme(
    bound_ui_settings, variant, current, start_role, end_role, blend,
):
    """Interpolate the active palette according to the visible filled fraction"""
    settings = bound_ui_settings
    settings.set_value(key="variant", value=variant)
    start = Color.parse(color=settings.get(key=f"colors.{start_role}")).get_truecolor()
    end = Color.parse(color=settings.get(key=f"colors.{end_role}")).get_truecolor()
    red, green, blue = (
        round(start_channel + (end_channel - start_channel) * blend)
        for start_channel, end_channel in zip(start, end, strict=True)
    )
    bar = progress_bar(current=current, total=100, width=10)
    encoded = bar.removeprefix(BAR_FILLED_START).split(sep=BAR_FILLED_END)[0]
    plain = "".join(text for _, text in to_formatted_text(value=ANSI(value=encoded)))
    assert encoded == f"\x1b[38;2;{red};{green};{blue}m{plain}\x1b[0m"


def test_context_color_changes_only_when_filled_fraction_changes(bound_ui_settings):
    """Keep one color within each threshold interval and change it at the next step"""
    styles = []
    filled_text = []

    for current, width in ((50, 10), (50, 100), (51, 10), (65, 10)):
        bar = progress_bar(current=current, total=100, width=width)
        encoded = bar.removeprefix(BAR_FILLED_START).split(sep=BAR_FILLED_END)[0]
        fragments = to_formatted_text(value=ANSI(value=encoded))
        styles.append({style for style, text in fragments if text})
        filled_text.append("".join(text for _, text in fragments))

    assert len(styles[0]) == 1
    assert styles[0] == styles[1]
    assert styles[0] == styles[2]
    assert styles[0] != styles[3]
    assert filled_text[0] == filled_text[2]
    assert progress_bar(current=101, total=100) == progress_bar(current=100, total=100)


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [10_000, 300_000, 500_000, 900_000, 1_000_000])
async def test_live_and_replay_status_keep_one_color_without_raw_escapes(bound_ui_settings, tmp_path, current):
    """Render context through the real terminal layout and replay fragment path"""
    settings = bound_ui_settings
    settings.set_value(key="mascot.enabled", value=False)
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    shell = Shell(
        working_dir=str(tmp_path), ui=ui, slash_commands=[], history_path=tmp_path / "history",
        log_debug=Mock(), log_warning=Mock(), atomic_write=atomic_write_text,
    )
    status = progress_bar(current=current, total=1_000_000) + f" {current}/1000000"
    shell.set_status(text=status)
    live = shell._status_fragments()
    replay = separator_fragments(status_text=status)
    live_bar = [(style.removeprefix("class:bar-filled "), text) for style, text in live if "class:bar-filled" in style]
    replay_bar = [(style.removeprefix("class:bar-filled "), text) for style, text in replay if "class:bar-filled" in style]
    assert live_bar == replay_bar
    assert len({style for style, _ in live_bar}) == 1
    assert all("\x1b" not in text and "\x00" not in text for _, text in live + replay)
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=24, columns=120), enable_cpr=False,
    )

    with create_pipe_input() as pipe:
        app = Application(
            layout=shell.layout, key_bindings=shell.kb, input=pipe, output=output,
            color_depth=ColorDepth.DEPTH_24_BIT,
        )
        shell.app = app

        with set_app(app=app):
            try:
                app.renderer.render(app=app, layout=shell.layout)
                screen = app.renderer._last_screen
                cells = [
                    char for row in screen.data_buffer.values() for char in row.values()
                    if "class:bar-filled" in char.style
                ]
                assert "".join(char.char for char in cells) == "".join(text for _, text in live_bar)
                assert len({char.style for char in cells}) == 1
                assert "".join(
                    char.char for row in screen.data_buffer.values() for char in row.values()
                    if "class:status" in char.style
                ).strip() == f"{current}/1000000"
            finally:
                await app.cancel_and_wait_for_background_tasks()
