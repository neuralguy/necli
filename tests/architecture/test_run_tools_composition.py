from types import SimpleNamespace

import pytest

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.messages import _truncate
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import TOOL as EXPAND_TOOL
from necli.infrastructure.tools.runtime.result_cache import ResultCache


class _Settings:
    def get(self, *, key, default=None):
        return default

    def set_value(self, *, key, value):
        pass


class _Hooks:
    def run(self, *, event, payload, working_directory):
        return {}


class _Diagnostics:
    def record(self, **kwargs):
        pass

    def transcript(self, **kwargs):
        pass


class _Cancellation:
    def bind_job(self, *, job_id):
        pass

    def clear_job(self, *, job_id):
        pass

    def cancel(self):
        pass


class _Permissions:
    async def decide(self, *, request):
        return PermissionDecision(allowed=True)


@pytest.mark.asyncio
async def test_per_turn_factory_isolates_registrations_and_executes_echo(tmp_path):
    """Original registration and per-turn handler bindings cannot leak between runs."""
    registry = ToolRegistry()
    descriptor = ToolDescriptor(
        name="echo_test",
        description="Echo",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="parallel", stream_phase="after_stream"
        ),
        category="test",
    )
    calls = []

    def handler(*, call):
        calls.append(call.args["text"])
        return ToolResult(name=call.tool_name, status="ok", output=call.args["text"])

    registry.register(
        tool=RegisteredTool(
            descriptor=descriptor,
            handler=handler,
            permission_assessor=lambda *, call: PermissionRequest(
                risk=RiskAssessment(level="read_only"), operation="echo_test"
            ),
        )
    )
    factory = RegistryRunToolServicesFactory(
        registry=registry,
        settings=_Settings(),
        hooks=_Hooks(),
        diagnostics=_Diagnostics(),
        cancellation_factory=_Cancellation,
    )

    def context(directory):
        return SimpleNamespace(
            mode="agent",
            working_dir=str(directory),
            event_handler=NullEventSink(),
            permission_policy=_Permissions(),
            tool_cancel_scope=None,
            plan_service=None,
            result_cache=ResultCache(),
        )

    one_context = context(tmp_path)
    two_context = context(tmp_path)
    one = factory(
        context=one_context,
        model=SimpleNamespace(provider_id="test", model_id="test"),
        interaction=None,
        background=False,
    )
    two = factory(
        context=two_context,
        model=SimpleNamespace(provider_id="test", model_id="test"),
        interaction=None,
        background=False,
    )
    assert isinstance(one, RunToolServices)
    assert one.catalog is not two.catalog
    assert one.executor.registry is not two.executor.registry
    assert registry.get(name="echo_test").handler is handler
    result = await one.executor.execute(
        call=ToolCall(
            id="echo-1", tool_name="echo_test", command="echo_test", args={"text": "hello"}
        ),
        working_directory=tmp_path,
    )
    assert result.status == "ok"
    assert result.output == "hello"
    assert result.source_call_id == "echo-1"
    assert calls == ["hello"]
    assert one_context.tool_cancel_scope is None


@pytest.mark.asyncio
async def test_file_delivery_disappears_when_bot_disconnects(tmp_path):
    """Keep delivery out of other turns and reject stale calls after shutdown"""
    connected = False
    sent = []

    async def send_files(*, paths, as_photo):
        """Record uploads that would have reached the frontend"""
        sent.append((paths, as_photo))
        return [42]

    delivery = SimpleNamespace(can_send_files=lambda: connected, send_files=send_files)
    registry = ToolRegistry()
    factory = RegistryRunToolServicesFactory(registry=registry, settings=_Settings(), hooks=_Hooks(), diagnostics=_Diagnostics(), cancellation_factory=_Cancellation)
    options = dict(
        context=SimpleNamespace(mode="agent", event_handler=NullEventSink(), permission_policy=_Permissions()),
        model=SimpleNamespace(provider_id="test", model_id="test"), interaction=None, background=False,
    )
    assert factory(**options, file_delivery=delivery).catalog.descriptors(mode=AgentMode.AGENT) == ()
    connected = True
    turn = factory(**options, file_delivery=delivery)
    assert [tool.name for tool in turn.catalog.descriptors(mode=AgentMode.AGENT)] == ["telegram_send"]
    assert factory(**options).catalog.descriptors(mode=AgentMode.AGENT) == ()
    assert registry.names() == ()
    connected = False
    assert turn.catalog.descriptors(mode=AgentMode.AGENT) == ()
    path = tmp_path / "stale.txt"
    path.write_text(data="must not be uploaded", encoding="utf-8")
    result = await turn.executor.execute(
        call=ToolCall(tool_name="telegram_send", command="", args={"files": [{"path": str(path)}]}),
        working_directory=tmp_path,
    )
    assert result.status == "error"
    assert result.output == "Tool 'telegram_send' is not available in agent mode. Available tools: "
    assert sent == []


