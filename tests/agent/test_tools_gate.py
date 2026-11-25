from dataclasses import replace
from types import SimpleNamespace

import pytest

import necli.infrastructure.tools.executor as registry_module
from necli.application.agent.executor import execute_and_show_async
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.files.create_file import TOOL as CREATE_TOOL
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.interfaces.cli.ui.agent.render_store import RenderStore, deserialize_tool_result
from necli.interfaces.cli.ui.configuration.settings import UIConfig
from tests.agent.test_executor import execution


class RecordingPolicy:
    """Record approved permission requests"""

    def __init__(self) -> None:
        """Initialize request storage"""
        self.requests = []

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        """Record and approve a prepared request"""
        self.requests.append(request)
        return PermissionDecision(allowed=True)


@pytest.mark.asyncio
async def test_malformed_call_never_reaches_permission(tmp_path) -> None:
    """Reject malformed arguments without requesting user approval"""
    policy = RecordingPolicy()
    context, _, _ = execution(tmp_path=tmp_path, policy=policy)
    registry = context.tool_executor.registry
    registry.register(tool=CREATE_TOOL)
    results = await execute_and_show_async(
        calls=[ToolCall(command="create_file", tool_name="create_file", args={})],
        event_handler=context.event_handler,
        context=context,
    )
    assert results[0].status == "error"
    assert "required" in results[0].output
    assert policy.requests == []


@pytest.mark.asyncio
async def test_normalization_runs_once_before_assessment(monkeypatch, tmp_path) -> None:
    """Normalize defaults once before tool-owned permission assessment"""
    validations = []
    original = registry_module.validate_and_normalize

    def validate(*, tool_name, args, descriptor):
        """Record each central validation invocation"""
        validations.append(tool_name)
        return original(tool_name=tool_name, args=args, descriptor=descriptor)

    def assess(*, call):
        """Inspect normalized arguments before granting permission"""
        assert call.args["enabled"] is False
        return PermissionRequest(risk=RiskAssessment(level="tool"), operation=call.tool_name)

    async def execute(*, call):
        """Return a structured result through the common async lifecycle"""
        return ToolResult(name=call.tool_name, status="ok", output="done", command=call.command)

    context, _, _ = execution(tmp_path=tmp_path, policy=RecordingPolicy())
    registry = context.tool_executor.registry
    registry.register(
        tool=RegisteredTool(
            descriptor=ToolDescriptor(
                name="probe",
                description="Probe tool",
                input_schema={
                    "type": "object",
                    "properties": {"enabled": {"type": "boolean", "default": False}},
                },
                policy=ToolPolicy(
                    allowed_modes=frozenset({AgentMode.AGENT}),
                    scheduling="serial",
                    stream_phase="inline",
                ),
                category="process",
            ),
            handler=execute,
            permission_assessor=assess,
        )
    )
    monkeypatch.setattr(target=registry_module, name="validate_and_normalize", value=validate)

    results = await execute_and_show_async(
        calls=[ToolCall(command="probe", tool_name="probe", args={})],
        event_handler=context.event_handler,
        context=context,
    )

    assert results[0].status == "ok"
    assert validations == ["probe"]
    assert registry.get(name="probe") is not None


def test_file_write_risk_is_tool_owned() -> None:
    """Classify protected paths without frontend heuristics"""
    request = CREATE_TOOL.permission_assessor(
        call=ToolCall(
            command="create",
            tool_name="create_file",
            args={"path": "/etc/example", "content": "example"},
        )
    )
    assert request.risk.level == "destructive"
    assert request.resources == ("/etc/example",)


def test_unknown_tool_round_trips_generic_presentation(tmp_path) -> None:
    """Render unknown descriptor metadata and preserve its structured result"""
    context, _, _ = execution(tmp_path=tmp_path, policy=RecordingPolicy())
    registry = context.tool_executor.registry
    source = registry.get(name="create_file")
    registry.register(
        tool=replace(
            source,
            descriptor=replace(source.descriptor, name="fresh_lookup", category="filesystem"),
        )
    )
    settings = SimpleNamespace(
        get=lambda *, key, default=None: {
            "tools": {"_default": {"label": "Tool", "emoji": "?"}},
            "tool_categories": {"filesystem": {"emoji": "≡"}},
        }.get(key, default),
        set_value=lambda *, key, value: None,
    )
    ui = UIConfig(settings=settings)
    result = ToolResult(
        name="fresh_lookup",
        status="ok",
        output="content",
        result_kind="file_content",
        data={"path": "a.txt"},
        effects=(ResourceEffect(kind="read", resource="a.txt"),),
    )

    metadata = ui.tool(
        name="fresh_lookup", category=registry.get(name="fresh_lookup").descriptor.category
    )

    assert metadata["label"] == "Fresh Lookup"
    assert metadata["emoji"] == "≡"
    store = RenderStore()
    store.add_tool(call=ToolCall(command="lookup", tool_name=result.name), result=result)
    restored = deserialize_tool_result(d=store.items[0].payload["result"])
    assert restored.effects == result.effects
    assert restored.data == result.data
