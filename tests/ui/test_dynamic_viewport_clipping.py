from io import StringIO
from types import MethodType, SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.buffer import CompletionState
from prompt_toolkit.completion import Completion
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.text import Text

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.rendering import RichBridge, ansi_rows, clip_ansi_tail
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from tests.ui.test_activity_navigation_layout import ActivityShell


@pytest.fixture(autouse=True)
def appearance(tmp_path):
    """Bind isolated production appearance settings"""
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda *, key, default=None: default), file=tmp_path / "ui.toml")

    with use_ui_settings(settings=settings):
        yield settings


class ClipShell(ShellOutputMixin):
    """Exercise dynamic clipping with the production bridge and a fixed viewport"""

    def __init__(self, *, settings, width, budget):
        """Initialize only the dependencies needed by dynamic output"""
        self.width = width
        self.budget = budget
        self.overlay = None
        self._dynamic = {}
        self._dynamic_order = []
        self._dynamic_version = 0
        self.app = None
        self._dyn_cache = None
        self._static_tail_blank = True
        self.ui = SimpleNamespace(settings=settings)
        self.bridge = RichBridge()

    def _width(self):
        """Return the actual viewport width"""
        return self.width

    def _term_rows(self):
        """Return a fixed terminal height"""
        return 24

    def _dynamic_row_budget(self):
        """Return the fixed dynamic row budget"""
        return self.budget

    def invalidate(self):
        """Accept redraw requests without an interactive application"""
        pass


def test_clip_ansi_tail_keeps_last_rows_and_counts_dropped():
    """Keep the tail rows of a plain block and report the dropped count"""
    assert clip_ansi_tail("a\nb\nc\nd", 2) == ("c\nd", 2)
    assert clip_ansi_tail("a\nb", 4) == ("a\nb", 0)


def test_clip_ansi_tail_carries_open_graphic_state():
    """Reopen a color left active by the clipped-off rows"""
    assert clip_ansi_tail("\x1b[31mred one\nred two\nplain", 1) == ("\x1b[31mplain", 2)


def test_clip_ansi_tail_skips_state_after_reset():
    """Drop the graphic state when the clipped rows end with a reset"""
    assert clip_ansi_tail("\x1b[31mred\x1b[0m\nplain", 1) == ("plain", 1)


def test_dynamic_zone_clips_to_budget_with_hidden_indicator(appearance):
    """Clip a tall dynamic zone to the budget and show the hidden-row count"""
    shell = ClipShell(settings=appearance, width=80, budget=5)
    shell.set_dynamic(key="block", renderable=Text(text="\n".join(f"row {index}" for index in range(12))))
    body = shell._dynamic_ansi()

    assert ansi_rows(s=body) == 5
    assert tr(key="shell.more_lines", n=8) in body
    assert "row 11" in body
    assert "row 7" not in body


def test_dynamic_zone_passes_through_when_content_fits(appearance):
    """Leave short dynamic content untouched without a hidden-row indicator"""
    shell = ClipShell(settings=appearance, width=80, budget=10)
    shell.set_dynamic(key="block", renderable=Text(text="one\ntwo"))

    assert shell._dynamic_ansi() == "one\ntwo"


def test_dynamic_zone_hidden_when_budget_is_exhausted(appearance):
    """Render nothing when fixed layout parts consume the whole terminal"""
    shell = ClipShell(settings=appearance, width=80, budget=0)
    shell.set_dynamic(key="block", renderable=Text(text="row"))

    assert shell._dynamic_ansi() == ""


def test_dynamic_zone_single_budget_row_shows_last_row(appearance):
    """Show only the last row when a single budget row remains"""
    shell = ClipShell(settings=appearance, width=80, budget=1)
    shell.set_dynamic(key="block", renderable=Text(text="first\nlast"))

    assert shell._dynamic_ansi() == "last"


def test_dynamic_clip_refreshes_on_next_frame(appearance):
    """Re-clip the dynamic zone on the next frame after the budget shrinks"""
    shell = ClipShell(settings=appearance, width=80, budget=9)
    shell.app = SimpleNamespace(render_counter=1)
    shell.set_dynamic(key="block", renderable=Text(text="\n".join(f"row {index}" for index in range(12))))
    assert ansi_rows(s=shell._dynamic_ansi()) == 9

    shell.budget = 5
    shell.app.render_counter += 1
    assert ansi_rows(s=shell._dynamic_ansi()) == 5


def test_dynamic_row_budget_subtracts_fixed_layout_rows():
    """Reserve every fixed layout row from the dynamic viewport budget"""

    class LayoutShell(ShellLayoutMixin):
        """Provide fixed layout row counts for the budget formula"""

        def _term_rows(self):
            """Return the fixed terminal height"""
            return 24

        def _top_gap_rows(self):
            """Return the fixed gap height"""
            return 1

        def _queued_height(self):
            """Return the fixed queued height"""
            return 2

        def _frame_height(self):
            """Return the fixed frame height"""
            return 1

        def _status_height(self):
            """Return the reserved status-row height"""
            return 1

        def _input_height(self):
            """Return the fixed input height"""
            return 3

        def _mascot_answer_height(self):
            """Return the fixed mascot answer height"""
            return 0

        def _overlay_height(self):
            """Return the fixed overlay height"""
            return 0

        def _below_height(self):
            """Return the fixed below height"""
            return 4

    assert LayoutShell()._fixed_layout_rows() == 13
    assert LayoutShell()._dynamic_row_budget() == 11


