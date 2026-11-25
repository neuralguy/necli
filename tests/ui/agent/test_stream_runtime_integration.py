import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.context import AgentContext
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.loop_kernel import ModelToolLoop, RunBudget, ToolCatalogView
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.application.agent.native_tool_stream import NativeCall
from necli.application.agent.stream import LiveStream
from necli.application.agent.stream_execution import StreamAwareExecutor, StreamExecutionState
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.sessions.transcript import serialize_tool_result
from necli.bootstrap.run_tools import _handler_directory
from necli.bootstrap.session import create_session_service
from necli.core.models.agent_events import ToolFinished
from necli.core.models.messages import ModelMessage
from necli.core.models.mode import AgentMode
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall
from necli.core.ports.events import NullEventSink
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.files.read import TOOL as READ
from necli.infrastructure.tools.finish import TOOL as FINISH
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.result_cache import ResultCache
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.replay import build_session_render_store
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class ScriptedProvider:
    """Script only network transport while retaining the real model loop."""

    def __init__(self, scripts):
        self.scripts = scripts
        self.requests = []
        self.closed = []
        self.recorded_results = []

    def record_tool_results(self, *, results):
        """Record the actual finish batch through the conversation contract"""
        self.recorded_results.extend(results)

    async def events(self, *, request):
        index = len(self.requests)
        self.requests.append(request)
        try:
            for event in self.scripts[index]:
                if isinstance(event, BaseException):
                    raise event
                yield event
        finally:
            self.closed.append(index)


def _model_round(tmp_path, *, missing=False, interrupted=False):
    """Execute the registered read tool and a second scripted provider response."""
    (tmp_path / "notes.txt").write_text("live-replay runtime-marker", encoding="utf-8")
    target = "missing.txt" if missing else "notes.txt"
    call = ToolCall(command="", tool_name="read", args={"path": target}, id="read-42")
    source = ScriptedProvider(
        [
            [
                Completed(
                    message=ModelMessage(role="assistant", content="reading", tool_calls=(call,))
                )
            ],
            [
                asyncio.CancelledError()
                if interrupted
                else Completed(
                    message=ModelMessage(role="assistant", content="", tool_calls=(ToolCall(command="", tool_name="finish", args={"text": "integration final answer"}, id="finish-43"),))
                )
            ],
        ]
    )
    context = AgentContext(working_dir=str(tmp_path), mode="agent", event_handler=NullEventSink())
    context.diagnostics = NullDiagnosticSink()
    context.result_cache = ResultCache()
    context.file_state = WorkspaceFileStateReader()
    registry = ToolRegistry()
    registry.register(tool=READ)
    registry.register(tool=FINISH)
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    context.tool_catalog = catalog

    class Permission:
        async def decide(self, *, request):
            return SimpleNamespace(allowed=True)

    class Cancellation:
        def cancel(self):
            return None

    context.tool_executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=Permission(),
        event_sink=context.event_handler,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        diagnostics=context.diagnostics,
        cancellation_factory=Cancellation,
        mode=AgentMode.AGENT,
        handler_context=_handler_directory,
        bind_cancellation=lambda *, cancellation: setattr(
            context, "tool_cancel_scope", cancellation
        ),
    )
    adapter = CanonicalModelRequestAdapter(
        conversation=source,
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="read the note"),),
            system_prompt="integration system",
        ),
    )
    state = HeadlessTurnState(
        context=context,
        model=adapter,
        conversation=source,
        execute_batch=execute_and_show_async,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        background=SimpleNamespace(drain=lambda: []),
    )

    state.captured_results = []

    async def capture(*, calls, event_handler, context):
        """Retain actual read outcomes across the subsequent finish batch"""
        results = await execute_and_show_async(calls=calls, event_handler=event_handler, context=context)
        state.captured_results.extend(results)
        return results

    state.execute_batch = capture

    async def execute():
        return await ModelToolLoop().run(
            profile=state.profile(),
            catalog=ToolCatalogView(get_schemas=state.get_schemas),
            budget=RunBudget(max_iterations=3),
        )

    return call, source, state, execute


