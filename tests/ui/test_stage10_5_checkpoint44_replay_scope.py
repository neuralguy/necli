import asyncio
import io
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.commands import activity_display
from necli.interfaces.cli.ui.agent import replay as history
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import get_cli_projection, use_cli_projection
from necli.interfaces.cli.ui.agent.render_store import RenderStore


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, **kwargs):
        self.events.append(kwargs)


def test_welcome_capture_is_owned_by_the_projection(monkeypatch):
    first = CliAgentProjection()
    second = CliAgentProjection()
    history.set_welcome_capture(capture="WELCOME A", projection=first)
    history.set_welcome_capture(capture="WELCOME B\n", projection=second)
    output = []
    monkeypatch.setattr(history, "_raw", lambda text: output.append(text))
    with use_cli_projection(projection=first):
        history._replay_welcome()
    with use_cli_projection(projection=second):
        history._replay_welcome()
    history._replay_welcome()  # No process-global fallback.
    assert output == ["WELCOME A\n", "WELCOME B\n"]


def test_preview_flags_are_run_owned_and_do_not_leak_to_unbound_calls():
    first, second = CliAgentProjection(), CliAgentProjection()
    with use_cli_projection(projection=first):
        tool_view.set_expanded_preview(active=True)
        assert tool_view.is_expanded_preview()
        with use_cli_projection(projection=second):
            assert not tool_view.is_expanded_preview()
            tool_view.set_expanded_preview(active=False)
        assert tool_view.is_expanded_preview()
    assert not tool_view.is_expanded_preview()
    tool_view.set_expanded_preview(active=True)  # Does not configure another run.
    with use_cli_projection(projection=second):
        assert not tool_view.is_expanded_preview()


def test_nested_replay_buffers_restore_parent_without_mixing(monkeypatch):
    projection = CliAgentProjection()
    output = []
    monkeypatch.setattr(
        history,
        "get_shell",
        lambda: SimpleNamespace(
            print_static_raw=lambda *, text: output.append(text),
            bridge=SimpleNamespace(color_system="standard"),
        ),
    )
    with use_cli_projection(projection=projection):
        old_capture = Console(file=io.StringIO())
        projection.static_capture = old_capture
        outer_close = history._open_sink()
        outer = history._REPLAY_SINK.get()
        history._raw("outer-start")
        inner_close = history._open_sink()
        history._raw("inner")
        inner_close()
        assert history._REPLAY_SINK.get() is outer
        assert projection.static_capture is outer[0]
        history._raw("outer-end")
        outer_close()
        assert history._REPLAY_SINK.get() is None
        assert projection.static_capture is old_capture
    assert output == ["outer-startinnerouter-end"]


def test_interleaved_async_replays_never_share_output_or_welcome(monkeypatch):
    first, second = CliAgentProjection(), CliAgentProjection()
    history.set_welcome_capture(capture="A", projection=first)
    history.set_welcome_capture(capture="B", projection=second)
    results = {}
    monkeypatch.setattr(history, "get_shell", lambda: None)

    async def run(label, projection):
        with use_cli_projection(projection=projection):
            close = history._open_sink()
            sink = history._REPLAY_SINK.get()
            history._replay_welcome()
            history._raw(label)
            await asyncio.sleep(0)
            assert history._REPLAY_SINK.get() is sink
            assert get_cli_projection() is projection
            results[label] = sink[1].getvalue()
            # Avoid writing test-only content to the real terminal on close.
            sink[1].seek(0)
            sink[1].truncate(0)
            close()
            assert projection.static_capture is None

    asyncio.run(_gather(run("1", first), run("2", second)))
    assert results == {"1": "A\n1", "2": "B\n2"}


async def _gather(*tasks):
    await asyncio.gather(*tasks)


def test_replay_exception_restores_active_flag_capture_and_sink(monkeypatch):
    projection = CliAgentProjection()
    projection.replay_active = True  # Nested invocation must preserve the prior state.
    previous_capture = Console(file=io.StringIO())
    projection.static_capture = previous_capture
    monkeypatch.setattr(
        history, "_replay_inner", lambda *, store: (_ for _ in ()).throw(ValueError("bad payload"))
    )
    monkeypatch.setattr(
        history,
        "get_shell",
        lambda: SimpleNamespace(
            print_static_raw=lambda *, text: None, bridge=SimpleNamespace(color_system="standard")
        ),
    )
    store = RenderStore()
    store.add_user(text="value")
    with use_cli_projection(projection=projection):
        with pytest.raises(ValueError, match="bad payload"):
            history.replay(store=store, expand=True)
        assert history._REPLAY_SINK.get() is None
        assert projection.static_capture is previous_capture
        assert projection.replay_active
        assert tool_view.is_expanded_preview()


def test_sink_open_failure_cannot_leave_replay_active(monkeypatch):
    projection = CliAgentProjection()
    store = RenderStore()
    store.add_user(text="item")
    monkeypatch.setattr(
        history, "_open_sink", lambda: (_ for _ in ()).throw(OSError("console failed"))
    )
    with use_cli_projection(projection=projection):
        with pytest.raises(OSError, match="console failed"):
            history.replay(store=store)
        assert not projection.replay_active
        assert history._REPLAY_SINK.get() is None


