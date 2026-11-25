import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import necli.application.agent.stream as streaming
from necli.application.agent import lifecycle_operations as entry
from necli.application.agent.engine import AgentEngine
from necli.application.agent.headless_services import CallbackDelivery, unrecorded_continuation
from necli.application.agent.interactive_lifecycle import LiveDelivery
from necli.application.agent.interactive_services import recorded_continuation
from necli.application.agent.loop_kernel import ModelToolLoop
from necli.application.agent.main_lifecycle import start_working_round
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import ModelSelection, TokenUsage, UserRequest
from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed, TextDelta, ToolCallDelta
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from tests.agent.explicit_services import make_run
from tests.agent.test_stream_request import ScriptedConversation, make_context


class SessionRecorder:
    """Capture session records without writing provider or user history to disk"""

    def __init__(self, *, directory):
        """Initialize the session identity and captured messages"""
        self.dir = directory
        self.id = "interactive-test"
        self.records = []
        self.task_runs = []

    def add_assistant_message(self, *, content, **fields):
        """Record one assistant message and provide its event identifier"""
        self.records.append(("assistant", content, fields))
        return SimpleNamespace(id=str(len(self.records)))

    def add_system_message(self, *, content, **fields):
        """Record one continuation instruction"""
        self.records.append(("system", content, fields))

    def add_runtime_event(self, *, content, **fields):
        """Record a synthetic runtime event."""
        self.records.append(("runtime_event", content, fields))

    def add_tool_call_message(self, *, content="", **fields):
        """Record one native tool-call batch"""
        self.records.append(("calls", content, fields))

    def add_tool_result(self, *, content, **fields):
        """Record one complete structured tool-result batch"""
        self.records.append(("results", content, fields))


def run_turn(
    *,
    tmp_path,
    monkeypatch,
    scripts,
    execute=None,
    stop=None,
    speculative_execute=None,
    requests=None,
    prompt_hooks=None,
    before_turn=None,
    concurrent=False,
    hooks=None,
):
    """Run the real entrypoint and spy on the original shared kernel operation"""
    context, events = make_context(tmp_path=tmp_path)
    conversation = ScriptedConversation(scripts=scripts)
    conversation.close_pending_calls = lambda *, reason: None
    conversation.record_tool_results = lambda *, results: None
    conversation.session = SimpleNamespace(provider_id="test", model_id="test")
    conversation.activate = nullcontext
    context.conversation = conversation
    recorder = SessionRecorder(directory=tmp_path)
    runs = []
    loops = []
    original = ModelToolLoop.run
    original_execute = AgentEngine.execute
    engine_calls = []

    async def engine_spy(self, *, request):
        """Capture the run-owned engine while executing its original operation"""
        engine_calls.append(self)
        return await original_execute(self, request=request)

    async def spy(self, *, profile, catalog, budget):
        """Record the real kernel outcome after executing its original body"""
        loops.append(self)
        outcome = await original(self, profile=profile, catalog=catalog, budget=budget)
        runs.append(outcome)
        return outcome

    async def proof(*, working_dir):
        """Return a deterministic workspace proof for the assembled system prompt"""
        return ""

    monkeypatch.setattr(ModelToolLoop, "run", spy)
    monkeypatch.setattr(AgentEngine, "execute", engine_spy)
    monkeypatch.setattr(entry, "gather_proof", proof)
    monkeypatch.setattr(entry, "schedule_system_prompt_count", lambda **kwargs: None)
    if hooks is None:
        monkeypatch.setattr(
            entry, "run_user_prompt_hooks", prompt_hooks or (lambda *args, **kwargs: "")
        )
        monkeypatch.setattr(entry, "fire_stop_hooks", stop or (lambda **kwargs: (False, "")))

    if execute is not None:
        monkeypatch.setattr("necli.application.agent.runner.execute_and_show_async", execute)
        monkeypatch.setattr(streaming, "execute_and_show_async", execute)

    if speculative_execute is not None:
        monkeypatch.setattr(streaming, "execute_and_show_async", speculative_execute)

    context.tool_catalog = None
    session_service = SimpleNamespace(location=lambda *, session, create=False: session.dir, save=lambda **kwargs: None, append_event=lambda **kwargs: None, track=lambda **kwargs: None)
    run = make_run(
        context=context,
        conversation=conversation,
        session=recorder,
        session_service=session_service,
        delivery=LiveDelivery(),
        continuation=recorded_continuation,
        working_round=start_working_round,
        background=True,
        hooks=hooks,
    )
    if requests is None:
        requests = [AgentRunRequest(request=UserRequest(text="hello"))]

    async def scenario():
        """Execute repeated production requests on one run and event loop"""
        if concurrent:
            return await asyncio.gather(*(run.execute(request=request) for request in requests))

        results = []

        for index, request in enumerate(requests):
            if before_turn is not None:
                before_turn(run=run, index=index, results=results)

            results.append(await run.execute(request=request))

        return results

    results = asyncio.run(scenario())
    assert engine_calls == [run.engine] * len(requests)
    assert all(loop is run.engine.loop for loop in loops)
    return results[-1].text, conversation, recorder, runs, events


