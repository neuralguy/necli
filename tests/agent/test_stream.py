from __future__ import annotations

import asyncio
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import necli.application.agent.runner as runner
import necli.infrastructure.hooks.config as config_hooks
import necli.infrastructure.tools.subagent as subagent_tool
from necli.application.agent.context import AgentContext
from necli.application.agent.interactive_lifecycle import LiveDelivery
from necli.application.agent.interactive_services import recorded_continuation
from necli.application.agent.main_lifecycle import start_working_round
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.stream_request import StreamRequestAdapter
from necli.application.agent.telemetry import NullTelemetrySink, RunTelemetry
from necli.application.agent.turn import AgentTurn, use_agent_turn
from necli.application.model_invocation import ModelInvocationService
from necli.application.prompts.context import INCOMPLETE_RESPONSE_CONTINUATION
from necli.application.tools import model_schemas as tool_schemas
from necli.core.models.agent import TurnState, UserRequest
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.configuration import paths as config_paths
from necli.infrastructure.persistence import settings_store as config_settings
from tests.agent.explicit_services import TestCatalog, make_conversation, make_run
from tests.agent.main_execution import execute_context
from tests.agent.subagent_execution import execute_subagent

FAKE_SCHEMA = [{"type": "function", "function": {"name": "shell", "parameters": {}}}]


class RecordingSink:
    """Collect agent events published during one run"""

    def __init__(self) -> None:
        """Start with an empty event list"""
        self.events = []
        self.single_line_tools = False
        self.is_terminal_presenter = False

    def emit(self, event) -> None:
        """Append one published event"""
        self.events.append(event)

    def emit_stream_chunk(self, text: str, kind: str, message_id=None) -> None:
        """Accept one stream chunk event required by the dispatcher contract"""
        return None


class FakeApi:
    """Record application invocation calls and replay scripted responses"""

    def __init__(self, responses: list[dict]) -> None:
        """Store the scripted response sequence"""
        self.responses = responses
        self.calls: list[dict] = []

    async def __call__(self, text, **kwargs) -> dict:
        """Replay one scripted response and record the invocation"""
        self.calls.append({"text": text, **kwargs})
        response = self.responses[len(self.calls) - 1]
        return {
            "text": response.get("text", ""),
            "tool_calls": response.get("tool_calls", []),
            "reasoning_content": response.get("reasoning_content", ""),
            "usage": response.get("usage", {}),
            "finish_reason": response.get("finish_reason"),
            "stream_incomplete": response.get("stream_incomplete", False),
            "autoprune": {},
        }


@pytest.fixture
def isolated_config(isolated_necli_home, isolated_log_dir, monkeypatch):
    """Bind hook and config files into one isolated NECLI_HOME"""
    monkeypatch.setenv("NECLI_HOME", str(isolated_necli_home))
    monkeypatch.setenv("NECLI_LOG_DIR", str(isolated_log_dir))
    monkeypatch.setattr(config_paths, "HOOKS_FILE", isolated_necli_home / "hooks.json")
    monkeypatch.setattr(config_hooks, "HOOKS_FILE", isolated_necli_home / "hooks.json")
    monkeypatch.setattr(config_hooks, "_cache", None)
    monkeypatch.setattr(config_hooks, "_cache_mtime", -1.0)
    monkeypatch.setattr(config_paths, "CONFIG_FILE", isolated_necli_home / "config.json")
    monkeypatch.setattr(config_settings, "CONFIG_FILE", isolated_necli_home / "config.json")
    monkeypatch.setattr(config_settings, "_config_cache", None)
    yield isolated_necli_home
    monkeypatch.setattr(config_hooks, "_cache", None)
    monkeypatch.setattr(config_settings, "_config_cache", None)


@pytest.fixture
def interactive_engine(tmp_path: Path, isolated_config):
    """Yield a pre-bound isolated AgentContext under stacked run context managers"""
    workdir = tmp_path / "work"
    workdir.mkdir()
    context = AgentContext(working_dir=str(workdir), mode="agent", silent_console=True)
    context.event_handler = RecordingSink()
    context.conversation = make_conversation(model_id="stub-model")

    def model_tools(*, mode):
        """Project the mocked transport schemas into canonical tool descriptors"""
        return tuple(
            replace(
                TestCatalog().get(name=schema["function"]["name"]),
                description=schema["function"].get("description", ""),
                input_schema=schema["function"]["parameters"],
            )
            for schema in tool_schemas.get_tool_schemas(mode=mode)
        )

    context.tool_catalog = SimpleNamespace(descriptors=model_tools, get=TestCatalog().get)
    make_run(context=context, conversation=context.conversation)
    context._turn_stats = RunTelemetry(sink=NullTelemetrySink()).start_turn(
        session_id=context.session_id
    )
    turn = _started_turn()

    with ExitStack() as stack:
        stack.enter_context(use_agent_turn(turn=turn))
        yield context


