import asyncio
import json
import threading
from contextvars import Context
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.application.agent.subagents.control import SubagentControl
from necli.application.sessions.compression import CompressionService
from necli.application.workspace_context import use_working_dir
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import (
    HistoryArchived,
    NativeToolProgress,
    StreamLifecycleEvent,
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    ToolBatchFinished,
    ToolBatchStarted,
    ToolFinished,
    ToolStarted,
)
from necli.core.models.archive import ArchivedMapping
from necli.core.models.background import BackgroundJobSnapshot
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.interfaces.cli.ui.agent import background_view, stream_projection, tool_view
from necli.interfaces.cli.ui.agent import presenter as presenter_module
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.replay import (
    build_session_render_store,
    session_history_tail_start,
)
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


def _presenter(*, shell=None):
    """Supply run-local collaborators rather than the removed global Shell."""
    if shell is None:
        shell = SimpleNamespace()
    return RichAgentPresenter(
        projection=CliAgentProjection(),
        shell=shell,
        ui=SimpleNamespace(settings=current_ui_settings()),
        processes=object(),
    )


def test_subagent_usage_is_deduplicated_per_task_iteration(monkeypatch) -> None:
    """Account each subagent response once in the presentation counters"""
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.subagent_view.get_shell", lambda: None)
    monkeypatch.setattr("necli.interfaces.cli.ui.agent.working_view.get_shell", lambda: None)
    projection = CliAgentProjection()
    projection.session = SimpleNamespace()
    projection.working = SimpleNamespace(
        usages=[], subagent_ai_requests=0, subagent_calls=0, invalidate=lambda: None,
    )
    projection.working.add_subagent_usage = lambda **usage: projection.working.usages.append(usage)
    projection.emit(
        SubagentRunStarted(
            run_id="r",
            tasks=(SubagentTask(prompt="a", role="one"), SubagentTask(prompt="b", role="two")),
            model_labels=("m1", "m2"),
            controls=(
                SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None)),
                SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None)),
            ),
        )
    )

    for index, label, iteration in ((0, "m1", 1), (1, "m2", 1), (0, "m1", 2)):
        usage = {"input_tokens": 4, "output_tokens": 3, "cache_read_input_tokens": 2}
        event = SubagentProgressEvent(
            run_id="r",
            index=index,
            kind="usage",
            iteration=iteration,
            usage=usage,
            model_label="" if index == 1 else label,
        )
        projection.emit(event)
        projection.emit(event)

    for index, iteration in ((0, 0), (1, 0), (0, 1)):
        projection.emit(event=SubagentProgressEvent(
            run_id="r", index=index, kind="iteration", iteration=iteration,
        ))

    for index in (0, 1):
        projection.emit(event=SubagentProgressEvent(
            run_id="r", index=index, kind="tool_started",
            call=ToolCall(command="read", tool_name="read"),
        ))

    assert projection.working.subagent_ai_requests == 3
    assert projection.working.subagent_calls == 2
    assert projection.working.usages == [{"input_tokens": 4, "output_tokens": 3, "cache_read_tokens": 2}] * 3
    assert [buffer.input_tokens for buffer in projection.subagents["r"][1]] == [8, 4]


def test_durable_compression_releases_replay_and_stream_payloads(tmp_path):
    """Retain replay content on disk while releasing presentation-owned copies"""
    service = create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    session = service.create()
    session.add_user_message(content="question")
    presenter = _presenter()
    projection = presenter.projection
    output = "full output\n" * 20000
    projection.render_store.add_tool(call=ToolCall(id="call", tool_name="read", command="file"), result=ToolResult(name="read", status="ok", output=output))
    original = projection.render_store.to_dict()
    projection.stream.text = output
    projection.stream.reasoning = output
    presenter.emit(event=HistoryArchived(session=session))
    assert isinstance(projection.render_store.items[0].payload, ArchivedMapping)
    assert dict(projection.render_store.items[0].payload) == {}
    assert projection.render_store.to_dict() == original
    assert projection.stream.text == ""
    assert projection.stream.reasoning == ""
    assert projection.stream.block_streamer._source == ""


def test_compressed_replay_preserves_full_and_tail_ranges_without_resident_results(tmp_path):
    """Rebuild archived replay and retain tool data only through immutable references"""
    service = create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    session = service.create()
    session.add_user_message(content="question")
    session.add_tool_call_message(tool_calls=[{"id": "read", "name": "read", "args": {"path": "file"}}])
    session.add_tool_result(content="result", tool_results=[{"name": "read", "status": "ok", "output": "full output", "source_call_id": "read"}])
    original = build_session_render_store(session=session).to_dict()
    CompressionService(session=session).compress_reset(compressed_text="summary")
    service.save(session=session)
    archived = build_session_render_store(session=session)
    assert [(item["kind"], item["payload"]) for item in archived.to_dict()["items"]] == [(item["kind"], item["payload"]) for item in original["items"]]
    assert all(isinstance(item.payload, ArchivedMapping) for item in archived.items)
    assert all(dict(item.payload) == {} for item in archived.items)
    start = session_history_tail_start(session=session, max_chars=1)
    assert start == 1
    tail = build_session_render_store(session=session, start_index=start)
    assert tail.items[0].to_dict()["payload"] == {"count": 1}
    assert tail.items[-1].to_dict()["payload"]["result"]["output"] == "full output"


