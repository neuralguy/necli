from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from necli.interfaces.cli.ui import shell_layout
from necli.interfaces.cli.ui.agent import subagent_view
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_renderer import (
    ExecutionLineCache,
    SubagentRenderer,
    execution_lines,
)
from necli.interfaces.cli.ui.agent.subagent_view import (
    AgentOverlay,
    SubagentTracker,
    SwarmOverlay,
    _full_argument_lines,
    _scan_group_line,
    _wrap_preserve,
    _wrap_words,
)
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.mark.parametrize(argnames="text", argvalues=[
    "", "short prompt", "слово проверка результата " * 100,
    "wide 界界 word é combined " * 60, "x" * 200,
    "prefix " + "я" * 200 + " suffix", "line one\nline two\tword " * 80,
])
@pytest.mark.parametrize(argnames="width", argvalues=[8, 24, 72])
@pytest.mark.parametrize(argnames="limit", argvalues=[1, 2, 8])
def test_bounded_prompt_wrap_matches_visible_prefix(text, width, limit):
    """Keep the visible rows identical when stopping before hidden prompt content"""
    assert _wrap_words(text=text, width=width, limit=limit) == _wrap_words(text=text, width=width)[:limit]


def test_prompt_wrap_stops_before_hidden_words(monkeypatch):
    """Avoid measuring thousands of words after the visible prompt rows are ready"""
    wrap = Mock(wraps=subagent_view.wrap_visible)
    monkeypatch.setattr(target=subagent_view, name="wrap_visible", value=wrap)
    assert _wrap_words(text="word " * 10000, width=10, limit=1) == ["word word"]
    assert wrap.call_count == 3


def make_shell(*, overlay, settings):
    """Bind an overlay to the production host conversion and height paths"""
    shell = ShellLayoutMixin()
    shell.overlay = overlay
    shell._ovl_cache = None
    shell._width = lambda: 80
    shell.overlay_budget = lambda: 22
    shell._frame_id = lambda: 1
    shell.ui = SimpleNamespace(settings=settings)
    shell.bridge = RichBridge()
    shell.invalidate = Mock()
    overlay.shell = shell
    return shell


def test_overlay_fragments_reuse_ansi_and_refresh_content(monkeypatch):
    """Cache parsed ANSI without delaying changed text or losing escape content"""
    shell = ShellLayoutMixin()
    shell._overlay_ansi = Mock(return_value="\x1b[31mfirst\x1b[0m\nsecond\x01escape\x02")
    parser = Mock(wraps=ANSI)
    monkeypatch.setattr(target=shell_layout, name="ANSI", value=parser)
    fragments = shell._overlay_fragments()
    assert fragments == [("ansired", "first"), ("", "\nsecond"), ("[ZeroWidthEscape]", "escape")]
    assert shell._overlay_fragments() is fragments
    parser.assert_called_once()
    shell._overlay_ansi.return_value = "replacement"
    assert shell._overlay_fragments() == [("", "replacement")]
    assert parser.call_count == 2
    shell._overlay_ansi.return_value = ""
    assert shell._overlay_fragments() == []


def render_log(*, buffer, cache=None, wrap_text=_wrap_preserve, full=False):
    """Render log content through either the reusable or uncached producer"""
    arguments = dict(buffer=buffer, width=74, full=full, wrap_text=wrap_text,
                     scan_group=_scan_group_line, argument_lines=_full_argument_lines)

    if cache is not None:
        return cache.render(**arguments)

    return execution_lines(**arguments)


def line_signature(*, lines):
    """Capture log data and semantic Rich styles for exact comparison"""
    return [(line.plain, line.style, tuple(line.spans)) for line in lines]


@pytest.mark.parametrize(argnames="full", argvalues=[False, True])
def test_log_prompt_is_not_rewrapped_on_stream_updates(full):
    """Preserve immutable prompt rows across live output and tool updates"""
    buffer = SubagentBuffer(index=0, prompt="Task description " * 100)
    cache = ExecutionLineCache()
    wrap = Mock(wraps=_wrap_preserve)
    render_log(buffer=buffer, cache=cache, wrap_text=wrap, full=full)
    wrap.reset_mock()
    buffer.on_chunk(text="new answer")
    actual = render_log(buffer=buffer, cache=cache, wrap_text=wrap, full=full)
    assert line_signature(lines=actual) == line_signature(lines=render_log(buffer=buffer, full=full))
    assert [call.kwargs["text"] for call in wrap.call_args_list] == ["new answer"]
    buffer.prompt = "Updated task"
    buffer.on_chunk(text="another answer")
    actual = render_log(buffer=buffer, cache=cache, wrap_text=wrap, full=full)
    assert line_signature(lines=actual) == line_signature(lines=render_log(buffer=buffer, full=full))
    assert any(call.kwargs["text"] == "Updated task" for call in wrap.call_args_list)