def _started_turn() -> AgentTurn:
    """Build one turn already advanced into the requesting-model state"""

    async def operation() -> str:
        """Return one trivial operation result"""
        return ""

    turn = AgentTurn(operation=operation, is_interrupted=lambda: False)

    async def advance() -> None:
        """Move the turn into the requesting-model state"""
        turn.transition_to(next_state=TurnState.PREPARING)
        turn.transition_to(next_state=TurnState.REQUESTING_MODEL)

    asyncio.run(advance())
    return turn


def _structured(name: str, output: str) -> dict:
    """Build one structured tool result for scripted responses"""
    return {"name": name, "status": "ok", "output": output, "exit_code": 0, "command": name}


def test_simple_answer_returns_final_text(interactive_engine, monkeypatch):
    """Assert a plain interactive response returns the final text"""
    fake = FakeApi(responses=[{"text": "interactive answer"}])
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="hello")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert final == "interactive answer"
    assert len(fake.calls) == 1
    assert fake.calls[0]["tools"] == [
        {"type": "function", "function": {"name": "shell", "description": "", "parameters": {}}}
    ]


def test_incomplete_responses_stop_at_auto_continue_limit(interactive_engine, monkeypatch):
    """Assert incomplete model responses stop after three continuations"""
    fake = FakeApi(
        responses=[{"text": f"part {index}", "finish_reason": "length"} for index in range(4)]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="hello")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert len(fake.calls) == 4
    assert [call["text"] for call in fake.calls[1:]] == [INCOMPLETE_RESPONSE_CONTINUATION] * 3
    assert final == "part 3"


def test_incomplete_response_recovers_on_continuation(interactive_engine, monkeypatch):
    """Assert a completed continuation response becomes the final answer"""
    fake = FakeApi(
        responses=[
            {"text": "partial", "finish_reason": "length"},
            {"text": "complete answer"},
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="hello")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert len(fake.calls) == 2
    assert fake.calls[1]["text"] == INCOMPLETE_RESPONSE_CONTINUATION
    assert final == "complete answer"


def test_tool_round_runs_inline_and_sends_results(interactive_engine, monkeypatch):
    """Assert inline tool calls execute and results reach the next request"""
    executed: list[str] = []

    async def execute_and_show(calls, event_handler=None, **kwargs):
        """Record one executed tool batch and return synthetic results"""
        assert kwargs["context"] is interactive_engine
        executed.extend(call.tool_name for call in calls if call.tool_name != "finish")
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output=call.args.get("text", f"{call.tool_name} ok"),
            )
            for call in calls
        ]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {
                "text": "working",
                "tool_calls": [{"id": "c1", "name": "shell", "args": {"command": "echo"}}],
            },
            {"text": "", "tool_calls": [{"id": "f1", "name": "finish", "args": {"text": "interactive done"}}]},
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="run")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert executed == ["shell"]
    assert final == "interactive done"
    assert fake.calls[1]["tool_results"][0]["name"] == "shell"


def test_interrupted_context_skips_calls_and_finalizes(interactive_engine, monkeypatch):
    """Assert an interrupted context skips tool execution and returns the partial text"""
    fake = FakeApi(
        responses=[
            {
                "text": "partial before stop",
                "tool_calls": [{"id": "c1", "name": "shell", "args": {"command": "echo"}}],
            }
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    async def scenario() -> str:
        """Run one interactive turn interrupted mid-operation"""
        interrupted = asyncio.Event()

        def start_interruption() -> None:
            """Inject the interruption while the first stream is active"""
            interactive_engine.interrupted = True
            interrupted.set()

        original_send = StreamRequestAdapter.request

        async def interrupted_send(self, *, schemas, iteration):
            """Inject the interruption once, before the stream runs"""
            if not interrupted.is_set():
                start_interruption()

            return await original_send(self, schemas=schemas, iteration=iteration)

        monkeypatch.setattr(StreamRequestAdapter, "request", interrupted_send)

        return await execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="stop me")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )

    final = asyncio.run(scenario())

    assert final == "partial before stop"
    assert len(fake.calls) == 1
    assert fake.calls[0]["text"] != ""
    skipped_commands = [
        item
        for item in interactive_engine.event_handler.events
        if type(item).__name__ == "StreamChunkReceived" and item.kind == "tool_prefix"
    ]
    assert skipped_commands == []


def test_background_resume_marks_background_wait(interactive_engine, monkeypatch):
    """Assert a background resume continues the working round instead of starting it"""
    fake = FakeApi(responses=[{"text": "resumed"}])
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="resume"), background_resume=True),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert final == "resumed"
    assert interactive_engine.waiting_for_background is False


