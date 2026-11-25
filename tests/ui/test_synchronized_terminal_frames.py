import asyncio
import sys
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application, create_app_session
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.text import Text

from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.commands import activity_display
from necli.interfaces.cli.ui import shell as shell_module
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.agent.stream_blocks import BlockStreamer
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.terminal import TerminalApplication
from necli.interfaces.shared.localization import Localization


@pytest.fixture
async def running_shell(tmp_path, bound_ui_settings, monkeypatch):
    """Run the production terminal application with captured VT output"""
    stream = StringIO()
    output = Vt100_Output(
        stdout=stream, get_size=lambda: Size(rows=24, columns=80), enable_cpr=False,
    )
    monkeypatch.setattr(target=sys, name="__stdout__", value=stream)
    bound_ui_settings.set_value(key="mascot.enabled", value=False)
    ui = UiDependencies(
        settings=bound_ui_settings,
        localization=Localization(settings=bound_ui_settings),
        display=SimpleNamespace(),
    )
    shell = Shell(
        working_dir=str(tmp_path), ui=ui, slash_commands=[],
        history_path=tmp_path / "history", log_debug=Mock(), log_warning=Mock(),
        atomic_write=atomic_write_text,
    )
    frame = asyncio.Event()

    def rendered(app):
        """Signal that the terminal has received a complete application frame"""
        frame.set()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        monkeypatch.setattr(target=shell_module, name="create_input", value=lambda: pipe)
        task = shell.start()
        shell.app.after_render += rendered
        await asyncio.wait_for(fut=frame.wait(), timeout=3)

        try:
            with set_app(app=shell.app):
                yield shell, stream, frame
        finally:
            await shell.stop()
            await asyncio.wait_for(fut=task, timeout=3)


def test_synchronized_frame_closes_when_rendering_fails(monkeypatch):
    """Release synchronized output even when frame rendering raises an error"""
    stream = StringIO()
    output = Vt100_Output(
        stdout=stream, get_size=lambda: Size(rows=24, columns=80), enable_cpr=False,
    )

    def fail(app, render_as_done=False):
        """Raise a render failure inside an active synchronized transaction"""
        raise ValueError("render failed")

    with create_pipe_input() as pipe:
        app = TerminalApplication(input=pipe, output=output)
        monkeypatch.setattr(target=Application, name="_redraw", value=fail)

        with pytest.raises(expected_exception=ValueError, match="render failed"):
            app._redraw()

    assert stream.getvalue().endswith("\x1b[?2026h\x1b[?2026l")


async def test_plain_output_renders_without_vt_transactions():
    """Keep the non-VT application path usable without terminal escape codes"""
    frames = []

    def rendered(app):
        """Capture the actual screen rendered through the dummy output adapter"""
        if app.is_done:
            return

        screen = app.renderer._last_screen
        frames.append("".join(char.char for char in screen.data_buffer[0].values()))
        app.exit()

    with create_pipe_input() as pipe:
        app = TerminalApplication(
            input=pipe, output=DummyOutput(),
            layout=Layout(container=Window(content=FormattedTextControl(text="plain output"))),
            after_render=rendered,
        )
        await app.run_async()

    assert frames[0].rstrip() == "plain output"


async def test_completed_blocks_and_live_tail_share_one_terminal_transaction(running_shell):
    """Transfer completed Markdown once and retain the active tail in the same frame"""
    shell, stream, frame = running_shell
    projection = CliAgentProjection()
    streamer = BlockStreamer(console=shell.term, projection=projection)
    token = bind_shell(shell=shell)

    try:
        with use_cli_projection(projection=projection):
            frame.clear()
            streamer.update(full_text="FIRST_BLOCK")
            await asyncio.wait_for(fut=frame.wait(), timeout=3)
            start = len(stream.getvalue())
            frame.clear()
            streamer.update(full_text="FIRST_BLOCK\n\nSECOND_BLOCK\n\nLIVE_TAIL")
            assert stream.getvalue()[start:] == ""
            await asyncio.wait_for(fut=frame.wait(), timeout=3)
            transfer = stream.getvalue()[start:]
            assert transfer.startswith("\x1b[?2026h")
            assert transfer.endswith("\x1b[?2026l")
            assert transfer.count("\x1b[?2026h") == 1
            assert transfer.count("\x1b[?2026l") == 1
            assert transfer.count("FIRST_BLOCK") == 1
            assert transfer.count("SECOND_BLOCK") == 1
            assert transfer.count("LIVE_TAIL") == 1
            assert transfer.index("FIRST_BLOCK") < transfer.index("SECOND_BLOCK") < transfer.index("LIVE_TAIL")
            assert not shell._static_queue
            start = len(stream.getvalue())
            frame.clear()
            streamer.finalize()
            await asyncio.wait_for(fut=frame.wait(), timeout=3)
            final = stream.getvalue()[start:]
            assert final.startswith("\x1b[?2026h")
            assert final.endswith("\x1b[?2026l")
            assert final.count("LIVE_TAIL") == 1
            assert "block" not in shell._dynamic
    finally:
        reset_shell(token=token)


