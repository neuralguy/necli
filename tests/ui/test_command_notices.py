import asyncio
import sys
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.text import Text

from necli.application.sessions.session import Session
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.commands.definitions import session as session_commands
from necli.interfaces.cli.commands.slash import _handle_slash
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def shell(tmp_path, bound_ui_settings):
    """Build the production shell with isolated appearance and terminal output"""
    bound_ui_settings.set_value(key="mascot.enabled", value=False)
    ui = UiDependencies(
        settings=bound_ui_settings,
        localization=Localization(settings=bound_ui_settings),
        display=SimpleNamespace(),
    )
    result = Shell(
        working_dir=str(tmp_path), ui=ui, slash_commands=[],
        history_path=tmp_path / "history", log_debug=Mock(), log_warning=Mock(),
        atomic_write=atomic_write_text,
    )
    result.term = Mock()
    return result


def render_screen(*, app, shell):
    """Render a complete application frame and read its visible characters"""
    app.render_counter += 1
    app.renderer.render(app=app, layout=shell.layout)
    rows = []

    for row in app.renderer._last_screen.data_buffer.values():
        rows.append("".join(char.char for _, char in sorted(row.items())))

    return "\n".join(rows)


@pytest.mark.parametrize(argnames="command", argvalues=["/missing_notice_command", "/plan"])
async def test_command_notice_disappears_from_application_frame(shell, command):
    """Dispatch real commands and erase their feedback without static output"""
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=40, columns=120), enable_cpr=False,
    )
    services = SimpleNamespace(diagnostics=SimpleNamespace(record=Mock()), tools=None, integrations=None)

    with create_pipe_input() as pipe:
        app = Application(layout=shell.layout, input=pipe, output=output)
        shell.app = app

        with set_app(app=app):
            await _handle_slash(
                cmd=command, model="test", session=None, skills=None,
                services=services, shell=shell, projection=SimpleNamespace(plan_panel=None),
            )
            notice = shell._dynamic["command_notice"]
            text = str(notice)
            assert text
            assert text in render_screen(app=app, shell=shell)
            assert shell._command_notice_timer.when() - asyncio.get_running_loop().time() == pytest.approx(expected=3, abs=0.2)
            await asyncio.sleep(delay=3.15)
            assert "command_notice" not in shell._dynamic
            assert text not in render_screen(app=app, shell=shell)
            assert shell._command_notice_timer is None
            shell.term.print.assert_not_called()
            await app.cancel_and_wait_for_background_tasks()


@pytest.mark.parametrize(argnames="error", argvalues=[None, "clipboard [unavailable]"])
async def test_export_reports_clipboard_result_in_application_frame(shell, monkeypatch, tmp_path, error):
    """Dispatch export feedback through the real dynamic frame"""
    copied = []

    def copy_clipboard(*, text):
        """Capture exported Markdown and return the requested clipboard outcome"""
        copied.append(text)
        return error

    monkeypatch.setattr(target=session_commands, name="copy_to_clipboard", value=copy_clipboard)
    session = Session(
        session_id="export_notice", working_dir=str(tmp_path),
        pricing=Mock(get_pricing=Mock(return_value=(0.0, 0.0))),
        token_counter=Mock(count=Mock(return_value=1)),
    )
    session.add_user_message(content="Export this message", model="")
    services = SimpleNamespace(diagnostics=SimpleNamespace(record=Mock()), tools=None, integrations=None)
    output = Vt100_Output(
        stdout=StringIO(), get_size=lambda: Size(rows=40, columns=120), enable_cpr=False,
    )

    with create_pipe_input() as pipe:
        app = Application(layout=shell.layout, input=pipe, output=output)
        shell.app = app

        with set_app(app=app):
            await _handle_slash(
                cmd="/export", model="test", session=session, skills=None,
                services=services, shell=shell,
            )
            assert len(copied) == 1
            assert "Export this message" in copied[0]
            if error is None:
                expected = shell.localization.t(key="export.saved")
            else:
                expected = shell.localization.t(key="export.failed", err=error)

            assert expected in render_screen(app=app, shell=shell)
            shell.term.print.assert_not_called()
            shell._command_notice_timer.cancel()
            await app.cancel_and_wait_for_background_tasks()


async def test_repeated_notice_restarts_timer_without_clearing_other_output(shell):
    """Give an identical replacement a full interval and preserve live content"""
    shell.set_dynamic(key="plan", renderable=Text(text="Current plan"))
    shell.show_notice(renderable="Repeated feedback")
    first_timer = shell._command_notice_timer
    await asyncio.sleep(delay=1.5)
    shell.show_notice(renderable="Repeated feedback")
    assert first_timer.cancelled()
    await asyncio.sleep(delay=1.65)
    assert shell._dynamic["command_notice"] == "Repeated feedback"
    await asyncio.sleep(delay=1.5)
    assert "command_notice" not in shell._dynamic
    assert shell._dynamic["plan"].plain == "Current plan"
    shell.term.print.assert_not_called()


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
def test_command_notices_through_real_terminal(tmp_path):
    """Dispatch both notification commands in a fresh terminal process"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda payload: ("Unexpected model request", []))

    try:
        rig.start(timeout=45)
        rig.send(text="/missing_notice_command")
        rig.until(predicate=lambda: b"Command /missing_notice_command not found" in rig.output)
        rig.output.clear()
        rig.send(text="/plan")
        rig.until(predicate=lambda: (
            b"no active plan" in rig.output or b"n\x1b[C active plan" in rig.output
        ))
        assert not rig.requests
    finally:
        rig.close()


async def test_stop_cancels_command_notice(shell):
    """Cancel the pending expiry when shutting down the production shell"""
    shell.show_notice(renderable="Pending feedback")
    timer = shell._command_notice_timer
    await shell.stop()
    assert timer.cancelled()
    assert shell._command_notice_timer is None
    assert "command_notice" not in shell._dynamic