async def test_finished_subagent_releases_projection_tracker(tmp_path, monkeypatch):
    """Persist archived buffers and remove the completed projection owner"""
    monkeypatch.setattr(target="necli.interfaces.cli.ui.agent.subagent_view.get_shell", name=lambda: None)
    service = create_session_service(root=tmp_path, pricing=ModelPricingCatalog(), token_counter=SimpleNamespace(count=lambda *, text, model="": len(text)))
    session = service.create()
    session.add_user_message(content="question")
    projection = CliAgentProjection()
    projection.session = session
    control = SimpleNamespace(cancel_requested=False, in_tool_thread=False)
    projection.emit(event=SubagentRunStarted(run_id="finished", tasks=(SubagentTask(prompt="work", role="scout"),), model_labels=("model",), controls=(control,)))
    projection.emit(event=SubagentProgressEvent(run_id="finished", index=0, kind="tool_started", call=ToolCall(id="call", tool_name="read", command="file")))
    projection.emit(event=SubagentProgressEvent(run_id="finished", index=0, kind="tool_finished", result=ToolResult(name="read", status="ok", output="complete output")))
    retained_buffer = projection.subagents["finished"][1][0]
    projection.emit(event=SubagentRunFinished(run_id="finished", results=(SubagentResult(task_index=0, response="done"),)))
    assert retained_buffer.tool_events[0].full_output == "complete output"
    assert session.subagent_runs == []
    session.pending_subagent_runs["finished"]["task"] = {"id": "finished", "status": "finished"}
    await service.save_subagent_run(session=session, run_id="finished")
    projection.emit(event=SubagentRunArchiveCompleted(run_id="finished", saved=True))
    assert vars(retained_buffer)["tool_events"] == []
    assert vars(retained_buffer)["streaming_text"] == ""
    assert retained_buffer.tool_events[0].full_output == "complete output"
    assert retained_buffer.control is None
    assert projection.subagents == {}
    assert isinstance(session.subagent_runs[0]["buffers"][0], ArchivedMapping)
    assert session.subagent_runs[0]["buffers"][0].materialize()["tool_events"][0]["full_output"] == "complete output"


def test_scan_groups_require_two_calls_and_flush_at_batch_end(monkeypatch) -> None:
    """Keep a single scan normal and flush queued scan results after intervening output"""
    rendered = []
    groups = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **values: rendered.append(values["call"].tool_name),
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_scan_combined",
        lambda *, pairs: groups.append([call.tool_name for call, _ in pairs]),
    )
    presenter = _presenter()
    one = ToolFinished(
        call=ToolCall(command="", tool_name="read"),
        result=ToolResult(name="read", status="ok", output="x"),
    )
    presenter.emit(ToolBatchStarted(calls=(one.call,)))
    presenter.emit(one)
    presenter.emit(ToolBatchFinished())
    assert rendered == ["read"]

    first = ToolFinished(
        call=ToolCall(command="", tool_name="read"),
        result=ToolResult(name="read", status="ok", output="x"),
    )
    normal = ToolFinished(
        call=ToolCall(command="", tool_name="shell"),
        result=ToolResult(name="shell", status="ok", output="ok"),
    )
    second = ToolFinished(
        call=ToolCall(command="", tool_name="grep"),
        result=ToolResult(name="grep", status="ok", output="y"),
    )
    presenter.emit(ToolBatchStarted(calls=(first.call, normal.call, second.call)))
    presenter.emit(first)
    presenter.emit(normal)
    presenter.emit(second)
    assert groups == []
    presenter.emit(ToolBatchFinished())
    assert groups == [["read", "grep"]]
    assert rendered == ["read", "shell"]