def test_output_length_and_reasoning_only_responses_continue(interactive_engine, monkeypatch):
    """Assert output-limit and reasoning-only responses each request continuation"""
    fake = FakeApi(
        responses=[
            {"text": "cut off", "finish_reason": "length"},
            {"text": "", "reasoning_content": "private reasoning"},
            {"text": "completed answer"},
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="continue")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert final == "completed answer"
    assert [call["text"] for call in fake.calls] == [
        "continue",
        INCOMPLETE_RESPONSE_CONTINUATION,
        INCOMPLETE_RESPONSE_CONTINUATION,
    ]


def test_fatal_tool_result_terminates_interactive_turn(interactive_engine, monkeypatch):
    """Assert a fatal tool result ends the turn without another model request"""

    async def execute_and_show(calls, event_handler=None, **kwargs):
        """Return a fatal result for the requested tool"""
        return [
            ToolResult(name=calls[0].tool_name, status="error", output="fatal failure", fatal=True)
        ]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {"text": "", "tool_calls": [{"id": "c1", "name": "shell", "args": {"command": "fail"}}]}
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="fail")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert final == "fatal failure"
    assert len(fake.calls) == 1


def test_model_cancellation_returns_interrupted(interactive_engine, monkeypatch):
    """Assert cancellation during a model request finalizes the turn"""

    async def cancel_request(self, *, text, **kwargs):
        """Cancel the active model request"""
        raise asyncio.CancelledError

    monkeypatch.setattr(ModelInvocationService, "send", cancel_request)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    final = asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="cancel")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    assert final == "[Interrupted]"


def test_subagent_foreground_returns_orchestrator_result(interactive_engine, monkeypatch, tmp_path):
    """Assert foreground subagent calls deliver formatted orchestrator results"""
    from necli.core.models.subagents import SubagentResult

    class FakeOrchestrator:
        """Return a scripted result without invoking model services"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept orchestrator construction arguments"""

        async def run(self, tasks):
            """Return one successful task result"""
            return [SubagentResult(task_index=0, response="foreground result")]

    monkeypatch.setattr(subagent_tool, "SubagentOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        subagent_tool, "format_subagent_results", lambda results, run_dir, tasks=None: results[0].response
    )
    call = ToolCall(
        command="subagent", tool_name="subagent", args={"label": "delegate", "prompt": "delegate", "role": "scout"}
    )

    result = asyncio.run(execute_subagent(call=call, context=interactive_engine, background=False))

    assert result.status == "ok"
    assert "foreground result" in result.output


def test_subagent_background_delivers_result(interactive_engine, monkeypatch, tmp_path):
    """Assert background subagent completion publishes its result to the scoped supervisor"""
    from necli.core.models.subagents import SubagentResult

    class FakeOrchestrator:
        """Return a scripted result without invoking model services"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept orchestrator construction arguments"""

        async def run(self, tasks):
            """Return one successful task result"""
            return [SubagentResult(task_index=0, response="background result")]

    monkeypatch.setattr(subagent_tool, "SubagentOrchestrator", FakeOrchestrator)
    monkeypatch.setattr(
        subagent_tool, "format_subagent_results", lambda results, run_dir, tasks=None: results[0].response
    )
    call = ToolCall(
        command="subagent", tool_name="subagent", args={"label": "delegate", "prompt": "delegate", "role": "scout"}
    )

    async def scenario():
        """Run background subagent work and wait for its completion"""
        result = await execute_subagent(call=call, context=interactive_engine)

        if interactive_engine.background_tasks:
            await asyncio.gather(*interactive_engine.background_tasks)

        delivered = interactive_engine.background_manager.drain()
        return result, delivered

    result, delivered = asyncio.run(scenario())

    assert result.status == "ok"
    assert len(delivered) == 1
    assert "background result" in delivered[0].output


def test_subagent_background_cancellation_finishes_external_work(
    interactive_engine, monkeypatch, tmp_path
):
    """Assert cancelling background subagent work clears its pending state"""
    started = asyncio.Event()

    class FakeOrchestrator:
        """Wait until cancellation after confirming the run began"""

        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            """Accept orchestrator construction arguments"""

        async def run(self, tasks):
            """Wait indefinitely for cancellation"""
            started.set()
            await asyncio.Future()

    monkeypatch.setattr(subagent_tool, "SubagentOrchestrator", FakeOrchestrator)
    call = ToolCall(
        command="subagent", tool_name="subagent", args={"label": "delegate", "prompt": "delegate", "role": "scout"}
    )

    async def scenario():
        """Cancel a scheduled subagent run and inspect supervisor state"""
        await execute_subagent(call=call, context=interactive_engine)
        job = next(iter(interactive_engine.background_tasks))
        await started.wait()
        job.cancel()

        with pytest.raises(asyncio.CancelledError):
            await job

        manager = interactive_engine.background_manager
        assert not manager.has_pending_finished()
        delivered = manager.drain()
        return delivered, manager.running()

    delivered, still_running = asyncio.run(scenario())
    assert still_running is False
    assert delivered == []


