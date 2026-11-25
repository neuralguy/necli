import asyncio
from types import SimpleNamespace

from necli.application.agent.context import AgentContext
from necli.application.agent.headless_services import HeadlessTurnState
from necli.application.agent.loop_kernel import ModelToolLoop, RunBudget, ToolCatalogView
from necli.application.agent.model_request import CanonicalModelRequestAdapter
from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.messages import ModelMessage
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.result_cache import ResultCache


class ScriptedProvider:
    def __init__(self, scripts):
        self.scripts = scripts
        self.requests = []
        self.closed = []
        self.recorded_results = []

    def record_tool_results(self, *, results):
        self.recorded_results.extend(results)

    async def events(self, *, request):
        index = len(self.requests)
        self.requests.append(request)
        try:
            for event in self.scripts[index]:
                yield event
        finally:
            self.closed.append(index)


def test_main_headless_model_tool_model_continuation_propagates_result(tmp_path):
    invoked = ToolCall(command="", tool_name="read", args={"path": "notes.txt"}, id="read-42")
    source = ScriptedProvider(
        [
            [
                Completed(
                    message=ModelMessage(
                        role="assistant", content="I will read", tool_calls=(invoked,)
                    )
                )
            ],
            [Completed(message=ModelMessage(role="assistant", content="The note says hello", tool_calls=(ToolCall(command="", tool_name="finish", args={"text": "The note says hello"}, id="finish-42"),)))],
            [Completed(message=ModelMessage(role="assistant", content="The note says hello"))],
        ]
    )
    context = AgentContext(working_dir=str(tmp_path), mode="agent", event_handler=NullEventSink())
    context.diagnostics = NullDiagnosticSink()
    context.tool_catalog = SimpleNamespace(descriptors=lambda *, mode: (), get=lambda *, name: None)
    context.result_cache = ResultCache()
    adapter = CanonicalModelRequestAdapter(
        conversation=source,
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="Read notes.txt"),),
            system_prompt="test system",
        ),
    )
    executed = []

    async def execute(*, calls, event_handler, context):
        executed.extend(calls)
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output="hello" if call.tool_name == "read" else call.args["text"],
                source_call_id=call.id,
            )
            for call in calls
        ]

    state = HeadlessTurnState(
        context=context,
        model=adapter,
        conversation=source,
        execute_batch=execute,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        background=SimpleNamespace(drain=lambda: []),
    )
    result = asyncio.run(
        ModelToolLoop().run(
            profile=state.profile(),
            catalog=ToolCatalogView(get_schemas=state.get_schemas),
            budget=RunBudget(max_iterations=3),
        )
    )
    assert result.stop_reason == "complete"
    assert result.iterations == 2
    assert result.response.content == "The note says hello"
    assert [call.id for call in executed] == ["read-42", "finish-42"]
    assert source.closed == [0, 1]
    assert source.requests[1].tool_results[0]["output"] == "hello"
    assert source.requests[1].tool_results[0]["execution_record"]["call"]["id"] == "read-42"
    assert source.recorded_results[0]["execution_record"]["call"]["id"] == "finish-42"


def test_main_loop_executes_registered_file_tool_in_isolated_workspace(tmp_path):
    """Real registry, permission gate, file reader and model follow-up, no network."""
    from necli.application.agent.executor import execute_and_show_async
    from necli.bootstrap.run_tools import _handler_directory
    from necli.core.models.mode import AgentMode
    from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader
    from necli.infrastructure.tools.catalog import RegistryToolCatalog
    from necli.infrastructure.tools.executor import RegistryToolExecutor
    from necli.infrastructure.tools.files.read import TOOL as READ
    from necli.infrastructure.tools.finish import TOOL as FINISH
    from necli.infrastructure.tools.runtime.catalog import ToolRegistry

    (tmp_path / "notes.txt").write_text("offline proof: hello from disk", encoding="utf-8")
    call = ToolCall(command="", tool_name="read", args={"path": "notes.txt"}, id="read-disk")
    source = ScriptedProvider(
        [
            [
                Completed(
                    message=ModelMessage(role="assistant", content="reading", tool_calls=(call,))
                )
            ],
            [Completed(message=ModelMessage(role="assistant", content="read complete", tool_calls=(ToolCall(command="", tool_name="finish", args={"text": "offline proof: hello from disk"}, id="finish-disk"),)))],
            [Completed(message=ModelMessage(role="assistant", content="read complete"))],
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

    executor = RegistryToolExecutor(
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
    context.tool_executor = executor
    adapter = CanonicalModelRequestAdapter(
        conversation=source,
        canonical_request=ModelRequest(
            messages=(ModelMessage(role="user", content="Read notes"),),
            system_prompt="offline test",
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
    outcome = asyncio.run(
        ModelToolLoop().run(
            profile=state.profile(),
            catalog=ToolCatalogView(get_schemas=state.get_schemas),
            budget=RunBudget(max_iterations=3),
        )
    )
    assert outcome.stop_reason == "complete"
    assert outcome.iterations == 2
    assert outcome.response.content == "offline proof: hello from disk"
    assert source.closed == [0, 1]
    assert source.requests[0].tools[0].name == "read"
    read_result = source.requests[1].tool_results[0]
    assert read_result["status"] == "ok"
    assert read_result["execution_record"]["call"]["id"] == "read-disk"
    assert "offline proof: hello from disk" in read_result["output"]
