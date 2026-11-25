from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.output.vt100 import Vt100_Output

from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization


def render_status(*, shell, app):
    """Render the actual input layout and return the lower history counter"""
    app.render_counter += 1
    app.renderer.render(app=app, layout=shell.layout)
    return "".join(text for style, text in shell._line_fragments() if style == "class:status")


def press_key(*, app, key):
    """Dispatch a navigation key through the application key processor"""
    app.key_processor.feed(key_press=KeyPress(key=key))
    app.key_processor.process_keys()


@pytest.fixture
async def history_shell(tmp_path, bound_ui_settings):
    """Build the production layout with loaded history and real key bindings"""
    bound_ui_settings.set_value(key="mascot.enabled", value=False)
    shell = Shell(
        working_dir=str(tmp_path),
        ui=UiDependencies(
            settings=bound_ui_settings,
            localization=Localization(settings=bound_ui_settings),
            display=SimpleNamespace(),
        ),
        slash_commands=[],
        history_path=tmp_path / "history",
        log_debug=Mock(),
        log_warning=Mock(),
        atomic_write=atomic_write_text,
    )
    shell.input_buffer.history = InMemoryHistory(
        history_strings=[f"command {number}" for number in range(1, 101)],
    )
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=40, columns=120), enable_cpr=False,
    )

    with create_pipe_input() as pipe:
        app = Application(
            layout=shell.layout, key_bindings=shell.kb, input=pipe, output=output,
        )
        shell.app = app

        with set_app(app=app):
            shell.input_buffer.load_history_if_not_yet_loaded()
            await shell.input_buffer._load_history_task

            try:
                yield shell, app
            finally:
                await app.cancel_and_wait_for_background_tasks()


async def test_history_navigation_shows_distance_from_newest_and_restores_draft(history_shell):
    """Track the recalled entry across both history boundaries and restore the draft"""
    shell, app = history_shell
    shell._status_text = "Ready"
    shell.input_buffer.text = "draft"
    shell.input_buffer.cursor_position = len(shell.input_buffer.text)
    assert render_status(shell=shell, app=app) == ""

    press_key(app=app, key=Keys.Up)
    assert shell.input_buffer.text == "command 100"
    assert render_status(shell=shell, app=app) == "1/100"

    for _ in range(12):
        press_key(app=app, key=Keys.Up)

    assert shell.input_buffer.text == "command 88"
    assert render_status(shell=shell, app=app) == "13/100"
    assert "".join(
        text for style, text in shell._status_fragments() if style == "class:status"
    ) == "Ready"
    screen = app.renderer._last_screen
    input_position = screen.visible_windows_to_write_positions[shell.input_window]
    counter_rows = [
        row_number
        for row_number, row in screen.data_buffer.items()
        if "13/100" in "".join(char.char for _, char in sorted(row.items()))
    ]
    assert len(counter_rows) == 1
    assert counter_rows[0] >= input_position.ypos + input_position.height

    for _ in range(100):
        press_key(app=app, key=Keys.Up)

    assert shell.input_buffer.text == "command 1"
    assert render_status(shell=shell, app=app) == "100/100"

    for _ in range(100):
        press_key(app=app, key=Keys.Down)

    assert shell.input_buffer.text == "draft"
    assert render_status(shell=shell, app=app) == ""


async def test_history_counter_stays_below_input_during_notices_and_hides_in_overlays(history_shell):
    """Keep notices above the input and hide history navigation in overlays"""
    shell, app = history_shell
    press_key(app=app, key=Keys.Up)
    assert render_status(shell=shell, app=app) == "1/100"
    shell._notice_text = "Important notice"
    assert render_status(shell=shell, app=app) == "1/100"
    assert "".join(
        text for style, text in shell._status_fragments() if style == "class:status"
    ) == "Important notice"
    shell._notice_text = ""
    shell.overlay = SimpleNamespace()
    assert "".join(
        text for style, text in shell._line_fragments() if style == "class:status"
    ) == ""
    shell.overlay = None
    shell.input_buffer.reset()
    shell.input_buffer.load_history_if_not_yet_loaded()
    await shell.input_buffer._load_history_task
    assert render_status(shell=shell, app=app) == ""


async def test_empty_history_never_shows_counter(history_shell):
    """Keep the normal status when navigation has no saved entries"""
    shell, app = history_shell
    shell.input_buffer.history = InMemoryHistory()
    shell.input_buffer.reset()
    shell.input_buffer.load_history_if_not_yet_loaded()
    await shell.input_buffer._load_history_task
    shell._status_text = "Ready"
    press_key(app=app, key=Keys.Up)
    assert shell.input_buffer.text == ""
    assert render_status(shell=shell, app=app) == ""
