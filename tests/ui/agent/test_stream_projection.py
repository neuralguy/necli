from contextvars import copy_context
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console
from rich.text import Text

from necli.application.agent.stream import LiveStream
from necli.core.models.agent_events import (
    NativeToolProgress,
    StreamChunkReceived,
    StreamLifecycleEvent,
    ToolStarted,
)
from necli.core.models.tools import ToolCall
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.latex import convert_latex_fragment
from necli.interfaces.cli.ui.agent import stream_projection, stream_view
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.stream_projection import StreamProjection
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


class Projection:
    """Provide the projection state consumed by stream rendering"""

    def __init__(self) -> None:
        """Initialize projection replay and context state"""
        from necli.interfaces.cli.ui.agent.render_store import RenderStore

        self.render_store = RenderStore()
        self.context = None
        self.latex_converter = None
        self.expanded_preview = False


def test_stream_projection_renders_and_stores_text_reasoning_and_native_lifecycle(
    monkeypatch,
) -> None:
    """Render streamed content once and retain raw reasoning for replay"""
    output = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_blocks.print_block",
        lambda *, renderable: output.append(renderable),
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_projection.print_block",
        lambda *, renderable: output.append(renderable),
    )
    projection = Projection()
    stream = StreamProjection(projection=projection)

    stream.emit(StreamLifecycleEvent(kind="started", index=7))
    stream.emit(StreamChunkReceived(text="Reasoning draft", kind="reasoning"))
    stream.emit(StreamChunkReceived(text="Reasoning updated", kind="reasoning"))
    stream.emit(NativeToolProgress(index=0, name="shell", arguments='{"command":"pwd"}'))
    stream.emit(StreamLifecycleEvent(kind="native_tools"))
    stream.emit(StreamChunkReceived(text="# Answer\n\nDone"))
    stream.emit(
        StreamLifecycleEvent(
            kind="finished", text="# Answer\n\nDone", reasoning="Reasoning updated"
        )
    )

    # Markdown streaming stores heading and paragraph as separate blocks.
    assert len(output) == 3
    assert [item.kind for item in projection.render_store.items] == ["reasoning", "assistant"]
    assert projection.render_store.items[0].payload["text"] == "Reasoning updated"
    assert projection.render_store.items[1].payload["text"] == "# Answer\n\nDone"
    assert projection.render_store.items[1].payload["message_num"] == 7
    captured = Console(record=True, width=80)
    for renderable in output:
        captured.print(renderable)
    assert "Answer" in captured.export_text()


