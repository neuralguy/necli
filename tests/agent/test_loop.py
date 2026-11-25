from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import necli.application.agent.runner as runner
import necli.infrastructure.hooks.config as config_hooks
from necli.application.agent.context import AgentContext
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.telemetry import NullTelemetrySink, RunTelemetry
from necli.application.model_invocation import ModelInvocationService
from necli.core.models.agent import AgentMode, TokenUsage, UserRequest
from necli.core.models.messages import ModelMessage
from necli.core.models.permission import PermissionDecision
from necli.core.models.streaming import (
    Completed,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageUpdate,
)
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.permission import PermissionRequest
from necli.infrastructure.configuration import paths as config_paths
from necli.infrastructure.persistence import settings_store as config_settings
from tests.agent.main_execution import execute_context


class AllowPolicy:
    """Approve tool execution requests in loop tests"""

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        """Approve one requested operation"""
        return PermissionDecision(allowed=True)


FAKE_SCHEMA = [{"type": "function", "function": {"name": "shell", "parameters": {}}}]


class RecordingSink:
    """Collect agent events published during one run"""

    def __init__(self) -> None:
        """Start with an empty event list"""
        self.events = []

    def emit(self, *, event) -> None:
        """Append one emitted event"""
        self.events.append(event)


class FakeApi:
    """Record model conversation requests and replay scripted responses"""

    def __init__(self, responses: list[dict]) -> None:
        """Store the scripted response sequence"""
        self.responses = responses
        self.calls: list[dict] = []

    def events(self, *, request):
        """Stream one scripted response through the canonical event interface"""
        return self._events(request=request)

    def record_tool_results(self, *, results):
        """Accept the canonical terminal tool-result recording call"""

    async def _events(self, *, request):
        """Yield normalized events from one scripted response"""
        self.calls.append({"text": request.messages[-1].content, "request": request})
        response = self.responses[len(self.calls) - 1]
        for call in response.get("tool_calls", []):
            yield ToolCallDelta(
                index=0, id=call.get("id", ""), name=call.get("name", ""), args_chunk=""
            )

        text = response.get("text", "")

        for chunk in response.get("chunks", ()):
            yield TextDelta(text=chunk)

        if text and not response.get("chunks"):
            yield TextDelta(text=text)

        if response.get("reasoning_content"):
            yield ReasoningDelta(text=response["reasoning_content"])

        usage_data = response.get("usage", {})
        usage = TokenUsage(
            input_tokens=usage_data.get("input_tokens", 0),
            output_tokens=usage_data.get("output_tokens", 0),
        )
        yield UsageUpdate(usage=usage)
        calls = tuple(
            ToolCall(
                command=call.get("args", {}).get("command", call.get("name", "shell")),
                tool_name=call.get("name", "shell"),
                args=call.get("args", {}),
                id=call.get("id", ""),
            )
            for call in response.get("tool_calls", [])
        )
        yield Completed(
            message=ModelMessage(role="assistant", content=text, tool_calls=calls),
            stop_reason=response.get("finish_reason") or "",
            usage=usage,
        )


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
def engine(tmp_path: Path, isolated_config):
    """Yield an isolated headless AgentContext with an event sink and telemetry"""
    workdir = tmp_path / "work"
    workdir.mkdir()
    context = AgentContext(working_dir=str(workdir), mode="agent", silent_console=True)
    context.event_handler = RecordingSink()
    context.conversation = None
    context.tool_schema_provider = lambda mode: FAKE_SCHEMA
    context.permission_policy = AllowPolicy()
    context._turn_stats = RunTelemetry(sink=NullTelemetrySink()).start_turn(
        session_id=context.session_id
    )
    yield context


def test_simple_answer_returns_final_text(engine):
    """Assert a plain provider answer returns its sanitized final text"""
    fake = FakeApi(responses=[{"text": "plain answer"}])
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(context=engine, request=AgentRunRequest(request=UserRequest(text="hello")))
    )

    assert final == "plain answer"
    assert len(fake.calls) == 1
    assert fake.calls[0]["request"].system_prompt
    assert fake.calls[0]["request"].tool_results == ()
    assert fake.calls[0]["request"].tools == tuple(
        engine.tool_catalog.descriptors(mode=AgentMode.AGENT)
    )