@pytest.mark.parametrize("count", [1, 2])
def test_stream_scans_group_across_batches_and_display_immediately(monkeypatch, count) -> None:
    """Show inline scan results immediately and persist one group on stream completion"""
    dynamic = {}
    rendered = []
    groups = []
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.render_scan_combined",
        lambda *, pairs: [call.tool_name for call, _ in pairs],
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_scan_combined",
        lambda *, pairs: groups.append([call.tool_name for call, _ in pairs]),
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **values: rendered.append(values["call"].tool_name),
    )
    presenter = _presenter(shell=shell)
    presenter.emit(event=StreamLifecycleEvent(kind="started"))

    for name in ["grep", "read"][:count]:
        call = ToolCall(command="", tool_name=name)
        presenter.emit(event=ToolBatchStarted(calls=(call,)))
        presenter.emit(event=ToolFinished(
            call=call, result=ToolResult(name=name, status="ok", output="x"),
        ))
        presenter.emit(event=ToolBatchFinished())
        assert dynamic["scans"][-1] == name
        assert not groups
        assert not rendered

    presenter.emit(event=StreamLifecycleEvent(kind="finished"))
    assert "scans" not in dynamic

    if count == 1:
        assert rendered == ["grep"]
        assert groups == []
    else:
        assert rendered == []
        assert groups == [["grep", "read"]]


def test_inline_scan_group_renders_and_persists_once(monkeypatch) -> None:
    """Exercise the real compact renderer and transcript store across inline batches"""
    dynamic = {}
    output = []
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
    )
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: output.append(renderable))
    presenter = _presenter(shell=shell)

    with use_cli_projection(projection=presenter.projection):
        presenter.emit(event=StreamLifecycleEvent(kind="started"))

        for name in ["grep", "read"]:
            call = ToolCall(command="", tool_name=name, args={"path": "src"})
            presenter.emit(event=ToolBatchStarted(calls=(call,)))
            presenter.emit(event=ToolFinished(
                call=call, result=ToolResult(name=name, status="ok", output="found"),
            ))
            presenter.emit(event=ToolBatchFinished())
            assert "scans" in dynamic
            assert presenter.projection.render_store.items == []

        presenter.emit(event=StreamLifecycleEvent(kind="finished"))

    assert len(output) == 1
    assert [item.kind for item in presenter.projection.render_store.items] == ["scan_group"]
    assert "scans" not in dynamic


def test_poll_answer_renders_once_without_generic_tool_result(monkeypatch) -> None:
    """Render poll answers once without generic tool output"""
    panels = []
    generic = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.print_block",
        lambda *, renderable: panels.append(renderable),
    )
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **values: generic.append(values),
    )
    presenter = _presenter()
    event = ToolFinished(
        call=ToolCall(command="", tool_name="poll"),
        result=ToolResult(name="poll", status="ok", output="Q: question\nA: answer"),
    )
    presenter.emit(event)

    assert len(panels) == 1
    assert "question" in panels[0].renderable.plain
    assert "answer" in panels[0].renderable.plain
    assert generic == []


@pytest.mark.parametrize("tool_name", ["read", "grep", "web_search", "web_fetch", "custom_tool"])
def test_tool_finish_clears_delayed_tool_zone(monkeypatch, tool_name) -> None:
    """Clear the delayed tool display when no stream preview owns the call"""

    class Shell:
        def __init__(self):
            self.set_keys = []
            self.cleared = []

        def set_dynamic(self, *, key, renderable):
            self.set_keys.append(key)

        def clear_dynamic(self, *, key):
            self.cleared.append(key)

    shell = Shell()
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined", lambda **values: None
    )
    presenter = _presenter(shell=shell)
    call = ToolCall(command="", tool_name=tool_name)
    presenter.emit(event=ToolStarted(call=call))
    presenter.emit(event=ToolFinished(call=call, result=ToolResult(name=tool_name, status="ok", output="x")))

    if tool_name in {"read", "grep"}:
        assert shell.set_keys == []
        assert shell.cleared == []
    else:
        assert shell.set_keys == ["tool"]
        assert shell.cleared == ["tool"]


@pytest.mark.parametrize(
    "tool_name",
    [
        "web_search", "web_fetch", "create_file", "patch_file", "skill",
        "docx", "pptx", "plan", "tasks", "poll", "shell", "subagent", "custom_tool",
    ],
)
@pytest.mark.parametrize("status", ["ok", "error"])
def test_running_native_tool_keeps_only_stream_preview(monkeypatch, tool_name, status) -> None:
    """Render one animated native preview and clear it after success or failure"""
    dynamic = {}
    shell = SimpleNamespace(
        set_dynamic=lambda *, key, renderable: dynamic.update({key: renderable}),
        clear_dynamic=lambda *, key: dynamic.pop(key, None),
        invalidate=lambda: None,
        _width=lambda: 160,
    )
    monkeypatch.setattr(
        target=stream_projection,
        name="get_shell",
        value=lambda: shell,
    )
    monkeypatch.setattr(
        target=presenter_module,
        name="show_tool_combined",
        value=lambda **values: None,
    )
    presenter = _presenter(shell=shell)
    argument = tool_view.tool_title_arg(tool_name=tool_name)

    if tool_name == "shell":
        argument = "command"
    elif not argument:
        argument = "path"

    call = ToolCall(command="", tool_name=tool_name, args={argument: "preview-marker"})
    now = 0.0
    monkeypatch.setattr(
        target=stream_projection.time,
        name="monotonic",
        value=lambda: now,
    )

    with use_cli_projection(projection=presenter.projection):
        presenter.emit(event=StreamLifecycleEvent(kind="started"))
        presenter.emit(event=NativeToolProgress(
            index=0, name=tool_name, arguments=json.dumps(obj=call.args),
        ))
        presenter.emit(event=ToolStarted(call=call))
        now = 3.0
        assert set(dynamic) == {"stream"}
        output = StringIO()
        Console(file=output, width=160).print(dynamic["stream"]())
        text = output.getvalue()
        assert text.count("(preview-marker)") == 1
        presenter.emit(event=ToolFinished(
            call=call, result=ToolResult(name=tool_name, status=status, output=""),
        ))
        presenter.emit(event=NativeToolProgress(index=0, name="", arguments="", finished=True))

    assert dynamic == {}