@pytest.mark.parametrize("previous_reasoning", ["", "Previous reasoning"])
@pytest.mark.parametrize("index", [1, 2])
def test_new_response_shows_reasoning_without_overwriting_previous_history(
    monkeypatch, previous_reasoning, index,
) -> None:
    """Display fresh reasoning when a later response reuses an iteration number"""
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 100,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    projection = CliAgentProjection()
    projection.static_capture = Console(record=True, width=100)
    stream = projection.stream

    with use_cli_projection(projection=projection):
        stream.emit(event=StreamLifecycleEvent(kind="started", index=index))

        if previous_reasoning:
            stream.emit(event=StreamChunkReceived(kind="reasoning", text=previous_reasoning))

        stream.emit(event=StreamLifecycleEvent(kind="finished", index=index, reasoning=previous_reasoning))
        previous_item = stream.reasoning_item
        stream.emit(event=StreamLifecycleEvent(kind="started", index=index))
        stream.emit(event=StreamChunkReceived(kind="reasoning", text="Fresh reasoning"))
        visible = RichBridge().to_ansi(renderable=dynamic["stream"](), width=100)
        assert Text.from_ansi(text=visible).plain.count("Fresh reasoning") == 1
        assert not stream.reasoning_printed
        assert stream.reasoning_item is not previous_item
        stream.emit(event=StreamLifecycleEvent(kind="finished", index=index, reasoning="Fresh reasoning"))

    reasoning_items = [item.payload["text"] for item in projection.render_store.items if item.kind == "reasoning"]

    if previous_reasoning:
        assert reasoning_items == [previous_reasoning, "Fresh reasoning"]
        assert previous_item.payload["text"] == previous_reasoning
    else:
        assert reasoning_items == ["Fresh reasoning"]

    assert projection.static_capture.export_text().count("Fresh reasoning") == 1


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("tool_name", ["read", "finish"])
def test_native_preview_reset_preserves_reasoning(monkeypatch, tmp_path, silent, tool_name) -> None:
    """Retain reasoning across tool preview resets without duplicate static output"""
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 80,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    projection = CliAgentProjection()
    projection.context = SimpleNamespace(silent_console=silent)
    projection.static_capture = Console(record=True, width=80)
    context = SimpleNamespace(
        event_handler=SimpleNamespace(emit=projection.stream.emit),
        tool_catalog=SimpleNamespace(get=lambda *, name: None),
        diagnostics=None,
    )
    stream = LiveStream(model="sample", ctx=context)

    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default),
        file=tmp_path / "ui.toml",
    )

    with use_cli_projection(projection=projection), use_ui_settings(settings=settings):
        projection.stream.emit(event=StreamLifecycleEvent(kind="started", index=1))
        stream.on_reasoning_update(text="Retained reasoning")
        stream.on_native_tool_update(chunks=[{
            "index": 0, "name": tool_name, "args": '{"path":"sample.py"}', "reset": True,
        }])

        assert projection.stream.reasoning == "Retained reasoning"
        assert [item.kind for item in projection.render_store.items] == ["reasoning"]
        assert projection.stream.reasoning_printed

        stream.on_native_tool_update(chunks=[{
            "index": 0, "name": tool_name, "args": '{"path":"other.py"}', "reset": True,
        }])
        projection.stream.emit(event=StreamLifecycleEvent(
            kind="finished", reasoning="Retained reasoning",
        ))
        output = projection.static_capture.export_text()

        if silent:
            assert "Retained reasoning" not in output
        else:
            assert output.count("Retained reasoning") == 1

        assert len(projection.render_store.items) == 1
        projection.stream.emit(event=StreamLifecycleEvent(kind="started", index=2))
        assert projection.stream.reasoning == ""
        assert not projection.stream.reasoning_printed
        assert projection.stream.reasoning_item is None


@pytest.mark.parametrize("tool_name", ["skill", "shell", "patch_file"])
def test_native_preview_keeps_reasoning_static_without_live_duplicates(
    monkeypatch, bound_ui_settings, tool_name,
) -> None:
    """Keep reasoning in scrollback across native tool previews and resets"""
    shell = ShellOutputMixin()
    shell._dynamic = {}
    shell._dynamic_order = []
    shell._dynamic_version = 0
    shell._static_tail_blank = True
    shell._dyn_cache = None
    shell.overlay = None
    shell.app = None
    shell.bridge = RichBridge()
    shell.term = Console(record=True, width=100)
    shell.ui = SimpleNamespace(settings=bound_ui_settings)
    shell._width = lambda: 100
    shell._term_rows = lambda: 24
    shell._dynamic_row_budget = lambda: 24
    shell.invalidate = lambda: None
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.tool_view.get_shell",
        name=lambda: shell,
    )
    monkeypatch.setattr(
        target=stream_projection, name="prepare_tool_preview",
        value=lambda **kwargs: SimpleNamespace(render=lambda **kw: Text(text="Tool preview marker")),
    )
    projection = CliAgentProjection()
    context = SimpleNamespace(
        event_handler=SimpleNamespace(emit=projection.stream.emit),
        tool_catalog=SimpleNamespace(get=lambda *, name: None),
        diagnostics=None,
    )
    stream = LiveStream(model="sample", ctx=context)

    with use_cli_projection(projection=projection):
        projection.stream.emit(event=StreamLifecycleEvent(kind="started", index=1))
        stream.on_reasoning_update(text="Persistent thought marker")
        assert "Persistent thought marker" in shell._dynamic_ansi()

        for reset in [False, True]:
            stream.on_native_tool_update(chunks=[{
                "index": 0, "name": tool_name, "args": "{}", "reset": reset,
            }])
            live = shell._dynamic_ansi()
            assert "Tool preview marker" in live
            assert "Persistent thought marker" not in live
            assert shell.term.export_text(clear=False).count("Persistent thought marker") == 1

        projection.stream.emit(event=NativeToolProgress(
            index=0, name="", arguments="", finished=True,
        ))
        assert shell._dynamic_ansi() == ""
        assert shell.term.export_text(clear=False).count("Persistent thought marker") == 1
        assert len(projection.render_store.items) == 1