@pytest.mark.parametrize(argnames="busy", argvalues=[False, True])
@pytest.mark.parametrize(argnames="expanded", argvalues=[False, True])
async def test_ctrl_o_clears_old_screen_and_replays_with_mode_budget(running_shell, monkeypatch, busy, expanded):
    """Clear scrollback and retain a large visible block only within the selected mode's budget"""
    shell, stream, frame = running_shell
    projection = CliAgentProjection()
    projection.expanded_preview = not expanded
    projection.render_store.add_user(text="OLDER_THAN_FULL_BUDGET " * 30_000)
    projection.render_store.add_user(text="VISIBLE_IN_FULL_MODE " * 7_000)
    projection.render_store.add_user(text="RESTORED_HISTORY")
    projection.render_store.add(kind="raw_console", payload={"command": "/stats", "output": "Session statistics\n"})
    state = SimpleNamespace(
        projection=projection, shell=shell, agent_queue=SimpleNamespace(busy=busy),
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=Mock())),
    )
    monkeypatch.setattr(target=activity_display, name="_refresh_status", value=lambda *, state: None)
    token = bind_shell(shell=shell)

    try:
        frame.clear()
        shell.print_static_raw(text="OLD_TERMINAL_ROW\n" * 60)
        await asyncio.wait_for(fut=frame.wait(), timeout=3)
        start = len(stream.getvalue())
        frame.clear()
        activity_display._ctrl_o_replay(state=state)

        if not busy:
            await asyncio.wait_for(fut=state._history_replay_task, timeout=3)

        await asyncio.wait_for(fut=frame.wait(), timeout=3)
        transfer = stream.getvalue()[start:]
        assert transfer.count("\x1b[2J\x1b[H\x1b[3J") == 1
        assert "\x1b[3J\x1b[H\x1b[2J" not in transfer
        assert transfer.index("\x1b[3J") < transfer.index("RESTORED_HISTORY")
        assert transfer.count("RESTORED_HISTORY") == 1
        assert transfer.count("VISIBLE_IN_FULL_MODE") == 7_000 * expanded
        assert "OLDER_THAN_FULL_BUDGET" not in transfer
        assert "OLD_TERMINAL_ROW" not in transfer
        assert "/stats" not in transfer
        assert "Session statistics" not in transfer
        assert not shell._static_queue
    finally:
        reset_shell(token=token)


async def test_fast_updates_coalesce_without_losing_the_latest_text(running_shell):
    """Render one latest-state frame instead of repainting for each incoming chunk"""
    shell, stream, frame = running_shell
    count = shell.app.render_counter
    frame.clear()

    for index in range(100):
        shell.set_dynamic(key="block", renderable=Text(text=f"STREAM_CHUNK_{index:03d}"))
        await asyncio.sleep(delay=0)

    await asyncio.wait_for(fut=frame.wait(), timeout=3)
    screen = shell.app.renderer._last_screen
    text = "\n".join(
        "".join(char.char for _, char in sorted(row.items()))
        for row in screen.data_buffer.values()
    )
    assert "STREAM_CHUNK_099" in text
    assert shell.app.render_counter - count == 1
    assert stream.getvalue().endswith("\x1b[?2026l")


async def test_overlay_defers_scrollback_until_the_replacement_frame(running_shell):
    """Keep queued output out of overlays and flush it after returning to input"""
    shell, stream, frame = running_shell
    start = len(stream.getvalue())
    shell.overlay = object()
    shell.print_static_raw(text="DEFERRED_SCROLLBACK\n")
    shell._flush_static(app=shell.app)
    assert stream.getvalue()[start:] == ""
    assert len(shell._static_queue) == 1
    shell.overlay = None
    frame.clear()
    shell.invalidate()
    await asyncio.wait_for(fut=frame.wait(), timeout=3)
    transfer = stream.getvalue()[start:]
    assert transfer.startswith("\x1b[?2026h")
    assert transfer.endswith("\x1b[?2026l")
    assert transfer.count("DEFERRED_SCROLLBACK") == 1
    assert not shell._static_queue
