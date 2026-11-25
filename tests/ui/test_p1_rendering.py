from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands import git_status
from necli.interfaces.cli.ui import prompt as prompt_module
from necli.interfaces.cli.ui.agent import replay, stream_blocks, working_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.agent.subagent_view import SubagentTracker
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.cli.ui.text_layout import visible_width


@pytest.fixture(autouse=True)
def appearance(tmp_path):
    """Bind isolated production appearance settings"""
    settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda *, key, default=None: default), file=tmp_path / "ui.toml")
    with use_ui_settings(settings=settings):
        yield settings


class RenderShell(ShellOutputMixin):
    """Exercise dynamic conversion with the production bridge"""

    def __init__(self, *, width):
        """Initialize only the dependencies needed by dynamic output"""
        self.width = width
        self.overlay = None
        self._dynamic = {}
        self._dynamic_order = []
        self._dynamic_version = 0
        self.app = None
        self._dyn_cache = None
        self._static_tail_blank = True
        self.settings_values = {}
        self.ui = SimpleNamespace(settings=SimpleNamespace(get=self.setting))
        self.bridge = RichBridge()

    def setting(self, *, key, default=None):
        """Return mutable theme settings for invalidation checks"""
        return self.settings_values.get(key, default)

    def _width(self):
        """Return the actual viewport width"""
        return self.width

    def _term_rows(self):
        """Return a fixed viewport height"""
        return 24

    def _dynamic_row_budget(self):
        """Return a budget taller than any rendered test content"""
        return 24

    def invalidate(self):
        """Accept redraw requests without an interactive application"""
        pass


@pytest.mark.parametrize("width", [40, 60, 80, 120])
def test_dynamic_zones_preserve_order_and_viewport_changes(width):
    """Render dynamic zones in order across viewport changes"""
    shell = RenderShell(width=width)
    shell.set_dynamic(key="plan", renderable=Text("Static plan"))
    shell.set_dynamic(key="working", renderable=lambda: Text("Working"))

    for _ in range(20):
        assert "Static plan" in shell._dynamic_ansi()

    assert shell._dyn_cache is not None
    shell.width += 1
    shell._dynamic_ansi()
    assert shell._dyn_cache[0][1] == width + 1
    shell.set_dynamic(key="other", renderable=Text("Other"))
    shell._dynamic_order.reverse()
    body = shell._dynamic_ansi()
    assert body.index("Other") < body.index("Working") < body.index("Static plan")
    shell.clear_dynamic(key="plan")
    assert "plan" not in shell._dynamic_ansi()


def test_dynamic_cache_is_stable_within_frame():
    """Reuse dynamic conversions until the frame or viewport changes"""
    shell = RenderShell(width=40)
    shell.app = SimpleNamespace(render_counter=1)
    provider = Mock(side_effect=lambda: Text("Working"))
    shell.set_dynamic(key="plan", renderable=Text("Static plan"))
    shell.set_dynamic(key="working", renderable=provider)
    first = shell._dynamic_ansi()
    assert shell._dynamic_ansi() == first
    provider.assert_called_once()
    shell.app.render_counter += 1
    assert shell._dynamic_ansi() == first
    assert provider.call_count == 2
    shell.width = 60
    shell._dynamic_ansi()
    assert provider.call_count == 3


@pytest.mark.parametrize("width", [40, 60, 80, 120])
@pytest.mark.parametrize("status", ["agent", "planning", "swarm"])
@pytest.mark.parametrize("line_count", [1, 20, 200])
def test_user_replay_renders_multilingual_content(monkeypatch, width, status, line_count):
    """Preserve multilingual content and submission metadata during replay"""
    text = "\n".join(["Привет 世界 [image1]"] * line_count)
    item = RenderStore().add_user(text=text, status=status, time_str="12:34")
    raw = []
    header = Mock()
    monkeypatch.setattr(replay.os, "get_terminal_size", lambda: SimpleNamespace(columns=width))
    monkeypatch.setattr(replay, "_raw", lambda *, text: raw.append(text))
    monkeypatch.setattr(replay, "_out", lambda: header)
    replay._replay_item(item, Mock(), Mock(), Mock())
    plain = Text.from_ansi("".join(raw)).plain
    assert plain.count("Привет 世界 [image1]") == line_count
    assert "12:34" in plain
    assert any(status in getattr(call.args[0], "plain", "") for call in header.print.call_args_list if call.args)
    assert all(visible_width(s=line) <= width for line in plain.splitlines())


@pytest.mark.parametrize("text", ["Привет 世界", "\n\nfirst\n\nsecond\n\n"])
@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_history_replay_preserves_submitted_input_block(monkeypatch, appearance, text, expand, asynchronous):
    """Preserve the submitted input block through compact and expanded history replay"""
    monkeypatch.setattr(target=prompt_module, name="_get_term_width", value=lambda: 80)
    monkeypatch.setattr(target=replay.os, name="get_terminal_size", value=Mock(return_value=replay.os.terminal_size((80, 24))))
    prompt = prompt_module.InputPrompt.__new__(prompt_module.InputPrompt)
    prompt._settings = appearance
    prompt._shell = None
    prompt._mode = "agent"
    prompt.pending_images = []
    expected = prompt.render_echo(text=text, time_str="12:34:56")
    store = RenderStore()
    store.add_user(text=text, status="agent", time_str="12:34:56")
    output = []
    shell = SimpleNamespace(
        bridge=SimpleNamespace(color_system="truecolor"),
        print_static_raw=lambda *, text: output.append(text),
    )
    monkeypatch.setattr(target=replay, name="get_shell", value=lambda: shell)

    with use_cli_projection(projection=CliAgentProjection()):
        if asynchronous:
            await replay.replay_async(store=store, expand=expand)
        else:
            replay.replay(store=store, expand=expand)

    rows = "".join(output).splitlines(keepends=True)
    assert "".join(rows[-len(expected.splitlines()) - 1:-1]) == expected


