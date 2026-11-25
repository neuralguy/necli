from pathlib import Path

import pytest

from necli.application.tools.execution import ToolExecutionService
from necli.application.tools.model_schemas import get_tool_schemas
from necli.application.tools.service import ToolService
from necli.application.tools.tool_calls import (
    build_repeat_tool_notice,
    native_tool_calls_to_calls,
    tool_call_identity,
)
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision, PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult


class FakeCatalog:
    """Supply descriptors without concrete registrations"""

    def __init__(self, *, items):
        """Store descriptors and record mode requests"""
        self.items = items
        self.modes = []

    def get(self, *, name):
        """Look up a canonical descriptor"""
        return next((item for item in self.items if item.name == name), None)

    def all_descriptors(self):
        """Return all canonical descriptors"""
        return self.items

    def descriptors(self, *, mode):
        """Return mode-selected descriptors"""
        self.modes.append(mode)
        return [item for item in self.items if mode in item.policy.allowed_modes]


class FakeSettings:
    """Store configuration through canonical settings methods"""

    def __init__(self):
        """Initialize configured disabled tools"""
        self.values = {"disabled_tools": ["zeta", "required"]}

    def get(self, *, key, default=None):
        """Read configured values"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Write configured values"""
        self.values[key] = value


class FakeLifecycle:
    """Implement lifecycle test ports without infrastructure"""

    def __init__(self, *, allowed=True, blocked=False, raises=False):
        """Initialize lifecycle events and controlled outcomes"""
        self.allowed = allowed
        self.blocked = blocked
        self.raises = raises
        self.events = []
        self.directory = None
        self.result = ToolResult(name="sample", status="ok", output="done", elapsed=3.0)

    async def decide(self, *, request):
        """Return the configured permission decision"""
        self.events.append(("permission", request))
        return PermissionDecision(allowed=self.allowed, reason="denied")

    def run(self, *, event, payload, working_directory):
        """Record hook payloads and return configured context"""
        self.events.append((event, payload))
        self.directory = working_directory
        return {"blocked": self.blocked, "block_reason": "blocked", "context_text": "extra"}

    async def execute(self, *, call, working_directory):
        """Record execution and produce an outcome"""
        self.events.append(("execute", call))
        self.directory = working_directory

        if self.raises:
            raise ValueError("failure")

        return self.result

    def record(self, *, level, event_name, message, values):
        """Record diagnostic lifecycle events"""
        self.events.append((event_name, {"level": level, **values}))

    def transcript(self, *, role, payload, values):
        """Record the final output"""
        self.events.append((role, payload))


def descriptor(*, name="sample", always_enabled=False):
    """Construct a canonical test descriptor"""
    return ToolDescriptor(
        name=name,
        description="First sentence. More detail",
        input_schema={"type": "object", "properties": {"value": {"type": "string"}}},
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="serial",
            stream_phase="after_stream",
            always_enabled=always_enabled,
        ),
        category="test",
    )


def test_service_uses_descriptor_catalog_and_settings():
    """Check listing and enabled configuration"""
    settings = FakeSettings()
    service = ToolService(
        catalog=FakeCatalog(
            items=[descriptor(name="zeta"), descriptor(name="required", always_enabled=True)]
        ),
        settings=settings,
    )
    assert service.list_tools() == [
        {"name": "required", "description": "First sentence", "enabled": True},
        {"name": "zeta", "description": "First sentence", "enabled": False},
    ]
    assert not service.is_enabled(name="missing")
    assert not service.is_enabled(name="zeta")
    assert service.is_enabled(name="required")
    service.set_enabled(name="required", enabled=False)
    assert settings.values["disabled_tools"] == ["zeta"]
    service.set_enabled(name="zeta", enabled=True)
    assert settings.values["disabled_tools"] == []
    service.set_enabled(name="zeta", enabled=False)
    assert settings.values["disabled_tools"] == ["zeta"]


def test_schemas_use_explicit_catalog_and_isolate_nested_mutation():
    """Check mode projection without strict adjustments"""
    item = descriptor()
    catalog = FakeCatalog(items=[item])
    schemas = get_tool_schemas(catalog=catalog, mode=AgentMode.AGENT)
    assert catalog.modes == [AgentMode.AGENT]
    assert schemas[0]["function"]["parameters"] == item.input_schema
    assert "strict" not in schemas[0]["function"]
    schemas[0]["function"]["parameters"]["properties"]["value"]["type"] = "number"
    assert item.input_schema["properties"]["value"]["type"] == "string"
    assert get_tool_schemas(catalog=catalog, mode=AgentMode.PLANNING) == []


@pytest.mark.parametrize(
    "allowed,blocked,raises,expected_status",
    [
        (True, False, False, "ok"),
        (False, False, False, "error"),
        (True, True, False, "error"),
        (True, False, True, "error"),
    ],
)
@pytest.mark.asyncio
async def test_execution_lifecycle(*, allowed, blocked, raises, expected_status):
    """Check canonical execution, hooks, failures and denied calls"""
    ports = FakeLifecycle(allowed=allowed, blocked=blocked, raises=raises)
    service = ToolExecutionService(
        executor=ports, hooks=ports, permission_policy=ports, diagnostics=ports
    )
    call = ToolCall(command="sample", tool_name="sample", args={"value": "hello"}, id="call-1")
    request = PermissionRequest(
        risk=RiskAssessment(level="low"), operation="sample", parameters=call.args
    )
    directory = Path("/workspace")
    result = await service.execute(
        call=call, descriptor=descriptor(), permission_request=request, working_directory=directory
    )
    assert result.status == expected_status
    assert result.source_call_id == call.id
    events = [event for event, _ in ports.events]

    if not allowed:
        assert events == ["permission"]
        return

    assert ports.directory == directory

    if blocked:
        assert events == ["permission", "PreToolUse"]
        assert result.exit_code == 2
        return

    assert events[:4] == ["permission", "PreToolUse", "tool.execution.started", "execute"]
    assert events[-3:] == ["PostToolUse", "tool.execution.finished", "tool"]
    assert result.output.endswith("\n\n[hook] extra")

    if raises:
        assert "Internal tool error: ValueError: failure" in result.output
        assert result.elapsed > 0
        assert "tool.error" in events
    else:
        assert result is ports.result
        assert result.elapsed == 3.0


def test_call_helpers_use_canonical_models():
    """Check call conversion and repetition identity"""
    calls = native_tool_calls_to_calls(
        native_calls=[
            {"name": "shell", "args": {"command": "pwd"}, "id": "c1"},
            {"name": "read", "args": {"path": "a"}},
        ]
    )
    assert all(isinstance(call, ToolCall) for call in calls)
    assert calls[0].command == "pwd"
    assert calls[1].command == "read"
    assert tool_call_identity(call=calls[1]) == ("read", '{"path": "a"}')
    assert build_repeat_tool_notice(previous_executed=[(calls[0], True)], calls=calls)
    assert not build_repeat_tool_notice(previous_executed=[(calls[0], False)], calls=calls)