async def test_input_stays_visible_as_terminal_shrinks_and_grows(appearance):
    """Keep the focused draft and cursor on screen down to one terminal cell"""
    shell = ActivityShell(count=4, kind="task", settings=appearance)
    shell._queued_messages = ["Waiting message"]
    draft = "\n".join(["First line", *[f"Draft line {index}" for index in range(8)], "Z"])
    shell.input_buffer.text = draft
    shell.input_buffer.cursor_position = len(draft) - 1
    size = Size(rows=32, columns=80)
    shell._width = lambda: size.columns
    shell._term_rows = lambda: size.rows
    output = Vt100_Output(stdout=StringIO(), get_size=lambda: size, enable_cpr=False)

    with create_pipe_input() as pipe:
        app = Application(layout=shell.layout, input=pipe, output=output)
        shell.app = app

        with set_app(app=app):
            for size, expected_rows in [
                (Size(rows=32, columns=80), 10),
                (Size(rows=12, columns=18), 4),
                (Size(rows=2, columns=18), 1),
                (Size(rows=1, columns=1), 1),
                (Size(rows=32, columns=80), 10),
            ]:
                app.render_counter += 1
                app.renderer.render(app=app, layout=shell.layout)
                screen = app.renderer._last_screen
                assert shell.input_window in shell.layout.visible_windows
                assert shell.input_window.render_info.window_height == expected_rows
                assert screen.show_cursor
                cursor = screen.get_cursor_position(shell.input_window)
                assert 0 <= cursor.y < size.rows
                assert 0 <= cursor.x < size.columns
                assert screen.data_buffer[cursor.y][cursor.x].char == "Z"
                assert shell.input_buffer.text == draft
                assert shell.input_buffer.cursor_position == len(draft) - 1

                if size.rows == 32:
                    rendered = "\n".join(
                        "".join(screen.data_buffer[y][x].char for x in range(size.columns))
                        for y in range(screen.height)
                    )
                    assert "Waiting message" in rendered
                    assert "activity 0" in rendered
                    assert "First line" in rendered

            await app.cancel_and_wait_for_background_tasks()


@pytest.mark.parametrize("rows, columns", [(24, 80), (12, 40)])
async def test_overflow_keeps_completion_menu_visible_after_resize(appearance, rows, columns):
    """Reserve completion candidates while a long dynamic block fills the terminal"""
    shell = ActivityShell(count=0, kind="task", settings=appearance)
    size = Size(rows=rows, columns=columns)
    shell._width = lambda: size.columns
    shell._term_rows = lambda: size.rows
    shell._dynamic_ansi = MethodType(ShellOutputMixin._dynamic_ansi, shell)
    shell._dynamic_order = []
    shell._dynamic_version = 0
    shell._dyn_cache = None
    shell._static_tail_blank = True
    shell.bridge = RichBridge()
    shell.set_dynamic(key="block", renderable=Text(text="\n".join(f"ROW_{index:03d}" for index in range(100))))
    output = Vt100_Output(stdout=StringIO(), get_size=lambda: size, enable_cpr=False)

    with create_pipe_input() as pipe:
        app = Application(layout=shell.layout, input=pipe, output=output)
        shell.app = app

        with set_app(app=app):
            app.renderer.render(app=app, layout=shell.layout)
            initial_budget = shell._dynamic_row_budget()
            assert shell.input_window.render_info is not None
            shell.input_buffer.text = "/h"
            shell.input_buffer.complete_state = CompletionState(
                original_document=shell.input_buffer.document,
                completions=[Completion(text="/help", start_position=-2)],
            )

            for size in [size, Size(rows=12, columns=40), Size(rows=30, columns=100)]:
                app.render_counter += 1
                app.renderer.render(app=app, layout=shell.layout)
                assert shell._menu_max_height() > 0
                assert shell.input_window.render_info is not None
                assert app.renderer._last_screen.height <= size.rows
                screen = app.renderer._last_screen
                rendered = "\n".join(
                    "".join(screen.data_buffer[y][x].char for x in range(size.columns))
                    for y in range(screen.height)
                )
                assert "/help" in rendered
                assert "ROW_099" in rendered

            for size in (Size(rows=1, columns=2), Size(rows=30, columns=7)):
                app.render_counter += 1
                app.renderer.render(app=app, layout=shell.layout)
                assert shell.input_window in shell.layout.visible_windows
                assert shell._menu_max_height() == 0
                assert shell.input_buffer.complete_state.completions[0].text == "/help"

            size = Size(rows=rows, columns=columns)
            shell.input_buffer.complete_state = None
            app.render_counter += 1
            app.renderer.render(app=app, layout=shell.layout)
            assert shell._dynamic_row_budget() == initial_budget
            assert shell._menu_max_height() == 0
            await app.cancel_and_wait_for_background_tasks()