@pytest.mark.parametrize("width", [40, 60, 80, 120])
@pytest.mark.parametrize("state_name", ["idle", "stream", "tool", "waiting", "retry", "stopping", "interrupted", "done"])
def test_working_states_runtime(monkeypatch, width, state_name):
    """Render operation and priority states within the actual viewport"""
    shell = RenderShell(width=width)
    monkeypatch.setattr(working_view, "get_shell", lambda: shell)
    context = SimpleNamespace(silent_console=True, interrupt_level=0, hard_interrupted=False)
    projection = SimpleNamespace(context=context)
    working = working_view.WorkingRound(projection=projection)
    working.update_stream(text="answer")
    expected = tr(key="status.working")

    if state_name == "idle":
        working.begin_stream(index=2)
        expected = tr(key="status.working")
    elif state_name == "interrupted":
        context.interrupt_level = 2
        expected = "Interrupted"
    elif state_name == "tool":
        working.begin_call(name="shell", detail="pytest tests")
        expected = tr(key="status.working")
        assert working.calls == ["shell"]
    elif state_name == "waiting":
        working.mark_waiting()
        expected = "Waiting"
    elif state_name == "retry":
        working.set_retry_status(attempt=1, total=3)
        expected = tr(key="working.retrying", attempt=1, total=3)
    elif state_name == "stopping":
        context.interrupt_level = 1
        expected = "Stopping"
    elif state_name == "done":
        expected = "Worked"

    output = StringIO()
    Console(file=output, width=width, color_system=None).print(working.render(final=state_name == "done"))
    assert expected in output.getvalue()
    assert all(visible_width(s=line) <= width for line in output.getvalue().splitlines())


@pytest.mark.parametrize("width", [40, 60, 80, 120])
def test_status_displays_model_and_usage(monkeypatch, width, appearance):
    """Render model and usage sections at different terminal widths"""
    monkeypatch.setattr(git_status, "_git_section", lambda **kwargs: "branch")
    session = SimpleNamespace(message_count=1, cache_read_tokens=10, input_tokens=100, output_tokens=50, context_tokens=100,
                              total_cost=3.0, subagent_cost=2.0, subagent_input_tokens=200, subagent_output_tokens=70, subagent_cache_read_tokens=20)
    state = SimpleNamespace(session=session, mascot_hooks=None, cur_model="long-model-" * 20, mode_state={"mode": "swarm"}, shell=RenderShell(width=width),
                            frontend_services=SimpleNamespace(settings=appearance, providers=Mock(), diagnostics=Mock()))
    monkeypatch.setattr(git_status.shutil, "get_terminal_size", lambda **kwargs: SimpleNamespace(columns=width, lines=24))
    long_line = git_status.build_status_line(state=state)
    assert state.cur_model in long_line
    state.cur_model = "model"
    line = git_status.build_status_line(state=state)
    assert "model" in line
    monkeypatch.setattr(git_status.shutil, "get_terminal_size", lambda **kwargs: SimpleNamespace(columns=240, lines=24))
    wide = git_status.build_status_line(state=state)
    assert "main" in wide and "sub" in wide


@pytest.mark.parametrize("width", [40, 60, 80, 120])
def test_subagent_panels_fit_runtime(monkeypatch, width):
    """Render the actual tracker with narrow and wide phase panels"""
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.subagent_view._w", lambda: width)
    buffers = [SubagentBuffer(index=index, prompt="Inspect rendering 世界", label=f"Worker {index}", role="research", phase="Inspect") for index in range(3)]
    tracker = SubagentTracker(buffers=buffers, name="Rendering", phased=True)
    output = StringIO()
    Console(file=output, width=width, color_system=None).print(tracker.render_view(width=width, selected=0))
    assert all(visible_width(s=line) <= width for line in output.getvalue().splitlines())


def test_stream_preserves_markdown_and_refreshes_changed_content(monkeypatch):
    """Keep complete Markdown before viewport clipping and refresh changed text"""
    monkeypatch.setattr(stream_blocks, "get_shell", lambda: None)
    streamer = stream_blocks.BlockStreamer(console=Console(width=40))
    table = "| ID | Value |\n| --- | --- |\n" + "\n".join(
        f"| ROW_{index:03d} | VALUE_{index:03d} |" for index in range(60)
    )
    streamer.update(full_text=table)
    output = StringIO()
    Console(file=output, width=40, color_system=None).print(Text.from_ansi(text=streamer._live_renderable()))
    assert "ROW_000" in output.getvalue()
    assert "ROW_059" in output.getvalue()
    assert "| ROW_059 | VALUE_059 |" not in output.getvalue()
    streamer.update(full_text="First")
    streamer._live_rendered_at = 0.0
    first = streamer._live_renderable()
    assert streamer._live_renderable() is first
    streamer.update(full_text="First second")
    streamer._live_rendered_at = 0.0
    assert streamer._live_renderable() is not first
