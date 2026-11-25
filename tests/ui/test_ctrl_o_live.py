import asyncio
from io import StringIO
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput
from rich.console import Console
from rich.text import Text

from necli.core.models.agent_events import (
    NativeToolProgress,
    StreamChunkReceived,
    StreamLifecycleEvent,
)
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.commands import activity_display
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.rendering import RichBridge
from necli.interfaces.cli.ui.shell_keys import ShellKeyBindings
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.shared.localization import Localization


class LiveShell(ShellOutputMixin):
    """Exercise live providers and keyboard handling with captured static output"""

    def __init__(self, *, settings):
        """Initialize the output channels required by stream rendering"""
        self.ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
        self.app = None
        self.overlay = None
        self._dynamic = {}
        self._dynamic_order = []
        self._dynamic_version = 0
        self._dyn_cache = None
        self._static_tail_blank = True
        self.bridge = RichBridge()
        self.output = []

    def invalidate(self):
        """Invalidate the attached terminal application"""
        if self.app is not None:
            self.app.invalidate()

    def _width(self):
        """Return the test terminal width"""
        return 100

    def print_static_raw(self, text):
        """Record the actual replay ANSI output"""
        self.output.append(text)

    def print_static(self, renderable):
        """Render streamed static blocks through Rich"""
        self.output.append(self.bridge.to_ansi(renderable=renderable, width=100))


@pytest.mark.parametrize("phase", ["reasoning", "answer", "shell", "patch"])
async def test_ctrl_o_during_live_stream(phase, monkeypatch, bound_ui_settings):
    """Toggle through real key input without losing or duplicating live output"""
    shell = LiveShell(settings=bound_ui_settings)
    projection = CliAgentProjection()
    projection.render_store.add_user(text="visible-before-scan")
    projection.render_store.add_scan_group(pairs=[(
        ToolCall(id="scan", command="read", tool_name="read", args={"path": "large-result.txt"}),
        ToolResult(name="read", status="ok", output="HIDDEN_RESULT " * 120_000, source_call_id="scan"),
    )])
    projection.render_store.add_user(text="question")
    answer = "\n".join(f"answer-line-{index}" for index in range(80))
    arguments = '{"command":"live command\\nnext command","background":true}'
    patch_arguments = '{"path":"sample.py","patches":[{"find":"first old line","replace":"first new line"},{"find":"old line","replace":"new line'
    diagnostics = []
    state = SimpleNamespace(
        projection=projection,
        shell=shell,
        agent_queue=SimpleNamespace(busy=True),
        frontend_services=SimpleNamespace(
            diagnostics=SimpleNamespace(record=lambda **event: diagnostics.append(event)),
        ),
    )
    shell.on_ctrl_o = lambda: activity_display._ctrl_o_replay(state=state)
    monkeypatch.setattr(target=activity_display, name="_refresh_status", value=lambda *, state: None)
    ShellKeyBindings(shell=shell).build()
    token = bind_shell(shell=shell)

    try:
        with use_cli_projection(projection=projection):
            projection.stream.emit(event=StreamChunkReceived(kind="reasoning", text="live thought"))

            if phase == "answer":
                projection.stream.emit(event=StreamChunkReceived(kind="finish", text=f"closed paragraph\n\n{answer}"))
            elif phase == "shell":
                projection.stream.emit(event=NativeToolProgress(index=0, name="shell", arguments=arguments))
            elif phase == "patch":
                projection.stream.emit(event=NativeToolProgress(index=0, name="patch_file", arguments=patch_arguments))

            providers = dict(shell._dynamic)
            original_items = list(projection.render_store.items)
            shell.output.clear()

            with create_pipe_input() as pipe:
                app = Application(
                    layout=Layout(container=Window(content=FormattedTextControl(text="input"))),
                    key_bindings=shell.kb,
                    input=pipe,
                    output=DummyOutput(),
                )
                shell.app = app
                started = asyncio.Event()
                runner = asyncio.create_task(coro=app.run_async(pre_run=started.set))
                await asyncio.wait_for(fut=started.wait(), timeout=3)

                async def wait_expanded(*, expanded):
                    """Wait for a keyboard-triggered replay to complete"""
                    while projection.expanded_preview is not expanded:
                        await asyncio.sleep(delay=0.01)

                try:
                    for expanded in (True, False, True):
                        pipe.send_text(data="\x0f")

                        await asyncio.wait_for(fut=wait_expanded(expanded=expanded), timeout=3)

                        assert projection.static_capture is None
                        assert not projection.replay_active
                        assert shell._dynamic == providers
                        assert projection.render_store.items == original_items
                        assert not hasattr(state, "_history_replay_task")
                        console = Console(file=StringIO(), width=100)

                        with console.capture() as frame:
                            for provider in shell._dynamic.values():
                                console.print(provider())

                        visible = frame.get()

                        if phase == "answer":
                            assert Text.from_ansi(text=visible).plain.split() == answer.split()
                        elif phase == "shell":
                            assert visible.count("live command") == 1
                            assert '"background"' not in visible
                            assert "live command next command" in visible
                        elif phase == "patch":
                            assert "sample.py" in visible
                            assert '"patches"' not in visible
                            assert "old line" not in visible
                            assert "new line" not in visible
                finally:
                    app.exit()
                    await runner

            output = Text.from_ansi(text="".join(shell.output)).plain
            assert not diagnostics or all(event["level"] != "error" for event in diagnostics)
            assert output.count("visible-before-scan") == 3
            assert output.count("large-result.txt") == 2
            assert output.count("question") == 3
            assert "HIDDEN_RESULT" not in output

            if phase == "reasoning":
                assert "live thought" not in output
            elif phase == "answer":
                assert output.count("closed paragraph") == 3
                assert "answer-line-79" not in output

            shell.app = None
            console = Console(file=StringIO(), width=100)

            with console.capture() as capture:
                for provider in shell._dynamic.values():
                    console.print(provider())

            dynamic = capture.get()

            if phase == "reasoning":
                assert "live thought" in dynamic
            elif phase == "answer":
                assert "answer-line-79" in dynamic
            elif phase == "shell":
                assert dynamic.count("live command") == 1
            else:
                assert "sample.py" in dynamic
                assert "new line" not in dynamic

            projection.stream.emit(event=StreamChunkReceived(text="finished answer"))
            projection.stream.emit(event=StreamLifecycleEvent(kind="finished", text="finished answer", reasoning="live thought"))
            assert not shell._dynamic
            assert any(item.kind == "assistant" for item in projection.render_store.items)
            assert all(event["level"] != "error" for event in diagnostics)
    finally:
        reset_shell(token=token)
