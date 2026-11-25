import pytest

import necli.infrastructure.tools.executor as registry_module
from necli.application.agent.executor import execute_and_show_async
from necli.application.sessions.transcript import deserialize_tool_call, deserialize_tool_result
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.tools.files.create_file import TOOL as CREATE_TOOL
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from tests.agent.test_executor import execution


class RecordingPolicy:
    """Record every permission request and approve it"""

    def __init__(self) -> None:
        """Initialize request storage"""
        self.requests = []

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        """Record a prepared request and allow execution"""
        self.requests.append(request)
        return PermissionDecision(allowed=True)


@pytest.mark.asyncio
async def test_malformed_arguments_are_rejected_without_permission_request(tmp_path) -> None:
    """Reject missing required arguments before any user approval is requested"""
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
async def test_defaults_are_normalized_once_before_permission_assessment(monkeypatch, tmp_path) -> None:
    """Fill schema defaults once and hand the normalized arguments to the assessor"""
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


def test_unknown_tool_round_trips_generic_presentation() -> None:
    """Preserve an unknown tool call and its structured result through render storage"""
    call = ToolCall(
        id="call-unknown",
        command="unknown command",
        tool_name="unknown_tool",
        args={"path": "example.txt", "options": {"verbose": True}},
    )
    result = ToolResult(
        name=call.tool_name,
        status="ok",
        output="Updated example.txt",
        command=call.command,
        source_call_id=call.id,
        result_kind="file_change",
        data={"path": "example.txt", "changed_lines": 3},
        effects=(ResourceEffect(kind="modify", resource="example.txt"),),
    )
    store = RenderStore()
    store.add_tool(call=call, result=result)

    restored = RenderStore.from_dict(d=store.to_dict())
    assert len(restored.items) == 1
    assert restored.items[0].kind == "tool"
    restored_call = deserialize_tool_call(d=restored.items[0].payload["call"])
    restored_result = deserialize_tool_result(d=restored.items[0].payload["result"])

    assert restored_call == call
    assert restored_result.name == result.name
    assert restored_result.status == result.status
    assert restored_result.output == result.output
    assert restored_result.command == result.command
    assert restored_result.source_call_id == call.id
    assert restored_result.result_kind == result.result_kind
    assert restored_result.data == result.data
    assert restored_result.effects == result.effects


def test_file_write_to_protected_path_is_assessed_destructive() -> None:
    """Classify writes to protected system paths as destructive"""
    request = CREATE_TOOL.permission_assessor(
        call=ToolCall(
            command="create",
            tool_name="create_file",
            args={"path": "/etc/example", "content": "example"},
        )
    )
    assert request.risk.level == "destructive"
    assert request.resources == ("/etc/example",)