def test_public_entrypoint_composes_active_conversation(engine, monkeypatch):
    """Run the public entrypoint against the composition-owned active native session"""
    from tests.agent.explicit_services import make_conversation

    async def respond(self, *, text, **kwargs):
        """Return a native response through the actual composition bridge"""
        return {"text": "composed answer", "tool_calls": [], "usage": {"input": 2}}

    monkeypatch.setattr(ModelInvocationService, "send", respond)
    engine.conversation = make_conversation(model_id="model")
    assert (
        asyncio.run(
            execute_context(
                context=engine, request=AgentRunRequest(request=UserRequest(text="hello"))
            )
        )
        == "composed answer"
    )

    assert engine.conversation is not None


def test_headless_on_chunk_receives_streamed_text(engine):
    """Assert streamed chunk callbacks receive the provider text"""
    fake = FakeApi(responses=[{"text": "final text", "chunks": ["part-one ", "part-two"]}])

    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA
    chunks: list[str] = []

    def on_chunk(text: str) -> None:
        """Collect one streamed chunk"""
        chunks.append(text)

    final = asyncio.run(
        execute_context(
            context=engine,
            request=AgentRunRequest(request=UserRequest(text="hi"), on_chunk=on_chunk),
        )
    )

    assert chunks == ["part-one ", "part-two"]
    assert final == "final text"


def test_user_prompt_hook_block_skips_model(engine, isolated_necli_home):
    """Assert a blocking UserPromptSubmit hook returns without a model call"""
    hooks_file = isolated_necli_home / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    blocking_hook = (
        'python3 -c "import sys,json;'
        "sys.stdout.write(json.dumps({'decision':'block','reason':'no'}))\""
    )
    hooks_file.write_text(
        data=json.dumps(
            obj={"UserPromptSubmit": [{"hooks": [{"type": "command", "command": blocking_hook}]}]}
        ),
        encoding="utf-8",
    )
    config_hooks._cache = None
    config_hooks._cache_mtime = -1.0
    fake = FakeApi(responses=[{"text": "should not run"}])
    engine.conversation = fake

    final = asyncio.run(
        execute_context(
            context=engine, request=AgentRunRequest(request=UserRequest(text="blocked prompt"))
        )
    )

    assert final == ""
    assert fake.calls == []


def test_native_tool_rounds_execute_in_order(engine, monkeypatch):
    """Assert registered calls execute and return results in provider order"""
    executed: list[str] = []

    async def execute_and_show(calls, event_handler=None, permission_policy=None, **kwargs):
        """Record one executed tool batch and return synthetic results"""
        executed.extend(call.tool_name for call in calls if call.tool_name != "finish")
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output=call.args.get("text", f"{call.tool_name} done"),
                source_call_id=call.id,
            )
            for call in calls
        ]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {
                "text": "",
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {"id": "c1", "name": "shell", "args": {"command": "echo one"}},
                    {
                        "id": "c2",
                        "name": "web_search",
                        "args": {"query": "weather"},
                    },
                    {"id": "c3", "name": "shell", "args": {"command": "echo two"}},
                ],
            },
            {"text": "", "tool_calls": [{"id": "f1", "name": "finish", "args": {"text": "summary done"}}]},
        ]
    )
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(
            context=engine, request=AgentRunRequest(request=UserRequest(text="run tools"))
        )
    )

    assert executed == ["shell", "web_search", "shell"]
    assert final == "summary done"
    second = fake.calls[1]["request"]
    assert second.messages[-1].content == ""
    payloads = second.tool_results
    assert [payload["name"] for payload in payloads] == ["shell", "web_search", "shell"]
    assert payloads[0]["output"] == "shell done"
    assert payloads[1]["output"] == "web_search done"


def test_duplicate_tool_calls_dedupe(engine, monkeypatch):
    """Assert two identical provider calls collapse into one execution"""
    executed: list[str] = []

    async def execute_and_show(calls, event_handler=None, permission_policy=None, **kwargs):
        """Record one executed tool batch and return synthetic results"""
        executed.extend(call.tool_name for call in calls if call.tool_name != "finish")
        return [
            ToolResult(
                name=call.tool_name,
                status="ok",
                output=call.args.get("text", f"{call.tool_name} done"),
                source_call_id=call.id,
            )
            for call in calls
        ]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {
                "text": "",
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {"id": "a", "name": "shell", "args": {"command": "echo same"}},
                    {"id": "b", "name": "shell", "args": {"command": "echo same"}},
                ],
            },
            {"text": "", "tool_calls": [{"id": "f1", "name": "finish", "args": {"text": "done"}}]},
        ]
    )
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(context=engine, request=AgentRunRequest(request=UserRequest(text="dup")))
    )

    assert executed == ["shell"]
    assert final == "done"