@pytest.mark.parametrize("frames", [["a", "b", "c"], ["x"]])
def test_partial_tool_spinner_uses_elapsed_time(monkeypatch, frames) -> None:
    """Keep rapid redraws stable and cycle configured frames by elapsed time"""
    clock = SimpleNamespace(now=0.0)
    rendered_frames = []
    monkeypatch.setattr(target=stream_projection.time, name="monotonic", value=lambda: clock.now)
    monkeypatch.setattr(target=stream_view, name="spinner_frames", value=lambda: frames)
    stream = StreamProjection(projection=Projection())
    stream.native_tools[0] = NativeToolProgress(
        index=0, name="shell", arguments='{"command":"pwd"}'
    )

    for now in [0.0, 0.01, 0.14, 0.16, 0.31, 0.46]:
        clock.now = now
        _, tool = stream._live_renderable().renderables
        (header,) = tool.renderables
        rendered_frames.append(header.plain.split(maxsplit=1)[0])

    assert rendered_frames == [
        frames[0], frames[0], frames[0], frames[1 % len(frames)],
        frames[2 % len(frames)], frames[0],
    ]


@pytest.mark.parametrize("tool_name,arguments", [
    ("patch_file", '{"path":"sample.py"}'),
    ("create_file", '{"path":"sample.py"}'),
])
def test_native_tool_spinner_is_shared_across_write_tools(
    monkeypatch, tool_name, arguments,
) -> None:
    """Display the same live spinner for file-writing tool arguments"""
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 80,
    )
    monkeypatch.setattr(target=stream_projection, name="get_shell", value=lambda: shell)
    monkeypatch.setattr(target=stream_view, name="spinner_frames", value=lambda: ["first", "second"])
    stream = StreamProjection(projection=Projection())
    stream.started_at = 0.0
    now = 0.0
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_projection.time.monotonic", lambda: now
    )

    stream.emit(NativeToolProgress(index=0, name=tool_name, arguments=arguments))
    assert "stream" in dynamic
    _, tool = dynamic["stream"]().renderables
    (first,) = tool.renderables
    now = 0.16
    _, tool = dynamic["stream"]().renderables
    (second,) = tool.renderables
    assert first.plain.partition(" ")[0] == "first"
    assert second.plain == f"second{first.plain.removeprefix('first')}"
    assert second.plain.partition("(")[2] == "sample.py)"

    stream.emit(NativeToolProgress(index=0, name="", arguments="", finished=True))
    assert "stream" not in dynamic


@pytest.mark.parametrize("tool_name", ["patch_file", "create_file"])
def test_native_stream_preview_prevents_duplicate_tool_indicator(monkeypatch, tool_name) -> None:
    """Avoid a second execution indicator while a native tool preview is active"""
    projection = Projection()
    projection.stream = StreamProjection(projection=projection)
    projection.stream.native_tools[0] = NativeToolProgress(
        index=0, name=tool_name, arguments='{"path":"sample.py"}'
    )
    presenter = RichAgentPresenter(
        projection=projection,
        shell=SimpleNamespace(),
        ui=SimpleNamespace(),
        processes=None,
    )
    raised = []
    monkeypatch.setattr(
        presenter, "_raise_tool_zone",
        lambda *, call, detail: raised.append((call.tool_name, detail)),
    )
    call = ToolCall(tool_name=tool_name, command="", args={"path": "sample.py"})

    presenter.emit(ToolStarted(call=call))
    assert raised == []

    projection.stream.native_tools.clear()
    presenter.emit(ToolStarted(call=call))
    assert raised == [(tool_name, "sample.py")]


