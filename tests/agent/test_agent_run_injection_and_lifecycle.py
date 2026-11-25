import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.executor import execute_and_show_async
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.messages import _build_result_extras, _truncate, build_first_message
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.runner import AgentRun
from necli.application.agent.runtime import AgentRuntime
from necli.application.agent.telemetry import RunTelemetry
from necli.application.prompts.builder import PromptBuilder
from necli.application.prompts.context import format_conversation_context
from necli.core.models.agent import AgentMode, ModelSelection, UserRequest
from necli.core.models.agent_events import ToolBatchFinished, ToolBatchStarted
from necli.core.models.effects import ContextRetention, ResourceEffect
from necli.core.models.messages import ModelMessage
from necli.core.models.prompts import PromptContext, PromptTemplates
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.filesystem.watcher import WorkspaceFileStateReader


class RecordingServices:
    """Record every explicitly injected service boundary without concrete backends"""

    def __init__(self) -> None:
        """Initialize independent service records"""
        self.events = []
        self.calls = []
        self.cached = []
        self.notes = []
        self.closed = 0
        self.sinks = []
        self.descriptor = ToolDescriptor(
            name="read",
            description="Read",
            input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
            category="filesystem",
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.AGENT}),
                scheduling="parallel_safe",
                stream_phase="inline",
                context_retention=ContextRetention.NORMAL,
            ),
        )

    def emit(self, *, event) -> None:
        """Retain canonical events"""
        self.events.append(event)

    def record(self, *, event=None, **values) -> None:
        """Accept telemetry and diagnostic events"""
        return None

    def scope(self):
        """Supply an explicitly owned diagnostics scope"""
        return nullcontext()

    def span(self, *, event_name, values):
        """Supply an explicitly owned diagnostic span"""
        return nullcontext()

    def descriptors(self, *, mode):
        """Expose effective descriptor schemas for the requested mode"""
        assert mode is AgentMode.AGENT
        return (self.descriptor,)

    def get(self, *, name):
        """Look up a descriptor without exposing a registration"""
        if name == self.descriptor.name:
            return self.descriptor

        return None

    async def execute(self, *, call, working_directory):
        """Return a typed result while recording the explicit working directory"""
        self.calls.append((call, working_directory))
        return ToolResult(
            name=call.tool_name,
            status="ok",
            output="contents",
            command=call.command,
            elapsed=3.5,
            effects=(
                ResourceEffect(
                    kind="read", resource="a.txt", metadata={"resource_type": "filesystem"}
                ),
            ),
        )

    def capture(self, *, working_dir, paths):
        """Return workspace metadata for the requested paths"""
        return {path: (1.0, 8) for path in paths}

    def store(self, *, text):
        """Store complete output through the injected cache"""
        self.cached.append(text)
        return "result-id"

    def read(self, *, session_dir):
        """Return externally supplied formatted session notes"""
        self.notes.append(session_dir)
        return "[Session notes]\nremember"

    def run(self, *, event, payload, working_directory):
        """Provide neutral hook outcomes"""
        return {}

    def assemble(self, **values):
        """Return a neutral prompt context from explicit inputs"""
        return PromptContext(working_directory=values["working_dir"])

    def bind_event_sink(self, *, event_sink):
        """Record background sink ownership updates"""
        self.sinks.append(event_sink)

    def drain(self):
        """Return no undelivered background output"""
        return ()

    def close(self):
        """Record shared background closure"""
        self.closed += 1


class Conversation:
    """Stream canonical scripted responses for real main-run processing"""

    def __init__(self, *, scripts, selection=None):
        """Store responses and independently owned conversation state"""
        self.scripts = scripts
        self.requests = []
        self.closed = 0
        self.selection = selection

        if self.selection is None:
            self.selection = ModelSelection(provider_id="test", model_id="model")

        self.session = None

    def activate(self):
        """Supply a transitional explicit conversation scope"""
        return nullcontext()

    async def events(self, *, request):
        """Yield the next canonical completed response"""
        self.requests.append(request)
        yield self.scripts.pop(0)

    def record_tool_results(self, *, results):
        """Accept tool-result persistence through the conversation contract"""
        return None

    async def close(self):
        """Close run-owned conversation state"""
        self.closed += 1