def test_stop_hook_continuation_then_completion(engine, monkeypatch, isolated_necli_home):
    """Assert a blocking Stop hook requests one bounded continuation"""
    hooks_file = isolated_necli_home / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    continue_once = (
        'python3 -c "import sys,json,os;'
        "count=int(open(os.environ['STOP_LOG']).read())+1;"
        "open(os.environ['STOP_LOG'],'w').write(str(count));"
        "sys.stdout.write(json.dumps({'decision':'block'} if count==1 else {}))\""
    )
    hooks_file.write_text(
        data=json.dumps(obj={"Stop": [{"hooks": [{"type": "command", "command": continue_once}]}]}),
        encoding="utf-8",
    )
    config_hooks._cache = None
    config_hooks._cache_mtime = -1.0
    monkeypatch.setenv("STOP_LOG", str(isolated_necli_home / "stop_hits"))
    (isolated_necli_home / "stop_hits").write_text(data="0", encoding="utf-8")
    fake = FakeApi(responses=[{"text": "first draft"}, {"text": "final after hook"}])
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(
            context=engine, request=AgentRunRequest(request=UserRequest(text="stop hook"))
        )
    )

    assert final == "final after hook"
    assert [call["text"] for call in fake.calls] == [
        "stop hook",
        "The Stop hook blocked completion. Continue the current task",
    ]
    assert (isolated_necli_home / "stop_hits").read_text(encoding="utf-8") == "2"


def test_stop_hook_limit_ends_round(engine, isolated_necli_home):
    """Assert Stop hooks cannot force continuations past the configured limit"""
    hooks_file = isolated_necli_home / "hooks.json"
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    always_block = (
        "python3 -c \"import sys,json;sys.stdout.write(json.dumps({'decision':'block'}))\""
    )
    hooks_file.write_text(
        data=json.dumps(obj={"Stop": [{"hooks": [{"type": "command", "command": always_block}]}]}),
        encoding="utf-8",
    )
    config_hooks._cache = None
    config_hooks._cache_mtime = -1.0
    fake = FakeApi(responses=[{"text": "draft"} for _ in range(4)])
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(
            context=engine, request=AgentRunRequest(request=UserRequest(text="hook loop"))
        )
    )

    assert final == "draft"
    assert len(fake.calls) == 4


def test_truncated_response_requests_continuation(engine):
    """Assert a likely truncated response requests one continuation"""
    truncated = "y" * 46000 + ","
    fake = FakeApi(responses=[{"text": truncated}, {"text": "done"}])
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    final = asyncio.run(
        execute_context(
            context=engine, request=AgentRunRequest(request=UserRequest(text="truncated"))
        )
    )

    assert final == "done"
    assert [call["text"] for call in fake.calls] == [
        "truncated",
        "Your previous reply was cut off by the token limit. Continue from where you stopped",
    ]


def test_tool_round_sends_structured_results(engine, monkeypatch):
    """Assert dependencies reach execution and tool results remain structured"""
    observed = {}

    async def execute_and_show(calls, event_handler=None, permission_policy=None, **kwargs):
        """Record dependencies and return one synthetic result"""
        observed["permission_policy"] = kwargs["context"].permission_policy
        observed["concurrency"] = engine.subagent_max_concurrency
        return [ToolResult(name=calls[0].tool_name, status="ok", output=calls[0].args.get("text", "ok"))]

    monkeypatch.setattr(runner, "execute_and_show_async", execute_and_show)
    fake = FakeApi(
        responses=[
            {
                "text": "",
                "finish_reason": "tool_calls",
                "tool_calls": [{"id": "t1", "name": "shell", "args": {"command": "echo"}}],
            },
            {"text": "", "tool_calls": [{"id": "f1", "name": "finish", "args": {"text": "final done"}}]},
        ]
    )
    engine.conversation = fake
    engine.tool_schema_provider = lambda mode: FAKE_SCHEMA

    policy = AllowPolicy()
    engine.permission_policy = policy
    engine.subagent_max_concurrency = 4
    final = asyncio.run(
        execute_context(context=engine, request=AgentRunRequest(request=UserRequest(text="tools")))
    )

    assert observed == {"permission_policy": policy, "concurrency": 4}
    assert final == "final done"
    assert len(fake.calls) == 2
    assert fake.calls[1]["request"].tool_results[0]["output"] == "ok"