def test_actual_engine_hook_port(tmp_path, monkeypatch):
    """Route prompt blocking and bounded Stop continuations through the injected hook port"""

    class Hooks:
        """Capture real engine hook payloads without replacing lifecycle operations"""

        def __init__(self):
            """Initialize captured hook calls"""
            self.calls = []

        def run(self, *, event, payload, working_directory):
            """Block one prompt and request Stop continuations for subsequent responses"""
            self.calls.append((event, payload, working_directory))

            if event == "UserPromptSubmit":
                return {
                    "blocked": payload["prompt"] == "blocked",
                    "context_text": "injected context",
                }

            return {"blocked": True, "context_text": "continue from port"}

    hooks = Hooks()
    requests = [
        AgentRunRequest(request=UserRequest(text="blocked")),
        AgentRunRequest(request=UserRequest(text="allowed")),
    ]
    scripts = [
        [Completed(message=ModelMessage(role="assistant", content=f"answer {index}"))]
        for index in range(4)
    ]
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path, monkeypatch=monkeypatch, scripts=scripts, requests=requests, hooks=hooks
    )
    assert result == "answer 3"
    assert len(conversation.requests) == 4
    assert len(runs) == 1
    assert [message.content for message in conversation.requests[0].messages] == [
        "[NECLI EVENT: user_prompt_hook]\ninjected context\n[END NECLI EVENT]",
        "allowed",
    ]
    assert [call[1]["stop_hook_count"] for call in hooks.calls if call[0] == "Stop"] == [0, 1, 2, 3]
    assert all(call[2] == tmp_path for call in hooks.calls)
    # Stop-hook retries are not independently persisted; only the final answer is recorded.
    assert [record[1] for record in recorder.records if record[0] == "assistant"] == ["answer 3"]


def test_actual_engine_owned_background_delivery(tmp_path, monkeypatch):
    """Deliver actual owned results without consuming a different supervisor's channel"""
    external = ToolResult(
        name="shell", status="ok", output="owned external output", source_call_id="external-call"
    )
    notification = BackgroundTaskNotification(
        task_id="owned-job",
        source_tool_call_id="native-call",
        status="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        command="owned command",
        cwd=str(tmp_path),
        output="notification output",
    )
    other = BackgroundSupervisor(event_sink=SimpleNamespace(emit=lambda *, event: None))
    other_result = ToolResult(name="shell", status="ok", output="other owner")

    other.publish_external_result(result=other_result)

    def before_turn(*, run, index, results):
        """Publish completed results into the run's actual supervisor"""
        run.runtime.background.publish_external_result(result=external)
        run.runtime.background.publish_external_result(result=notification)

    result, conversation, _recorder, runs, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=[
            [Completed(message=ModelMessage(role="assistant", content="first"))],
            [Completed(message=ModelMessage(role="assistant", content="after owned results"))],
        ],
        before_turn=before_turn,
    )
    assert result == "after owned results"
    assert runs[0].iterations == 2
    assert conversation.requests[1].background_notifications[0] is notification
    assert "owned external output" in conversation.requests[1].extras
    assert "other owner" not in conversation.requests[1].extras
    assert other.running()
    assert other.drain()[0] is other_result
    assert not other.running()
    assert other.drain() == []
    other.close()