@pytest.mark.asyncio
async def test_expand_result_uses_truncation_cache_without_cross_run_leaks(tmp_path):
    """Expand retained output through the composed executor and isolate run caches"""
    registry = ToolRegistry()
    registry.register(tool=EXPAND_TOOL)
    factory = RegistryRunToolServicesFactory(
        registry=registry,
        settings=_Settings(),
        hooks=_Hooks(),
        diagnostics=_Diagnostics(),
        cancellation_factory=_Cancellation,
    )
    text = "complete tool output\n" * 100
    services = []
    caches = []

    for _ in range(2):
        cache = ResultCache()
        caches.append(cache)
        context = SimpleNamespace(
            mode="agent",
            working_dir=str(tmp_path),
            event_handler=NullEventSink(),
            permission_policy=_Permissions(),
            tool_cancel_scope=None,
            result_cache=cache,
        )
        services.append(factory(
            context=context,
            model=SimpleNamespace(provider_id="test", model_id="test"),
            interaction=None,
            background=False,
        ))

    shortened = _truncate(text=text, max_len=200, result_cache=caches[0])
    result_id = shortened.split('expand via call expand_tool_result {"id": "')[1].split('"')[0]
    call = ToolCall(
        id="expand-1", tool_name="expand_tool_result", command="expand_tool_result",
        args={"id": result_id},
    )
    expanded = await services[0].executor.execute(call=call, working_directory=tmp_path)
    missing = await services[1].executor.execute(call=call, working_directory=tmp_path)

    assert shortened.startswith(f'... [40 of {len(text)} chars shown, {len(text) - 40} skipped — expand via call expand_tool_result {{"id": "{result_id}"}}] ...\n\n')
    assert shortened.endswith(text[-20:])
    assert expanded.status == "ok"
    assert expanded.output == text
    assert expanded.full_content is True
    assert expanded.source_call_id == "expand-1"
    assert missing.status == "error"
    assert missing.exit_code == 1
    assert registry.get(name="expand_tool_result").handler is EXPAND_TOOL.handler


def test_subagent_registration_requires_handler_factory():
    """A registered subagent must never silently retain an unbound execution path."""
    registry = ToolRegistry()
    descriptor = ToolDescriptor(
        name="subagent",
        description="Subagent",
        input_schema={"type": "object"},
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="parallel", stream_phase="after_stream"
        ),
        category="test",
    )
    registry.register(
        tool=RegisteredTool(
            descriptor=descriptor,
            handler=lambda *, call: None,
            permission_assessor=lambda *, call: None,
        )
    )
    factory = RegistryRunToolServicesFactory(
        registry=registry,
        settings=_Settings(),
        hooks=_Hooks(),
        diagnostics=_Diagnostics(),
        cancellation_factory=_Cancellation,
    )
    context = SimpleNamespace(
        mode="agent",
        working_dir=".",
        event_handler=NullEventSink(),
        permission_policy=_Permissions(),
        tool_cancel_scope=None,
        plan_service=None,
    )
    with pytest.raises(RuntimeError, match="subagent"):
        factory(
            context=context,
            model=SimpleNamespace(provider_id="test", model_id="test"),
            interaction=None,
            background=False,
        )


def test_catalog_wire_schema_projection_does_not_mutate_shared_registration():
    """Per-mode and parallel provider projections must isolate nested schema objects."""
    from necli.infrastructure.tools.catalog import RegistryToolCatalog

    input_schema = {
        "type": "object",
        "properties": {"options": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    }
    descriptor = ToolDescriptor(
        name="schema_test",
        description="Test schema isolation",
        input_schema=input_schema,
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode), scheduling="parallel", stream_phase="after_stream"
        ),
        category="test",
    )
    registry = ToolRegistry()
    registry.register(
        tool=RegisteredTool(
            descriptor=descriptor,
            handler=lambda *, call: ToolResult(name=call.tool_name, status="ok", output=""),
            permission_assessor=lambda *, call: PermissionRequest(
                risk=RiskAssessment(level="read_only"), operation="test"
            ),
        )
    )
    original = {
        "type": "object",
        "properties": {"options": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    }
    one = RegistryToolCatalog(registry=registry, settings=_Settings())
    two = RegistryToolCatalog(registry=registry, settings=_Settings())

    schema_one = one.descriptors(mode=AgentMode(value="agent"))[0].input_schema
    schema_two = two.descriptors(mode=AgentMode(value="agent"))[0].input_schema
    schema_one["properties"]["options"]["additionalProperties"] = False

    assert schema_two == original
    assert input_schema == original
    assert registry.get(name="schema_test").descriptor.input_schema == original