def test_background_snapshot_updates_live_row_and_final_output(monkeypatch) -> None:
    """Replace immutable job snapshots before updating or finalizing the UI row"""
    rendered = []

    class Shell:
        """Capture background row lifecycle without a terminal"""

        def __init__(self):
            """Initialize captured row state"""
            self.rows = {}

        def attach_rows(self, *, key, group):
            """Capture the attached row group"""
            self.rows[key] = group

        def detach_rows(self, *, key):
            """Remove the finished row group"""
            self.rows.pop(key, None)

        def invalidate(self):
            """Accept immediate view refreshes"""
            pass

    shell = Shell()
    monkeypatch.setattr(background_view, "get_shell", lambda: shell)
    monkeypatch.setattr(background_view, "show_tool_combined", lambda **values: rendered.append(values))
    job = BackgroundJobSnapshot(
        id="ui-background", command="command", cwd="/tmp", source_tool_call_id="call",
        status="running", output="", exit_code=0, started_at=1, finished_at=0,
        delivered=False, revision=0, cancel_requested=False, deliver_result=True, visible=True, timeout=10,
    )
    background_view.attach_background_job(job=job)

    try:
        updated = replace(job, output="live output", revision=1)
        background_view.update_background_job(job=updated)
        assert background_view._VIEWS[job.id].job is updated
        finished = replace(updated, status="done", output="final output", finished_at=2, revision=2)
        background_view.update_background_job(job=finished)
        assert shell.rows == {}
        assert len(rendered) == 1
        assert rendered[0]["result"].output == "final output"
        assert rendered[0]["result"].elapsed == 1
        assert job.id not in background_view._VIEWS
    finally:
        background_view.detach_background_job(job_id=job.id)


@pytest.mark.parametrize("scheduled", [True, False])
def test_background_completion_renders_from_empty_thread_context(monkeypatch, scheduled) -> None:
    """Render final output with the owning UI context from an unbound worker thread"""
    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))
    projection = CliAgentProjection()

    async def scenario():
        """Exercise thread-to-loop completion and synchronous fallback rendering"""
        shell = SimpleNamespace(
            attach_rows=lambda **values: None,
            detach_rows=lambda **values: None,
        )

        if scheduled:
            shell._loop = asyncio.get_running_loop()

        monkeypatch.setattr(target=background_view, name="get_shell", value=lambda: shell)
        job = BackgroundJobSnapshot(
            id="thread-context", command="sleep 1", cwd="/tmp", source_tool_call_id="call",
            status="running", output="", exit_code=0, started_at=1, finished_at=0,
            delivered=False, revision=0, cancel_requested=False, deliver_result=True, visible=True, timeout=10,
        )

        with use_working_dir(path="/tmp"), use_cli_projection(projection=projection):
            background_view.attach_background_job(job=job)
            await asyncio.sleep(delay=0)

        finished = replace(job, status="done", output="(no output)", finished_at=2)
        worker = threading.Thread(
            target=Context().run,
            args=(background_view.update_background_job,),
            kwargs={"job": finished},
        )
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()
        await asyncio.sleep(delay=0)
        assert len(rendered) == 1
        assert len(projection.render_store.items) == 1
        assert projection.render_store.items[0].payload["result"]["output"] == "(no output)"

    asyncio.run(main=scenario())


def test_background_shell_error_is_rendered(monkeypatch) -> None:
    """Render errors from background-requested shell calls"""
    rendered = []
    monkeypatch.setattr(
        "necli.interfaces.cli.ui.agent.presenter.show_tool_combined",
        lambda **values: rendered.append(values),
    )
    presenter = _presenter()
    call = ToolCall(command="false", tool_name="shell", args={"background": True})
    result = ToolResult(name="shell", status="error", output="failed")

    presenter.emit(ToolFinished(call=call, result=result))

    assert rendered == [{"call": call, "result": result, "subtitle": ""}]