@pytest.mark.parametrize("speculative", [False, True])
def test_interactive_kernel_two_tool_rounds(tmp_path, monkeypatch, speculative):
    """Execute two canonical tool rounds exactly once through the real shared kernel"""
    scripts = []
    executed = []
    speculative_executed = []

    async def execute_speculative(*, calls, **kwargs):
        """Track calls executed by the live stream rather than the regular executor"""
        speculative_executed.extend(call.id for call in calls)
        return await execute(calls=calls, **kwargs)

    for index in range(2):
        call = ToolCall(
            command=f"echo {index}",
            tool_name="shell",
            args={"command": f"echo {index}"},
            id=f"call-{index}",
        )
        events = []

        if speculative:
            events.append(
                ToolCallDelta(
                    index=0,
                    id=call.id,
                    name="shell",
                    args_chunk=json.dumps(obj=call.args),
                    confirmed=True,
                )
            )

        events.append(
            Completed(
                message=ModelMessage(
                    role="assistant", content=f"round {index}", tool_calls=(call,)
                ),
                usage=TokenUsage(input_tokens=2, output_tokens=1),
            )
        )
        scripts.append(events)

    finish_call = ToolCall(
        command="finish", tool_name="finish", args={"text": "finished"}, id="finish-call"
    )
    scripts.append(
        [
            Completed(
                message=ModelMessage(role="assistant", content="", tool_calls=(finish_call,))
            )
        ]
    )

    async def execute(*, calls, **kwargs):
        """Record exact call identities and return canonical results"""
        executed.extend(call.id for call in calls)
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output="finished" if call.tool_name == "finish" else "done",
                command=call.command,
                source_call_id=call.id,
            )
            for call in calls
        ]

    result, conversation, recorder, runs, events = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=scripts,
        execute=execute,
        speculative_execute=execute_speculative,
    )
    assert result == "finished"
    assert executed == ["call-0", "call-1", "finish-call"]

    if speculative:
        assert speculative_executed == ["call-0", "call-1"]
    else:
        assert speculative_executed == []
    assert len(runs) == 1
    assert runs[0].iterations == 3
    assert conversation.closed == [0, 1, 2]
    assert [record[0] for record in recorder.records] == [
        "assistant",
        "calls",
        "results",
        "assistant",
        "calls",
        "results",
        "assistant",
        "calls",
        "results",
        "assistant",
    ]
    assert conversation.requests[1].tool_results[0]["execution_record"]["call"]["id"] == "call-0"
    assert conversation.requests[2].tool_results[0]["execution_record"]["call"]["id"] == "call-1"
    assert (
        len(
            [
                event
                for event in events
                if isinstance(event, StreamChunkReceived) and event.kind == "tool_prefix"
            ]
        )
        == 2
    )


@pytest.mark.parametrize("speculative", [False, True])
def test_interactive_fatal_records_round(tmp_path, monkeypatch, speculative):
    """Persist assistant, native calls and fatal output before stopping without another request"""
    call = ToolCall(command="fail", tool_name="shell", args={"command": "fail"}, id="fatal-id")

    async def execute(*, calls, **kwargs):
        """Return a fatal canonical result"""
        return [
            ToolResult(
                name="shell",
                status="error",
                output="fatal output",
                fatal=True,
                source_call_id=calls[0].id,
            )
        ]

    script = []

    if speculative:
        script.append(
            ToolCallDelta(
                index=0,
                id=call.id,
                name="shell",
                args_chunk=json.dumps(obj=call.args),
                confirmed=True,
            )
        )

    script.append(
        Completed(message=ModelMessage(role="assistant", content="prefix", tool_calls=(call,)))
    )
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path, monkeypatch=monkeypatch, scripts=[script], execute=execute
    )
    assert result == "fatal output"
    assert len(conversation.requests) == 1
    assert runs[0].stop_reason == "fatal_tool"
    assert [record[0] for record in recorder.records] == ["assistant", "calls", "results"]


@pytest.mark.parametrize("kind", ["incomplete", "stop"])
def test_interactive_continuation_and_stop_caps(tmp_path, monkeypatch, kind):
    """Stop retry-only responses after the established continuation cap"""
    scripts = []

    for index in range(4):
        metadata = {}

        if kind == "incomplete":
            metadata["stream_incomplete"] = True

        scripts.append(
            [
                Completed(
                    message=ModelMessage(role="assistant", content=f"answer {index}"),
                    metadata=metadata,
                )
            ]
        )

    def stop(**kwargs):
        """Block completion only for the Stop hook scenario"""
        return kind == "stop", "continue hook"

    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path, monkeypatch=monkeypatch, scripts=scripts, stop=stop
    )
    if kind == "incomplete":
        assert result == "answer 0"
        assert len(conversation.requests) == 1
        assert runs[0].iterations == 1
        assert [record[0] for record in recorder.records].count("assistant") == 1
        assert [record[0] for record in recorder.records].count("system") == 0
    else:
        assert result == "answer 3"
        assert len(conversation.requests) == 4
        assert runs[0].iterations == 4
        # Retry-only Stop responses are persisted only when the policy finally completes.
        assert [record[1] for record in recorder.records if record[0] == "assistant"] == ["answer 3"]
        assert [record[0] for record in recorder.records].count("system") == 0


