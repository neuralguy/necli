from __future__ import annotations


def test_tool_registry_tracks_registration_changes_and_copies_state() -> None:
    from necli.core.models.mode import AgentMode
    from necli.core.models.permission import PermissionRequest, RiskAssessment
    from necli.core.models.tools import ToolDescriptor, ToolPolicy
    from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry

    registry = ToolRegistry()
    descriptor = ToolDescriptor(
        name="example",
        description="Example tool",
        input_schema={"type": "object", "properties": {}},
        policy=ToolPolicy(
            allowed_modes=frozenset(AgentMode),
            scheduling="parallel_safe",
            stream_phase="inline",
        ),
        category="test",
    )
    registered = RegisteredTool(
        descriptor=descriptor,
        handler=lambda **kwargs: None,
        permission_assessor=lambda **kwargs: PermissionRequest(
            operation="example", risk=RiskAssessment(level="read_only")
        ),
    )

    assert registry.generation == 0
    registry.register(tool=registered)
    assert registry.generation == 1
    assert registry.get(name="example") is registered
    assert registry.names() == ("example",)

    copied = registry.copy()
    assert copied.get(name="example") is registered
    assert copied.generation == registry.generation
    assert copied.unregister(name="example") is registered
    assert copied.generation == 2
    assert "example" in registry
    assert registry.generation == 1

    assert registry.unregister(name="missing") is None
    assert registry.generation == 1

    registry.register(tool=registered)
    assert registry.generation == 2
    assert registry.get(name="example") is registered
    assert registry.unregister(name="example") is registered
    assert registry.generation == 3
    assert registry.names() == ()


def test_native_provider_tool_calls_keep_tool_name_arguments_and_id() -> None:
    from necli.application.tools.tool_calls import native_tool_calls_to_calls

    calls = native_tool_calls_to_calls(
        native_calls=[
            {"name": "shell", "args": {"command": "printf hello"}, "id": "call-1"},
            {"name": "read_file", "args": {"path": "notes.txt"}},
            {"name": "shell", "args": {}, "id": None},
        ]
    )

    assert [(call.tool_name, call.command, call.args, call.id) for call in calls] == [
        ("shell", "printf hello", {"command": "printf hello"}, "call-1"),
        ("read_file", "read_file", {"path": "notes.txt"}, ""),
        ("shell", "", {}, ""),
    ]