def test_compact_log_does_not_serialize_hidden_arguments():
    """Ignore full tool payloads while rendering their compact execution rows"""
    arguments = Mock()
    arguments.__repr__ = Mock(side_effect=AssertionError("Hidden arguments were serialized"))
    buffer = SubagentBuffer(index=0, prompt="Task")
    buffer.on_tool_start(tool_name="shell", command="python task.py", args=arguments)
    buffer.on_tool_done(output="result")
    cache = ExecutionLineCache()
    first = render_log(buffer=buffer, cache=cache)
    buffer.on_chunk(text="answer")
    second = render_log(buffer=buffer, cache=cache)
    assert any("python task.py" in line.plain for line in first)
    assert line_signature(lines=second) == line_signature(lines=render_log(buffer=buffer))


def test_full_log_refreshes_changed_arguments_and_output():
    """Retain full payload invalidation while compact logs skip hidden argument work"""
    buffer = SubagentBuffer(index=0, prompt="Task")
    buffer.on_tool_start(tool_name="shell", command="python task.py", args={"command": "python task.py", "path": "first.py"})
    buffer.on_tool_done(output="first output")
    cache = ExecutionLineCache()
    first = render_log(buffer=buffer, cache=cache, full=True)
    buffer.tool_events[0].arguments["path"] = "second.py"
    buffer.tool_events[0].full_output = "second output"
    buffer.on_chunk(text="new answer")
    updated = render_log(buffer=buffer, cache=cache, full=True)
    assert line_signature(lines=updated) == line_signature(lines=render_log(buffer=buffer, full=True))
    assert line_signature(lines=updated) != line_signature(lines=first)
    assert any("second.py" in line.plain for line in updated)
    assert any("second output" in line.plain for line in updated)


def test_subagent_overlay_timers_refresh_running_views(monkeypatch):
    """Refresh idle overlay frames once per wall-clock second while work runs"""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(target=subagent_view.time, name="time", value=clock)
    buffer = SubagentBuffer(index=0, prompt="Task")
    buffer.on_start()
    tracker = SubagentTracker(buffers=[buffer])
    tracker._running = True
    phases = SwarmOverlay(tracker=tracker)
    log = AgentOverlay(tracker=tracker, buffer=buffer)
    before = (phases.version(), log.version())
    clock.return_value = 100.6
    assert phases.version() == before[0]
    assert log.version() == before[1]
    clock.return_value = 101.0
    assert phases.version() != before[0]
    assert log.version() != before[1]
    buffer.on_done(response="done")
    assert log.version()[-1] == 0


def test_panel_rows_drop_state_words_and_count_tools_with_emoji():
    """Convey panel row state through glyphs and count tool calls with the tools emoji"""
    buffer = SubagentBuffer(index=0, prompt="Task", label="Scout")
    buffer.on_start()
    buffer.on_tool_start(tool_name="shell", command="run")
    row = SubagentRenderer(buffer=buffer).render_agent_row(width=80)
    assert tr(key="subagent.running") not in row.plain
    assert f"{buffer.tool_calls}{ui_for_render().get(path='subagent.tools_emoji')}" in row.plain
    buffer.on_done(response="ok")
    row = SubagentRenderer(buffer=buffer).render_agent_row(width=80)
    assert tr(key="subagent.done_label") not in row.plain


def test_compact_rows_and_log_subtitle_count_tools_with_emoji():
    """Count tool calls with the tools emoji in compact rows and the log subtitle"""
    buffer = SubagentBuffer(index=0, prompt="Task", label="Scout")
    buffer.on_start()
    buffer.on_tool_start(tool_name="shell", command="run")
    buffer.on_tool_done(output="done")
    tracker = SubagentTracker(buffers=[buffer])
    label = tracker.agent_row_label(buffer=buffer)
    assert SubagentRenderer(buffer=buffer).state_label() in label
    assert f"{buffer.tool_calls}{ui_for_render().get(path='subagent.tools_emoji')}" in label
    overlay = AgentOverlay(tracker=tracker, buffer=buffer)
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 23)
    console = Console(width=100, color_system=None)

    with console.capture() as captured:
        console.print(overlay.render(width=90))

    assert f"{buffer.tool_calls}{ui_for_render().get(path='subagent.tools_emoji')}" in captured.get()