@pytest.mark.parametrize("later", [False, True])
def test_interactive_cancel_records_partial_once(tmp_path, monkeypatch, later):
    """Save the current streamed partial answer once with an interruption marker"""
    scripts = []

    if later:
        scripts.append(
            [
                Completed(
                    message=ModelMessage(role="assistant", content="prior"),
                    stop_reason="length",
                )
            ]
        )

    scripts.append([TextDelta(text="partial"), asyncio.CancelledError()])
    result, conversation, recorder, _, _ = run_turn(
        tmp_path=tmp_path, monkeypatch=monkeypatch, scripts=scripts
    )
    assert result == "[Interrupted]"
    assert conversation.closed == list(range(len(scripts)))
    assistants = [record for record in recorder.records if record[0] == "assistant"]
    assert len(assistants) == len(scripts)
    assert assistants[-1][1] == "partial"


def test_interactive_background_followup(tmp_path, monkeypatch):
    """Deliver a drained background result through the next canonical request"""
    batches = iter(
        [[ToolResult(name="shell", status="ok", output="background done", command="job")], []]
    )
    monkeypatch.setattr(BackgroundSupervisor, "drain", lambda self: next(batches))
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=[
            [Completed(message=ModelMessage(role="assistant", content="first"))],
            [Completed(message=ModelMessage(role="assistant", content="after background"))],
        ],
    )
    assert result == "after background"
    assert len(conversation.requests) == 2
    assert "background done" in conversation.requests[1].extras
    assert runs[0].iterations == 2
    assert [record[1] for record in recorder.records] == ["first", "after background"]


def test_interactive_inline_only_results(tmp_path, monkeypatch):
    """Deliver actual inline results when completion carries no native tool calls"""
    executed = []

    async def execute(*, calls, **kwargs):
        """Capture the actual streamed call and return its native-identity result"""
        executed.extend(call.id for call in calls)
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output="done" if call.tool_name == "finish" else "inline only",
                command=call.command,
                source_call_id=call.id,
            )
            for call in calls
        ]

    scripts = [
        [
            ToolCallDelta(
                index=0,
                id="inline-id",
                name="shell",
                args_chunk='{"command":"echo inline"}',
                confirmed=True,
            ),
            Completed(message=ModelMessage(role="assistant", content="prefix")),
        ],
        [Completed(message=ModelMessage(role="assistant", content="done"))],
        [
            Completed(
                message=ModelMessage(
                    role="assistant",
                    content="",
                    tool_calls=(
                        ToolCall(
                            command="finish",
                            tool_name="finish",
                            args={"text": "done"},
                            id="inline-finish",
                        ),
                    ),
                )
            )
        ],
    ]
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path, monkeypatch=monkeypatch, scripts=scripts, execute=execute
    )
    assert result == "done"
    assert executed == ["inline-id", "inline-finish"]
    assert runs[0].iterations == 3
    assert conversation.requests[1].tool_results[0]["execution_record"]["call"]["id"] == "inline-id"
    assert [record[0] for record in recorder.records] == [
        "assistant",
        "calls",
        "results",
        "assistant",
        "runtime_event",
        "assistant",
        "calls",
        "results",
        "assistant",
    ]


