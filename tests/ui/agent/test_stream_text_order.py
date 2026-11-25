import asyncio
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.application.agent.stream import LiveStream
from necli.core.models.agent_events import NativeToolProgress
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("reset", [False, True])
def test_text_precedes_tools_across_preview_resets(monkeypatch, bound_ui_settings, silent, reset):
    """Keep assistant text before tool output in scrollback and replay without duplicates"""
    output = StringIO()
    console = Console(file=output, width=100, color_system=None)
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_projection.get_shell", lambda: None)
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.get_shell", lambda: None)
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.stream_blocks.print_block", lambda *, renderable: console.print(renderable))
    projection = CliAgentProjection()
    projection.context = SimpleNamespace(silent_console=silent)
    context = SimpleNamespace(
        event_handler=SimpleNamespace(emit=projection.stream.emit),
        tool_catalog=SimpleNamespace(get=lambda *, name: None),
        step_tracker=SimpleNamespace(reset=lambda: None),
        diagnostics=SimpleNamespace(record=lambda **kwargs: None),
    )
    stream = LiveStream(model="model", ctx=context)
    stream.start()
    asyncio.run(main=stream.on_text_update(text="Before the patch"))
    stream.on_native_tool_update(chunks=[{
        "index": 0, "name": "patch_file", "args": "{", "reset": reset,
    }])
    assert projection.stream.text == "Before the patch"
    assert projection.render_store.items[0].payload["text"] == "Before the patch"

    if not silent:
        assert "Before the patch" in output.getvalue()

    console.print("Tool result")
    projection.render_store.add(kind="tool", payload={"marker": "Tool result"})
    stream.on_native_tool_update(chunks=[{
        "index": 1, "name": "shell", "args": "{", "reset": True,
    }])
    assert 0 not in projection.stream.native_tools
    stream.stop()
    assert [item.kind for item in projection.render_store.items] == ["assistant", "tool"]
    assert projection.stream.native_tools[1].name == "shell"
    assert isinstance(projection.stream.native_tools[1], NativeToolProgress)

    if silent:
        assert "Before the patch" not in output.getvalue()
    else:
        assert output.getvalue().count("Before the patch") == 1
        assert output.getvalue().index("Before the patch") < output.getvalue().index("Tool result")