@pytest.mark.parametrize("tool_name", ["create_file", "patch_file"])
def test_reasoning_after_text_keeps_streamed_write_heading(monkeypatch, tool_name) -> None:
    """Keep the write heading visible after interleaved reasoning updates"""
    dynamic = {}
    printed = []
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 100,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_blocks.get_shell",
        name=lambda: shell,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_blocks.print_block",
        name=lambda *, renderable: printed.append(renderable),
    )
    projection = CliAgentProjection()
    context = SimpleNamespace(
        event_handler=SimpleNamespace(emit=projection.stream.emit),
        tool_catalog=SimpleNamespace(get=lambda *, name: None),
        diagnostics=None,
    )
    stream = LiveStream(model="sample", ctx=context)
    projection.stream.emit(event=StreamLifecycleEvent(kind="started"))
    projection.stream.emit(event=StreamChunkReceived(text="Before editing"))
    stream.on_native_tool_update(chunks=[{
        "index": 0, "name": tool_name, "args": '{"path":"sample.py",',
    }])
    stream.on_reasoning_update(text="Continuing reasoning")
    captured = Console(record=True, width=100)

    with use_cli_projection(projection=projection):
        captured.print(dynamic["stream"]())

    assert "sample.py" in captured.export_text()
    assert "block" not in dynamic
    assert len(printed) == 1
    assert projection.render_store.items[0].payload["text"] == "Before editing"
    assert projection.render_store.items[1].payload["text"] == "Continuing reasoning"


@pytest.mark.parametrize("tool_name", ["create_file", "patch_file"])
def test_write_heading_follows_argument_updates_and_resumes_pending_call(monkeypatch, tool_name) -> None:
    """Show the call receiving arguments and resume the remaining call on completion"""
    dynamic = {}
    events = []
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 100,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    projection = CliAgentProjection()

    def emit(*, event):
        """Forward application events to the production stream projection"""
        events.append(event)
        projection.stream.emit(event=event)

    context = SimpleNamespace(
        event_handler=SimpleNamespace(emit=emit),
        tool_catalog=SimpleNamespace(get=lambda *, name: None),
        diagnostics=None,
    )
    stream = LiveStream(model="sample", ctx=context)
    projection.stream.emit(event=StreamLifecycleEvent(kind="started"))

    for index, path in [(0, "first.py"), (1, "second.py")]:
        stream.on_native_tool_update(chunks=[{
            "index": index, "name": tool_name, "args": f'{{"path":"{path}",',
        }])

    captured = Console(record=True, width=100)

    with use_cli_projection(projection=projection):
        captured.print(dynamic["stream"]())

    output = captured.export_text()
    assert "second.py" in output
    assert "first.py" not in output
    events.clear()
    stream.on_native_tool_update(chunks=[{"index": 0, "args": '"content":"'}])
    assert [event.index for event in events if isinstance(event, NativeToolProgress)] == [0]

    with use_cli_projection(projection=projection):
        captured.print(dynamic["stream"]())

    output = captured.export_text()
    assert "first.py" in output
    assert "second.py" not in output
    projection.stream.emit(event=NativeToolProgress(index=0, name="", arguments="", finished=True))

    with use_cli_projection(projection=projection):
        captured.print(dynamic["stream"]())

    output = captured.export_text()
    assert "second.py" in output
    assert "first.py" not in output
    projection.stream.emit(event=NativeToolProgress(index=1, name="", arguments="", finished=True))
    assert dynamic == {}