def test_repeated_turns_resolve_current_state(tmp_path, monkeypatch):
    """Avoid stale services and recordings after blocking, cancellation and replacement"""
    hooks = iter([None, "", "", ""])
    replacement = ScriptedConversation(
        scripts=[
            [Completed(message=ModelMessage(role="assistant", content="resumed"))],
            [Completed(message=ModelMessage(role="assistant", content="replacement final"))],
        ]
    )
    replacement.session = SimpleNamespace(provider_id="new", model_id="replacement")
    replacement.selection = ModelSelection(
        provider_id="new", model_id="replacement", display_name="replacement"
    )
    replacement.activate = nullcontext
    replacement.close_pending_calls = lambda *, reason: None
    new_recorder = SessionRecorder(directory=tmp_path)
    resolved = []

    def before_turn(*, run, index, results):
        """Replace current dependencies after cancellation and capture resolved services"""
        if index == 3:
            assert [result.text for result in results] == ["", "normal", "[Interrupted]"]
            run.replace_conversation(conversation=replacement)
            run.replace_session(session=new_recorder)

        resolved.append(run.engine.services(request=requests[index]))

    requests = []

    for index in range(5):
        requests.append(
            AgentRunRequest(
                request=UserRequest(text=f"turn {index}"),
                is_continuation=index > 0,
                background_resume=index == 3,
            )
        )

    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=[
            [Completed(message=ModelMessage(role="assistant", content="normal"))],
            [TextDelta(text="partial"), asyncio.CancelledError()],
        ],
        requests=requests,
        prompt_hooks=lambda **kwargs: next(hooks),
        before_turn=before_turn,
    )
    assert result == "replacement final"
    assert len({id(lifecycle) for lifecycle in resolved}) == 5
    assert resolved[3].conversation is replacement
    assert resolved[3].session is new_recorder
    assert resolved[3].model == "replacement"
    assert conversation.closed == [0, 1]
    assert replacement.closed == [0, 1]
    assert recorder.records[0][1] == "normal"
    assert any(record[0] == "assistant" and "partial" in record[1] for record in recorder.records)
    assert [record[1] for record in new_recorder.records] == ["resumed", "replacement final"]
    assert len(runs) == 3


def test_actual_engine_serializes_current_sink_overrides(tmp_path, monkeypatch):
    """Run concurrent live requests with distinct sinks through the actual engine"""
    captured = [[], []]
    requests = [
        AgentRunRequest(
            request=UserRequest(text=f"turn {index}"),
            is_continuation=index > 0,
            event_sink=SimpleNamespace(emit=lambda event, events=events: events.append(event)),
        )
        for index, events in enumerate(captured)
    ]
    scripts = [
        [TextDelta(text=text), Completed(message=ModelMessage(role="assistant", content=text))]
        for text in ("first", "second")
    ]
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=scripts,
        requests=requests,
        concurrent=True,
    )
    assert result == "second"
    assert len(runs) == 2
    assert conversation.closed == [0, 1]
    assert [record[1] for record in recorder.records] == ["first", "second"]
    responses = [
        [event.text for event in events if isinstance(event, ModelResponseReceived)]
        for events in captured
    ]
    assert responses == [["first"], ["second"]]


def test_actual_engine_recomposes_delivery_and_recording(tmp_path, monkeypatch):
    """Change actual operations on one run without changing request shape or lifecycle"""
    chunks = []
    requests = [
        AgentRunRequest(request=UserRequest(text="live")),
        AgentRunRequest(
            request=UserRequest(text="callback"), is_continuation=True, on_chunk=chunks.append
        ),
    ]

    def before_turn(*, run, index, results):
        """Select independently composed callback operations for the later turn"""
        if index == 1:
            assert results[0].text == "recorded"
            run.delivery = CallbackDelivery()
            run.continuation = unrecorded_continuation
            run.working_round = None
            run.background = False

    scripts = [
        [Completed(message=ModelMessage(role="assistant", content="recorded"))],
        [
            TextDelta(text="unrecorded"),
            Completed(message=ModelMessage(
                role="assistant", content="unrecorded",
                tool_calls=(ToolCall(command="finish", tool_name="finish"),),
            )),
        ],
    ]
    result, conversation, recorder, runs, _ = run_turn(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        scripts=scripts,
        requests=requests,
        before_turn=before_turn,
    )
    assert result == "unrecorded"
    assert chunks == ["unrecorded"]
    assert len(runs) == 2
    assert conversation.closed == [0, 1]
    assert [record[1] for record in recorder.records] == ["recorded"]


def test_interactive_error_closes_stream(tmp_path, monkeypatch):
    """Propagate a transport error after closing its canonical iterator"""
    with pytest.raises(expected_exception=RuntimeError, match="transport failure"):
        run_turn(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            scripts=[[RuntimeError("transport failure")]],
        )