def build_run(*, tmp_path, services, conversation, factory=None):
    """Construct a main run with mandatory collaborators explicitly injected"""
    if factory is None:

        def factory(**values):
            """Build run-owned fixture services"""
            return RunToolServices(catalog=services, executor=services)

    runtime = AgentRuntime(
        model_gateway=None,
        background=services,
        event_sink=services,
        tool_catalog=services,
        tool_executor=services,
        diagnostics=services,
        telemetry=RunTelemetry(sink=services),
    )
    return AgentRun(
        runtime=runtime,
        model=ModelSelection(provider_id="test", model_id="model"),
        working_directory=tmp_path,
        conversation=conversation,
        delivery=CallbackDelivery(),
        continuation=unrecorded_continuation,
        hooks=services,
        result_cache=services,
        token_counter=services,
        session_notes=services,
        file_state=services,
        prompt_assembler=services,
        prompt_builder=PromptBuilder(
            templates=PromptTemplates(
                role="Test role",
                role_enforcement="Test enforcement",
                base="{externals}",
                mode_planning="Planning",
                subagents_swarm="Swarm",
                subagents_agent="Test guide",
            )
        ),
        run_tools=factory,
    )


def test_real_loop_uses_turn_factory_executor_and_owned_metadata(tmp_path):
    """Exercise the real main loop with explicit schemas, effects and result metadata"""
    services = RecordingServices()
    call = ToolCall(command="read", tool_name="read", args={"path": "a.txt"}, id="call-id")
    conversation = Conversation(
        scripts=[
            Completed(
                message=ModelMessage(role="assistant", content="reading", tool_calls=(call,))
            ),
            Completed(
                message=ModelMessage(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(command="finish", tool_name="finish", args={"text": "done"}),),
                )
            ),
        ]
    )
    bound = []

    def factory(**values):
        """Observe factory arguments at the per-turn composition boundary"""
        bound.append(values)
        return RunToolServices(catalog=services, executor=services)

    run = build_run(
        tmp_path=tmp_path, services=services, conversation=conversation, factory=factory
    )
    result = asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="hello"))))
    assert result.text == "contents"
    assert len(bound) == 1
    assert bound[0]["context"] is run.context
    assert services.calls == [
        (call, tmp_path),
        (ToolCall(command="finish", tool_name="finish", args={"text": "done"}), tmp_path),
    ]
    assert len(result.tool_results) == 1
    assert result.tool_results[0].elapsed == 3.5
    assert conversation.requests[0].tools == (services.descriptor,)
    assert conversation.requests[1].tools == (services.descriptor,)
    record = conversation.requests[1].tool_results[0]["execution_record"]
    assert record["call"]["id"] == "call-id"
    assert record["result"]["elapsed"] == 3.5
    assert run.context.step_tracker.files_used == {"a.txt"}
    assert [
        type(event)
        for event in services.events
        if isinstance(event, (ToolBatchStarted, ToolBatchFinished))
    ] == [ToolBatchStarted, ToolBatchFinished, ToolBatchStarted, ToolBatchFinished]
    assert run.context._turn_stats is None


def test_replace_session_forgets_external_change_baselines(tmp_path):
    """Verify a replaced session drops tracked baselines so prior external edits stay unreported"""
    services = RecordingServices()
    conversation = Conversation(
        scripts=[Completed(message=ModelMessage(role="assistant", content="first"))]
    )
    run = build_run(tmp_path=tmp_path, services=services, conversation=conversation)
    run.session_service = SimpleNamespace(location=lambda *, session, create=False: tmp_path)
    tracked = tmp_path / "tracked.txt"
    tracked.write_text(data="before", encoding="utf-8")
    run.context.file_state = WorkspaceFileStateReader()
    run.context.step_tracker.files_used.add("tracked.txt")
    run.context.step_tracker.file_states.update(
        run.context.file_state.capture(working_dir=str(tmp_path), paths={"tracked.txt"})
    )

    tracked.write_text(data="edited outside", encoding="utf-8")
    run.replace_session(session=SimpleNamespace(id="replacement"))

    assert run.context.step_tracker.files_used == set()
    assert run.context.step_tracker.file_states == {}
    assert (
        _build_result_extras(
            working_dir=str(tmp_path), step_tracker=run.context.step_tracker, ctx=run.context
        )
        == ""
    )


