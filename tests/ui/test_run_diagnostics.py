from types import SimpleNamespace

from rich.console import Console

from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.stream_blocks import BlockStreamer
from necli.interfaces.cli.ui.agent.subagent_view import SubagentTracker
from necli.interfaces.cli.ui.prompt import InputPrompt, _get_clipboard_text


class Sink:
    def __init__(self):
        self.events = []

    def record(self, **entry):
        self.events.append(entry)


def test_stream_markdown_fallback_routes_to_own_sink(monkeypatch):
    import necli.interfaces.cli.ui.agent.stream_blocks as blocks

    def fail_markdown(*args, **kwargs):
        raise ValueError("bad markdown")

    monkeypatch.setattr(blocks, "ResponseMarkdown", fail_markdown)
    first, second = Sink(), Sink()
    stream1 = BlockStreamer(Console(), diagnostics=first)
    stream2 = BlockStreamer(Console(), diagnostics=second)

    assert stream1._make_renderable("first").plain == "first"
    assert len(first.events) == 1
    assert second.events == []
    assert first.events[0]["event_name"] == "ui.stream.markdown_render_failed"
    stream2._make_renderable("second")
    assert len(first.events) == len(second.events) == 1


def test_bind_run_diagnostics_propagates_to_existing_streamer():
    first, second = Sink(), Sink()
    first_projection, second_projection = CliAgentProjection(), CliAgentProjection()
    first_projection.bind_diagnostics(diagnostics=first)
    second_projection.bind_diagnostics(diagnostics=second)

    assert first_projection.stream.block_streamer.diagnostics is first
    assert second_projection.stream.block_streamer.diagnostics is second
    assert first_projection.diagnostics is first and second_projection.diagnostics is second


def test_no_loop_open_table_is_reported_to_own_sink_without_coroutine_leak():
    first, second = Sink(), Sink()
    t1 = SubagentTracker(buffers=[], diagnostics=first)
    t2 = SubagentTracker(buffers=[], diagnostics=second)
    t1._shell = object()
    t2._shell = object()

    t1.open_table()
    assert t1._overlay_task is None
    assert len(first.events) == 1 and second.events == []
    assert first.events[0]["event_name"] == "ui.subagents.table_schedule_failed"

    t2.open_agent(buffer=object())
    assert t2._overlay_task is None
    assert len(first.events) == len(second.events) == 1
    assert second.events[0]["event_name"] == "ui.subagents.agent_schedule_failed"


def test_clipboard_failure_isolation(monkeypatch):
    import necli.interfaces.cli.ui.prompt as prompt

    monkeypatch.setattr(prompt.sys, "platform", "darwin")

    def no_clipboard(**kwargs):
        raise OSError("clipboard unavailable")

    monkeypatch.setattr(prompt.subprocess, "run", no_clipboard)
    first, second = Sink(), Sink()
    assert _get_clipboard_text(diagnostics=first) == ""
    assert len(first.events) == 1 and second.events == []
    assert first.events[0]["event_name"] == "prompt.clipboard_read_failed"
    assert first.events[0]["values"]["error_type"] == "OSError"
    assert _get_clipboard_text(diagnostics=second) == ""
    assert len(first.events) == len(second.events) == 1


def test_input_attach_failure_uses_own_sink(monkeypatch):
    monkeypatch.setattr(InputPrompt, "_bind_paste_keys", lambda self, *, shell: None)
    first, second = Sink(), Sink()
    prompt1, prompt2 = InputPrompt.__new__(InputPrompt), InputPrompt.__new__(InputPrompt)
    for prompt, sink in ((prompt1, first), (prompt2, second)):
        prompt._diagnostics = sink
        prompt._settings = object()

    shell = SimpleNamespace(input_window=None)
    prompt1.attach(shell=shell)
    assert len(first.events) == 1 and second.events == []
    assert first.events[0]["event_name"] == "prompt.image_highlighter_failed"
    prompt2.attach(shell=shell)
    assert len(first.events) == len(second.events) == 1


def test_overlay_key_failure_uses_own_sink():
    sink = Sink()
    prompt = InputPrompt.__new__(InputPrompt)
    prompt._diagnostics = sink

    def fail_key(**kwargs):
        raise ValueError("invalid overlay key")

    touched = []
    prompt._shell = SimpleNamespace(
        overlay=SimpleNamespace(handle_key=fail_key), invalidate=lambda: touched.append(True)
    )
    assert prompt._overlay_owns_keys(key="enter", event=object()) is True
    assert touched == [True]
    assert sink.events[0]["event_name"] == "prompt.overlay_key_failed"