def test_bad_replay_items_diagnose_only_the_bound_run(monkeypatch):
    first_sink, second_sink = Diagnostics(), Diagnostics()
    first = CliAgentProjection(diagnostics=first_sink)
    second = CliAgentProjection(diagnostics=second_sink)
    store = RenderStore()
    store.add_user(text="hello")
    monkeypatch.setattr(
        history, "_replay_item", lambda **kwargs: (_ for _ in ()).throw(ValueError("broken item"))
    )
    with use_cli_projection(projection=first):
        history._replay_inner(store=store)
    with use_cli_projection(projection=second):
        history._replay_inner(store=store)
    assert len(first_sink.events) == len(second_sink.events) == 1
    assert first_sink.events[0]["event_name"] == "ui.replay.item_failed"
    assert first_sink.events[0]["values"]["kind"] == "user"
    assert "ValueError" in second_sink.events[0]["values"]["traceback"]


def test_ctrl_o_reads_tool_output_from_own_projection(monkeypatch, bound_ui_settings):
    """Replay each projection with its own active mode and character budget"""
    one, two = CliAgentProjection(), CliAgentProjection()
    one.render_store.add_tool(call=ToolCall(command="first"), result=ToolResult(name="shell", status="ok", output="one"))
    two.render_store.add_tool(call=ToolCall(command="second"), result=ToolResult(name="shell", status="ok", output="two"))
    calls = []
    monkeypatch.setattr(activity_display, "clear_terminal", lambda: None)
    monkeypatch.setattr(activity_display, "_refresh_status", lambda *, state: None)
    monkeypatch.setattr(activity_display, "replay", lambda *, store, expand, max_chars: calls.append((get_cli_projection(), store, expand, max_chars)))
    for projection in (one, two, one):
        state = SimpleNamespace(
            projection=projection, shell=None,
            frontend_services=SimpleNamespace(diagnostics=Diagnostics()),
        )
        activity_display._ctrl_o_replay(state=state)
    assert calls == [
        (one, one.render_store, True, 500_000),
        (two, two.render_store, True, 500_000),
        (one, one.render_store, False, 100_000),
    ]
    assert get_cli_projection() is None


def test_session_replay_binds_projection_even_when_called_outside_its_scope(monkeypatch):
    first, second = CliAgentProjection(), CliAgentProjection()
    calls = []
    history_store = RenderStore()
    history_store.add_user(text="saved history")
    monkeypatch.setattr(history, "build_session_render_store", lambda *, session: history_store)

    def show(*, store, expand):
        calls.append((get_cli_projection(), store, expand))

    monkeypatch.setattr(history, "replay", show)
    for projection in (first, second):
        result = history.print_session_history(
            session=SimpleNamespace(latest_compression=None),
            store=projection.render_store,
            projection=projection,
        )
        assert result is projection.render_store
    assert calls == [(first, first.render_store, False), (second, second.render_store, False)]
    assert get_cli_projection() is None


@pytest.mark.parametrize("result_format", ["structured", "legacy", "missing"])
def test_session_replay_hides_finish_blocks_and_keeps_answer(monkeypatch, bound_ui_settings, result_format):
    """Replay completion text once without exposing its control invocation"""
    messages = [
        Message(
            role="tool_call",
            content="",
            tool_calls=[
                {"id": "read-call", "name": "read", "args": {"path": "note.txt"}},
                {"id": "finish-call", "name": "finish", "args": {"text": "Final answer"}},
            ],
        ),
    ]

    if result_format == "structured":
        messages.append(Message(
            role="tool_result",
            content="",
            tool_results=[
                {"name": "read", "output": "note contents", "source_call_id": "read-call"},
                {"name": "finish", "output": "Final answer", "source_call_id": "finish-call"},
            ],
        ))
    elif result_format == "legacy":
        messages.append(Message(
            role="tool_result", content="$ read\nnote contents\n$ finish\nFinal answer",
        ))

    messages.append(Message(role="assistant", content="Final answer"))
    output = []

    def capture(*, text):
        """Capture the rendered terminal history"""
        output.append(text)

    monkeypatch.setattr(history, "_raw", capture)
    store = history.print_session_history(
        session=SimpleNamespace(messages=messages, latest_compression=None), projection=CliAgentProjection(),
    )
    rendered = "".join(output)
    assert rendered.count("Final answer") == 1
    assert "finish" not in rendered
    assert [item.payload["text"] for item in store.items if item.kind == "assistant"] == ["Final answer"]
    assert all(
        item.payload["call"]["tool_name"] == "read"
        for item in store.items if item.kind in {"tool", "command_only"}
    )


def test_invalid_plan_fields_diagnose_only_own_run(monkeypatch):
    sink = Diagnostics()
    projection = CliAgentProjection(diagnostics=sink)
    monkeypatch.setattr(history, "_out", lambda: Console(file=io.StringIO()))
    monkeypatch.setattr(history, "render_plan_panel", lambda **kwargs: "plan")
    with use_cli_projection(projection=projection):
        history._replay_plan(
            plan={"goal": "check", "steps": [{"title": "a", "status": "alien"}]},
            focus_index="broken",
        )
    assert [event["event_name"] for event in sink.events] == [
        "ui.replay.invalid_plan_status",
        "ui.replay.invalid_plan_focus",
    ]


def test_raw_output_failure_uses_the_bound_diagnostics(monkeypatch):
    sink = Diagnostics()
    projection = CliAgentProjection(diagnostics=sink)
    monkeypatch.setattr(history, "get_shell", lambda: None)

    def failed_write(text):
        raise OSError("broken output")

    monkeypatch.setattr(history.sys, "__stdout__", SimpleNamespace(write=failed_write))
    with use_cli_projection(projection=projection):
        history._raw("text")
    assert [event["event_name"] for event in sink.events] == ["ui.replay.raw_write_failed"]
    assert sink.events[0]["values"]["error_type"] == "OSError"