def test_turn_factory_observes_replaced_state_and_sink(tmp_path):
    """Bind current model, context, interaction and sink on every turn"""
    services = RecordingServices()
    conversation = Conversation(
        scripts=[Completed(message=ModelMessage(role="assistant", content="first"))]
    )
    observed = []

    def factory(**values):
        """Retain exact per-turn factory arguments"""
        observed.append(values)
        return RunToolServices(catalog=services, executor=services)

    run = build_run(
        tmp_path=tmp_path, services=services, conversation=conversation, factory=factory
    )
    asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="one"))))
    selection = ModelSelection(provider_id="other", model_id="new")
    replacement = Conversation(
        scripts=[Completed(message=ModelMessage(role="assistant", content="second"))],
        selection=selection,
    )
    run.replace_conversation(conversation=replacement)
    sink = RecordingServices()
    run.interaction_port = object()
    run.background = True
    asyncio.run(
        run.execute(request=AgentRunRequest(request=UserRequest(text="two"), event_sink=sink))
    )
    assert len(observed) == 2
    assert observed[1]["model"] is selection
    assert observed[1]["context"] is run.context
    assert observed[1]["interaction"] is run.interaction_port
    assert observed[1]["background"] is True
    assert conversation.requests[0].result_cache is run.context.result_cache
    assert replacement.requests[0].result_cache is run.context.result_cache
    assert services.sinks == [services, sink]
    assert run.context.event_handler is sink


def test_run_and_runtime_close_have_distinct_idempotent_ownership(tmp_path):
    """Close only run resources until the shared runtime is explicitly closed"""
    services = RecordingServices()
    conversation = Conversation(scripts=[])
    run = build_run(tmp_path=tmp_path, services=services, conversation=conversation)
    gateway = Conversation(scripts=[])
    run.runtime.model_gateway = gateway

    async def scenario():
        """Apply each idempotent lifecycle independently"""
        await run.close()
        await run.close()
        assert services.closed == 0
        assert gateway.closed == 0
        await run.runtime.close()
        await run.runtime.close()

    asyncio.run(scenario())
    assert conversation.closed == 1
    assert services.closed == 1
    assert gateway.closed == 1


def test_cache_and_notes_are_explicit(tmp_path):
    """Use supplied cache and formatted notes without ambient service access"""
    services = RecordingServices()
    run = build_run(tmp_path=tmp_path, services=services, conversation=Conversation(scripts=[]))
    text = "a" * 1000
    truncated = _truncate(text=text, max_len=200, result_cache=services)
    assert services.cached == [text]
    assert '"id": "result-id"' in truncated
    message = asyncio.run(
        build_first_message(
            user_text="hello",
            session_dir=str(tmp_path),
            context=run.context,
            format_context=format_conversation_context,
        )
    )
    assert message == "[Session notes]\nremember\n\nhello"
    assert services.notes == [tmp_path]


def test_fatal_tool_result_stops_real_headless_loop(tmp_path):
    """Preserve fatal result timing and output through real main execution"""
    services = RecordingServices()
    call = ToolCall(command="read", tool_name="read", id="fatal")
    conversation = Conversation(
        scripts=[
            Completed(message=ModelMessage(role="assistant", content="call", tool_calls=(call,)))
        ]
    )
    run = build_run(tmp_path=tmp_path, services=services, conversation=conversation)

    async def execute(*, call, working_directory):
        """Return one canonical fatal result without requesting another round"""
        return ToolResult(
            name=call.tool_name,
            status="error",
            output="fatal output",
            command=call.command,
            fatal=True,
            elapsed=2.0,
        )

    run.run_tools = lambda **values: RunToolServices(
        catalog=services, executor=SimpleNamespace(execute=execute)
    )
    result = asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="run"))))
    assert result.text == "fatal output"
    assert len(conversation.requests) == 1
    assert result.tool_results[0].fatal is True
    assert result.tool_results[0].elapsed == 2.0


@pytest.mark.parametrize("failure", [RuntimeError("failure"), asyncio.CancelledError()])
def test_failure_and_cancellation_finish_batch(tmp_path, failure):
    """Close batch boundaries while preserving executor exceptions and cancellation"""
    services = RecordingServices()
    run = build_run(tmp_path=tmp_path, services=services, conversation=Conversation(scripts=[]))

    async def fail(*, call, working_directory):
        """Raise the original executor failure"""
        raise failure

    run.context.tool_executor = SimpleNamespace(execute=fail)
    call = ToolCall(command="read", tool_name="read")

    async def scenario():
        """Check exception identity before asyncio's task cancellation normalization"""
        with pytest.raises(type(failure)) as caught:
            await execute_and_show_async(calls=[call], event_handler=services, context=run.context)

        assert caught.value is failure

    asyncio.run(scenario())
    assert [type(event) for event in services.events] == [ToolBatchStarted, ToolBatchFinished]
