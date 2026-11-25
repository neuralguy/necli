from io import StringIO
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.styles import Style
from rich.text import Text

from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.rows import RowGroup
from necli.interfaces.cli.ui.shell_keys import ShellKeyBindings
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


@pytest.mark.parametrize("static_tail_blank", [False, True])
@pytest.mark.parametrize("other_dynamic", [False, True])
def test_working_has_one_blank_row_after_static(static_tail_blank, other_dynamic):
    """Separate Working from preceding output without changing plan spacing"""
    shell = ShellOutputMixin()
    shell.app = None
    shell.overlay = None
    shell._dynamic = {"working": Text("Working"), "plan": Text("Plan")}
    shell._dynamic_order = ["working", "plan"]
    shell._dynamic_version = 0
    shell._static_tail_blank = static_tail_blank
    shell._dyn_cache = None
    shell._width = lambda: 80
    shell.bridge = RichBridge()
    static = "Static\n"

    if static_tail_blank:
        static += "\n"

    if other_dynamic:
        shell._dynamic["other"] = Text("Other")
        shell._dynamic_order.append("other")

    rendered = static + shell._dynamic_ansi()

    if other_dynamic:
        assert "Other\n\nWorking" in rendered
    else:
        assert rendered.startswith("Static\n\nWorking")

    assert rendered.endswith("Working\n\nPlan")


class ActivityShell(ShellLayoutMixin, ShellOutputMixin):
    """Render activity rows through the shared shell layout and navigation"""

    def __init__(self, *, count, kind, settings):
        """Initialize the shell state required by activity navigation"""
        self.input_buffer = Buffer()
        self.ui = SimpleNamespace(settings=settings)
        self.overlay = None
        self._mascot_question = ""
        self._mascot_hint = ""
        self._mascot_answer = ""
        self._confirm_exit_until = None
        self._notice_text = ""
        self._mentor_text = ""
        self._mentor_row = None
        self._queued_messages = []
        self._recalled_queue_count = 0
        self._status_text = ""
        self.mode = "agent"
        self._dynamic = {}
        self._rows = {}

        for index in range(count):
            self._rows[str(index)] = RowGroup(
                label_fn=lambda index=index: f"activity {index}",
                open_fn=lambda: None,
                kind=kind,
            )

        self._rows_order = list(self._rows)
        self._row_focus = -1
        self._row_window_start = 0
        self.app = None
        ShellKeyBindings(shell=self).build()
        self._build_layout()

    def _dynamic_ansi(self):
        """Return an empty upper activity block"""
        return ""

    def _width(self):
        """Return the terminal width used by the renderer"""
        return 80

    def _term_rows(self):
        """Return the terminal height used by the renderer"""
        return 40

    def invalidate(self):
        """Request a redraw when the application is attached"""
        if self.app is not None:
            self.app.invalidate()


@pytest.mark.parametrize("count", [3, 4, 5, 12])
@pytest.mark.parametrize("kind", ["task", "agent"])
async def test_activity_navigation_keeps_input_position(count, kind, bound_ui_settings):
    """Keep compact input and activity height stable across list boundaries"""
    shell = ActivityShell(count=count, kind=kind, settings=bound_ui_settings)
    output = Vt100_Output(
        stdout=StringIO(),
        get_size=lambda: Size(rows=40, columns=80),
        enable_cpr=False,
    )

    with create_pipe_input() as pipe:
        app = Application(
            layout=shell.layout,
            key_bindings=shell.kb,
            input=pipe,
            output=output,
            style=Style.from_dict(style_dict={"row.sel": "bold bg:#334455"}),
        )
        shell.app = app

        with set_app(app):
            app.renderer.render(app=app, layout=shell.layout)
            initial_top = shell.input_window.render_info._y_offset
            initial_height = app.renderer._last_screen.height
            assert initial_top == 1
            assert initial_height == min(count, 4) + int(count > 4) + 4

            for key in ["down"] * (count + 2) + ["up"] * (count + 2):
                shell.kb.get_bindings_for_keys(keys=(key,))[-1].handler(
                    SimpleNamespace(data="")
                )
                app.render_counter += 1
                app.renderer.render(app=app, layout=shell.layout)
                assert shell.input_window.render_info._y_offset == initial_top
                assert app.renderer._last_screen.height == initial_height

            await app.cancel_and_wait_for_background_tasks()
