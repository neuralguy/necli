import asyncio

from necli.application.tools.model_schemas import model_tool_schemas
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


def test_supervisor_registers_its_completion_event() -> None:
    """Initialize completion signaling on the owning supervisor"""
    supervisor = BackgroundSupervisor(event_sink=NullEventSink())
    other = BackgroundSupervisor(event_sink=NullEventSink())
    loop = asyncio.new_event_loop()

    try:
        supervisor.register_event_loop(loop=loop)
        assert supervisor.get_finish_event() is not None
        assert other.get_finish_event() is None
    finally:
        supervisor.close()
        other.close()
        loop.close()


def test_registry_and_schema_owners_are_explicit():
    """Check registry copies and canonical schema projection without runtime locators"""
    registry = ToolRegistry()
    descriptor = ToolDescriptor(
        name="sample",
        description="Sample",
        input_schema={"type": "object", "properties": {"value": {"type": "string"}}},
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="serial",
            stream_phase="after_stream",
        ),
        category="test",
    )
    registry.register(
        tool=RegisteredTool(
            descriptor=descriptor,
            handler=lambda **kwargs: None,
            permission_assessor=lambda **kwargs: None,
        )
    )
    copied = registry.copy()
    registry.unregister(name="sample")
    assert copied.get(name="sample").descriptor is descriptor
    schemas = model_tool_schemas(descriptors=(descriptor,))
    schemas[0]["function"]["parameters"]["properties"]["value"]["type"] = "integer"
    assert descriptor.input_schema["properties"]["value"]["type"] == "string"