@pytest.mark.parametrize("tool_name", ["read", "grep"])
def test_scan_tools_hide_previews_without_hiding_other_tools(monkeypatch, tool_name) -> None:
    """Hide scan previews and execution indicators while preserving other live tools"""
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 100,
    )
    monkeypatch.setattr(
        target="necli.interfaces.cli.ui.agent.stream_projection.get_shell",
        name=lambda: shell,
    )
    projection = Projection()
    projection.stream = StreamProjection(projection=projection)
    presenter = RichAgentPresenter(
        projection=projection,
        shell=shell,
        ui=SimpleNamespace(),
        processes=None,
    )
    raised = []
    monkeypatch.setattr(
        target=presenter,
        name="_raise_tool_zone",
        value=lambda *, call, detail: raised.append(call),
    )
    call = ToolCall(tool_name=tool_name, command="", args={"path": "sample.py"})
    presenter.emit(event=ToolStarted(call=call))
    presenter.emit(event=NativeToolProgress(
        index=0, name=tool_name, arguments='{"path":"sample.py"}',
    ))
    presenter.emit(event=ToolStarted(call=call))

    assert dynamic == {}
    assert raised == []
    assert projection.stream.native_tools[0].name == tool_name

    presenter.emit(event=NativeToolProgress(
        index=1, name="patch_file", arguments='{"path":"visible.py"}',
    ))
    captured = Console(record=True, width=100)
    captured.print(dynamic["stream"]())
    output = captured.export_text()
    assert "visible.py" in output
    assert "sample.py" not in output

    presenter.emit(event=NativeToolProgress(index=1, name="", arguments="", finished=True))
    assert dynamic == {}
    presenter.emit(event=StreamChunkReceived(kind="reasoning", text="Visible reasoning"))
    captured.print(dynamic["stream"]())
    assert projection.stream.reasoning == "Visible reasoning"
    assert "Visible reasoning" in captured.export_text()


def test_stream_projection_silent_context_stores_without_rendering(monkeypatch) -> None:
    """Persist stream replay content without terminal output in silent mode"""

    class Context:
        silent_console = True

    cleared = []

    class Shell:
        def clear_dynamic(self, *, key):
            cleared.append(key)

    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_projection.get_shell", lambda: Shell()
    )
    projection = Projection()
    projection.context = Context()
    stream = StreamProjection(projection=projection)

    stream.emit(StreamLifecycleEvent(kind="started"))
    stream.emit(StreamChunkReceived(text="Thought", kind="reasoning"))
    stream.emit(StreamChunkReceived(text="Final answer"))
    stream.dynamic = True
    stream.emit(StreamLifecycleEvent(kind="finished", text="Final answer", reasoning="Thought"))

    assert [item.kind for item in projection.render_store.items] == ["reasoning", "assistant"]
    assert projection.render_store.items[0].payload["text"] == "Thought"
    assert projection.render_store.items[1].payload["text"] == "Final answer"
    assert cleared == ["stream"]


@pytest.mark.parametrize("kind", ["text", "finish"])
@pytest.mark.parametrize("prefix", ["", "Introduction\n\n"])
def test_math_redraw_outside_projection_context(monkeypatch, bound_ui_settings, kind, prefix) -> None:
    """Render live math through shell output after leaving the agent context"""
    shell = ShellOutputMixin()
    shell._dynamic = {}
    shell._dynamic_zone_cache = {}
    shell.dynamic_render_metrics = {"invalidations": 0, "conversions": 0, "render_seconds": 0.0}
    shell.ui = SimpleNamespace(settings=bound_ui_settings)
    shell._dynamic_order = []
    shell._dynamic_version = 0
    shell._static_tail_blank = True
    shell._dyn_cache = None
    shell.overlay = None
    shell.app = None
    shell.bridge = RichBridge()
    shell._width = lambda: 80
    shell._term_rows = lambda: 24
    shell._dynamic_row_budget = lambda: 24
    shell.invalidate = lambda: None
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_blocks.get_shell", lambda: shell
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.stream_blocks.print_block",
        lambda *, renderable: None,
    )
    projection = CliAgentProjection()
    stream = projection.stream
    projection.latex_converter = convert_latex_fragment

    with use_cli_projection(projection=projection):
        stream.emit(event=StreamChunkReceived(kind=kind, text=prefix + r"Formula: $\alpha$"))

    rendered = copy_context().run(shell._dynamic_ansi)
    assert "α" in rendered

    with use_cli_projection(projection=projection):
        stream.emit(event=StreamChunkReceived(kind=kind, text=prefix + r"Formula: $\alpha + \beta$"))

    stream.block_streamer._live_rendered_at = 0.0
    rendered = copy_context().run(shell._dynamic_ansi)
    assert "α+ β" in rendered
    stream.block_streamer.finalize()
    assert "block" not in shell._dynamic