def test_done_action_line_keeps_counts_without_done_label():
    """Keep completion counts in the detail action line without the done word"""
    buffer = SubagentBuffer(index=0, prompt="Task")
    buffer.on_start()
    buffer.on_done(response="ok")
    line = SubagentRenderer(buffer=buffer).action_line()
    assert tr(key="subagent.done_label") not in line.plain
    assert tr(key="subagent.iterations_count", n=buffer.iteration) in line.plain


async def test_overlay_ticker_wakes_on_wall_clock_seconds(monkeypatch):
    """Invalidate the shell once per second aligned to wall-clock boundaries"""
    sleeps = []

    class _Wake(Exception):
        pass

    async def fake_sleep(delay):
        sleeps.append(delay)

        if len(sleeps) > 1:
            raise _Wake

    monkeypatch.setattr(target=subagent_view.asyncio, name="sleep", value=fake_sleep)
    clock = Mock(side_effect=[12.25, 12.5])
    monkeypatch.setattr(target=subagent_view.time, name="time", value=clock)
    shell = Mock()

    with pytest.raises(_Wake):
        await subagent_view._overlay_ticker(sh=shell)

    assert sleeps == [0.75, 0.5]
    shell.invalidate.assert_called_once()


def test_phase_version_ignores_only_invisible_stream_content():
    """Refresh rows, selected details and membership without repainting hidden answers"""
    selected = SubagentBuffer(index=0, prompt="Visible", phase="First")
    hidden = SubagentBuffer(index=1, prompt="Hidden", phase="Second")
    selected.on_chunk(text="visible answer")
    hidden.on_chunk(text="hidden answer")
    tracker = SubagentTracker(buffers=[selected, hidden], phased=True)
    overlay = SwarmOverlay(tracker=tracker)
    version = overlay.version()
    hidden.on_chunk(text="changed hidden answer")
    assert overlay.version() == version
    hidden.on_usage(usage_metadata={"input_tokens": 40, "output_tokens": 10})
    assert overlay.version() != version
    version = overlay.version()
    selected.on_chunk(text="changed visible answer")
    assert overlay.version() != version
    version = overlay.version()
    selected.on_usage(usage_metadata={"cache_read_tokens": 5})
    assert selected.total_tokens == 0
    assert overlay.version() != version
    version = overlay.version()
    hidden.on_done(response="done")
    assert overlay.version() != version
    version = overlay.version()
    tracker.add_worker(buffer=SubagentBuffer(index=2, prompt="New", phase="Third"))
    assert overlay.version() != version


@pytest.mark.parametrize(argnames="kind", argvalues=["phases", "log"])
def test_subagent_toolkit_frames_match_uncached_ansi(kind, bound_ui_settings):
    """Exercise navigation and live updates against the original ANSI display path"""
    first = SubagentBuffer(index=0, prompt="Investigate " * 100, label="Scout", phase="Research")
    second = SubagentBuffer(index=1, prompt="Implement", label="Builder", phase="Build")
    first.on_chunk(text="answer\n" * 60)
    tracker = SubagentTracker(buffers=[first, second], phased=True)

    if kind == "phases":
        overlay = SwarmOverlay(tracker=tracker)
    else:
        overlay = AgentOverlay(tracker=tracker, buffer=first)

    shell = make_shell(overlay=overlay, settings=bound_ui_settings)

    with create_pipe_input() as terminal_input:
        optimized = Application(layout=Layout(container=Window(
            content=FormattedTextControl(text=shell._overlay_fragments),
            height=shell._overlay_height, wrap_lines=False,
        )), input=terminal_input, output=DummyOutput())
        reference = Application(layout=Layout(container=Window(
            content=FormattedTextControl(text=lambda: ANSI(value=shell._overlay_ansi())),
            height=shell._overlay_height, wrap_lines=False,
        )), input=terminal_input, output=DummyOutput())

        for step in range(8):
            if step == 1:
                first.on_chunk(text="updated answer\n" * 60)
            elif step == 2:
                overlay.handle_key(key="down", event=None)
            elif step == 3:
                overlay.handle_key(key="left", event=None)
                overlay.handle_key(key="down", event=None)
            elif step == 4:
                shell._width = lambda: 60
            elif step == 5:
                bound_ui_settings.set_value(key="variant", value="light")
            elif step == 6:
                first.on_error(error="failure reason")
            elif step == 7:
                shell.overlay_budget = lambda: 12

            screens = []

            for app in (optimized, reference):
                with set_app(app=app):
                    app.render_counter += 1
                    app.renderer.render(app=app, layout=app.layout)

                screen = app.renderer.last_rendered_screen
                assert screen is not None
                screens.append([
                    [(screen.data_buffer[row][col].char, screen.data_buffer[row][col].style)
                     for col in range(80)] for row in range(24)
                ])

            assert screens[0] == screens[1]