def test_tool_prefix_chunk_dispatched_between_rounds(interactive_engine, monkeypatch):
    """Assert the visible response tail is dispatched before the next model round"""
    executed: list[str] = []

    async def execute_and_show(calls, event_handler=None, **kwargs):
        """Return one synthetic result for the executed batch"""
        executed.extend(call.tool_name for call in calls if call.tool_name != "finish")
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output=call.args.get("text", f"{call.tool_name} ok"),
            )
            for call in calls
        ]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {
                "text": "now checking",
                "tool_calls": [{"id": "c1", "name": "shell", "args": {"command": "echo"}}],
            },
            {"text": "", "tool_calls": [{"id": "f1", "name": "finish", "args": {"text": "done"}}]},
        ]
    )
    monkeypatch.setattr(ModelInvocationService, "send", fake)
    monkeypatch.setattr(tool_schemas, "get_tool_schemas", lambda mode: FAKE_SCHEMA)

    asyncio.run(
        execute_context(
            context=interactive_engine,
            request=AgentRunRequest(request=UserRequest(text="prefix")),
            delivery=LiveDelivery(),
            continuation=recorded_continuation,
            working_round=start_working_round,
        )
    )

    prefix_chunks = [
        event
        for event in interactive_engine.event_handler.events
        if type(event).__name__ == "StreamChunkReceived" and event.kind == "tool_prefix"
    ]
    assert executed == ["shell"]
    assert len(prefix_chunks) == 1
    assert prefix_chunks[0].text == "now checking"


def test_subagent_cancel_before_background_task_starts_does_not_wake_agent(
    interactive_engine, monkeypatch, tmp_path
):
    """Immediate cancellation clears owned work without waking the parent"""

    class ShouldNotRun:
        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            pass

        async def run(self, tasks):
            pytest.fail("cancelled task should never start orchestration")

    monkeypatch.setattr(subagent_tool, "SubagentOrchestrator", ShouldNotRun)
    call = ToolCall(
        command="subagent",
        tool_name="subagent",
        id="early-cancel",
        args={"label": "delegate", "prompt": "delegate", "role": "scout"},
    )

    async def scenario():
        await execute_subagent(call=call, context=interactive_engine)
        task = next(iter(interactive_engine.background_tasks))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)  # Let task completion callbacks run.
        manager = interactive_engine.background_manager
        assert not manager.has_pending_finished()
        delivered = manager.drain()
        return delivered, manager.running()

    delivered, still_running = asyncio.run(scenario())
    assert not still_running
    assert delivered == []


def test_cancelling_future_swarm_task_does_not_cancel_whole_background_run(
    interactive_engine, monkeypatch, tmp_path
):
    """A task-scoped cancel must not cancel the owning multi-task orchestration."""
    from necli.core.models.subagents import SubagentResult

    calls = []

    class FakeOrchestrator:
        run_dir = tmp_path
        merge_status = ""

        def __init__(self, **kwargs):
            self.controls = kwargs["controls"]

        async def run(self, tasks):
            assert len(tasks) == 2
            assert self.controls[1].request_cancel() is True
            calls.append("task 2 cancelled")
            # A cancellation callback bound to the parent cancels this await.
            await asyncio.sleep(0)
            calls.append("other work still running")
            return [
                SubagentResult(task_index=0, response="task 1 succeeded"),
                SubagentResult(task_index=1, response="", error="interrupted"),
            ]

    monkeypatch.setattr(subagent_tool, "SubagentOrchestrator", FakeOrchestrator)
    call = ToolCall(
        command="subagent",
        tool_name="subagent",
        id="swarm-cancel",
        args={
            "phases": [
                {
                    "tasks": [
                        {"label": "one", "prompt": "one", "role": "scout"},
                        {"label": "two", "prompt": "two", "role": "scout"},
                    ]
                }
            ],
        },
    )

    async def scenario():
        started = await execute_subagent(call=call, context=interactive_engine, mode="swarm")
        await asyncio.gather(*interactive_engine.background_tasks)
        assert not interactive_engine.background_manager.has_pending_finished()
        assert not interactive_engine.background_manager.running()
        return started, interactive_engine.background_manager.drain()

    started, delivered = asyncio.run(scenario())
    assert started.status == "ok", started.output
    assert calls == ["task 2 cancelled", "other work still running"]
    assert delivered == []