def test_math_redraw_uses_own_projection_converter() -> None:
    """Keep deferred math rendering isolated from another projection context"""
    projection = CliAgentProjection()
    stream = projection.stream
    projection.latex_converter = lambda fragment: "own-converter"
    other = SimpleNamespace(latex_converter=lambda fragment: "other-converter")

    with use_cli_projection(projection=other):
        rendered = RichBridge().to_ansi(
            renderable=stream.block_streamer._make_renderable(block_text=r"Formula: $\alpha$"),
            width=80,
        )

    assert "own-converter" in rendered
    assert "other-converter" not in rendered

    projection.latex_converter = lambda fragment: "updated-converter"
    rendered = RichBridge().to_ansi(
        renderable=stream.block_streamer._make_renderable(block_text=r"Formula: $\alpha$"),
        width=80,
    )
    assert "updated-converter" in rendered
    assert "own-converter" not in rendered


def test_reasoning_math_redraw_uses_own_projection_converter() -> None:
    """Render deferred reasoning with its owner after the event context exits"""
    projection = CliAgentProjection()
    stream = projection.stream
    projection.latex_converter = convert_latex_fragment
    stream.reasoning = r"Formula: $\alpha$"
    fragments = []

    def convert(fragment: str) -> str:
        """Record fragments and render them through the installed parser"""
        fragments.append(fragment)
        return convert_latex_fragment(fragment=fragment)

    projection.latex_converter = convert
    other = SimpleNamespace(latex_converter=lambda fragment: "other-converter")

    rendered = RichBridge().to_ansi(
        renderable=copy_context().run(stream._live_renderable), width=80
    )
    assert "Formula" in rendered
    assert fragments == [r"\alpha"]

    with use_cli_projection(projection=other):
        rendered = RichBridge().to_ansi(renderable=stream._live_renderable(), width=80)

    assert "Formula" in rendered
    assert fragments == [r"\alpha"]
    assert "other-converter" not in rendered


@pytest.mark.parametrize("reliable_revision", [True, False])
def test_live_frame_refreshes_layout_without_redecoding_arguments(monkeypatch, bound_ui_settings, reliable_revision):
    """Restyle and reflow a running preview independently of JSON decoding"""
    state = SimpleNamespace(width=72)
    monkeypatch.setattr(target=stream_projection.time, name="monotonic", value=lambda: 10.0)
    shell = SimpleNamespace(_width=lambda: state.width)
    monkeypatch.setattr(target=stream_projection, name="get_shell", value=lambda: shell)
    prepare = Mock(wraps=stream_projection.prepare_tool_preview)
    extract = Mock(wraps=stream_projection.extract_tool_argument)
    monkeypatch.setattr(target=stream_projection, name="prepare_tool_preview", value=prepare)
    monkeypatch.setattr(target=stream_projection, name="extract_tool_argument", value=extract)

    if not reliable_revision:
        monkeypatch.setattr(target=bound_ui_settings, name="appearance_revision", value=None)

    projection = Projection()
    stream = StreamProjection(projection=projection)
    stream.reasoning = "One thought " * 30 + "Final thought"
    body = '{"path":"sample.py","content":"Current draft'
    stream.native_tools[0] = NativeToolProgress(index=0, name="create_file", arguments=body)
    bridge = RichBridge()

    def frame():
        """Render through the same Rich bridge as the live shell"""
        return bridge.to_ansi(renderable=stream._live_renderable(), width=state.width)

    initial = frame()
    assert "Current draft" not in initial
    frame()
    assert prepare.call_count == 2 - reliable_revision
    extract.assert_called_once()

    state.width = 100
    wider = frame()
    assert Text.from_ansi(text=wider).plain != Text.from_ansi(text=initial).plain
    assert prepare.call_count == 3 - reliable_revision

    projection.expanded_preview = True
    expanded = frame()
    assert "Final thought" in expanded
    assert body in Text.from_ansi(text=expanded).plain
    bound_ui_settings.set_value(key="colors.dim_text", value="#123456")
    restyled = frame()
    assert restyled != expanded
    assert Text.from_ansi(text=restyled).plain == Text.from_ansi(text=expanded).plain
    extract.assert_called_once()

    stream.native_tools.clear()
    stream.native_tools[1] = NativeToolProgress(index=1, name="create_file", arguments='{"path":"other.py"')
    assert "other.py" in frame()
    assert extract.call_count == 2