@pytest.mark.parametrize("missing", [False, True])
def test_live_tool_render_matches_persisted_replay(tmp_path, monkeypatch, missing, bound_ui_settings):
    call, source, state, execute = _model_round(tmp_path, missing=missing)
    outcome = asyncio.run(execute())
    assert outcome.stop_reason == "complete"
    assert outcome.iterations == 2
    result = state.captured_results[0]
    assert len(state.captured_results) == 2
    assert result.source_call_id == call.id
    assert (result.status == "error") is missing
    if not missing:
        assert "live-replay runtime-marker" in result.output
    assert len(source.requests) == 2
    assert source.requests[1].tool_results[0]["execution_record"]["call"]["id"] == call.id
    assert source.closed == [0, 1]

    projection = CliAgentProjection()
    projection.context = state.context
    settings = bound_ui_settings
    ui = UiDependencies(
        settings=settings, localization=Localization(settings=settings), display=None
    )
    shell = SimpleNamespace(ui=ui)
    rendered = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))
    token = bind_shell(shell=shell)
    try:
        with use_cli_projection(projection=projection):
            RichAgentPresenter(projection=projection, shell=shell, ui=ui, processes=object()).emit(
                event=ToolFinished(call=call, result=result)
            )
    finally:
        reset_shell(token=token)
    assert rendered
    assert len(projection.render_store.items) == 1
    live = projection.render_store.items[0].payload
    assert live["call"]["id"] == call.id
    assert live["result"]["source_call_id"] == call.id

    class DeterministicTokenCounter:
        def count(self, *, text, model=""):
            return max(1, len(text) // 4)

    sessions = create_session_service(
        root=tmp_path / "sessions",
        pricing=ModelPricingCatalog(),
        token_counter=DeterministicTokenCounter(),
    )
    session = sessions.create(working_dir=str(tmp_path))
    session.add_user_message(content="read the note", model="integration-model")
    session.add_tool_call_message(
        tool_calls=[{"id": call.id, "name": call.tool_name, "args": call.args}]
    )
    session.add_tool_result(
        content=result.output, tool_results=[serialize_tool_result(result=result)]
    )
    session.add_assistant_message(content=outcome.response.content, model="integration-model")
    sessions.save(session=session)
    restored = sessions.load(session_id=session.id)
    assert restored is not None
    store = build_session_render_store(session=restored)
    tools = [item.payload for item in store.items if item.kind == "tool"]
    assert len(tools) == 1
    assert tools[0]["call"]["id"] == live["call"]["id"]
    assert tools[0]["result"]["source_call_id"] == live["result"]["source_call_id"]
    assert tools[0]["result"]["status"] == result.status
    if missing:
        assert tools[0]["result"]["status"] == "error"


@pytest.mark.parametrize("args", [
    {"path": "notes.txt", "limit": None, "offset": None},
    {"path": "notes.txt"},
    {"path": "notes.txt", "limit": "10", "offset": "1"},
])
@pytest.mark.parametrize("missing", [False, True])
def test_normalized_inline_read_executes_and_renders_once(tmp_path, monkeypatch, args, missing, bound_ui_settings):
    """Reuse inline results after real argument normalization without duplicate rendering"""
    call, _source, state, _execute = _model_round(tmp_path, missing=missing)
    call.args = dict(args)

    if missing:
        call.args["path"] = "missing.txt"

    original_args = dict(call.args)
    projection = CliAgentProjection()
    projection.context = state.context
    settings = bound_ui_settings
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    shell = SimpleNamespace(ui=ui)
    presenter = RichAgentPresenter(projection=projection, shell=shell, ui=ui, processes=object())
    rendered = []
    finished = []
    monkeypatch.setattr(tool_view, "print_block", lambda *, renderable: rendered.append(renderable))

    class Sink:
        """Forward completed runtime tools to the actual CLI presenter"""

        def emit(self, *, event):
            """Record and render each completed execution"""
            if isinstance(event, ToolFinished):
                finished.append(event)
                presenter.emit(event=event)

    state.context.event_handler = Sink()
    state.context.tool_executor.event_sink = state.context.event_handler
    stream = LiveStream(model="integration-model", ctx=state.context)
    deferred = []

    async def dispatch(*, calls):
        """Record any incorrectly repeated execution through the real runtime"""
        deferred.extend(calls)
        return await execute_and_show_async(calls=calls, event_handler=state.context.event_handler, context=state.context)

    async def run():
        """Execute the inline call and reconcile the provider's original arguments"""
        await stream._execute_native_calls(pending=[(NativeCall(index=0, id=call.id, name="read"), call)])
        execution_state = StreamExecutionState(
            inline_results=stream.inline_results,
            inline_call_keys=stream.inline_call_keys,
            inline_calls=stream.inline_calls,
        )
        return await StreamAwareExecutor(current_state=lambda: execution_state, execute_batch=dispatch).execute(calls=[call])

    token = bind_shell(shell=shell)

    try:
        with use_cli_projection(projection=projection):
            results = asyncio.run(main=run())
    finally:
        reset_shell(token=token)

    assert call.args == original_args
    assert deferred == []
    assert len(finished) == 1
    assert len(rendered) == 1
    assert len(projection.render_store.items) == 1
    assert results == stream.inline_results
    assert results[0].source_call_id == call.id
    assert (results[0].status == "error") is missing


def test_stream_cancel_releases_transport_without_losing_first_tool_result(tmp_path):
    call, source, state, execute = _model_round(tmp_path, interrupted=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute())
    assert len(state.results) == 1
    assert state.results[0].source_call_id == call.id
    assert source.closed == [0, 1]
