from dataclasses import replace
from unittest.mock import Mock

import pytest

from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry


@pytest.fixture
def registration():
    """Build a registration containing a nested schema suitable for mutation checks"""
    return RegisteredTool(
        descriptor=ToolDescriptor(
            name="sample",
            description="Sample",
            category="test",
            input_schema={
                "type": "object",
                "properties": {"items": {"type": "array", "items": {"type": "string"}}},
            },
            policy=ToolPolicy(
                allowed_modes=frozenset({AgentMode.AGENT}),
                scheduling="serial",
                stream_phase="inline",
            ),
        ),
        handler=Mock(),
        permission_assessor=Mock(
            return_value=PermissionRequest(
                risk=RiskAssessment(level="read_only"), operation="sample"
            )
        ),
    )


def test_registry_copy_has_independent_registrations_and_generation(registration):
    """Check per-turn copied registrations cannot replace base registration state"""
    registry = ToolRegistry()
    registry.register(tool=registration)
    copied = registry.copy()
    replacement = replace(registration, handler=Mock())
    copied.register(tool=replacement)
    assert registry.get(name="sample") is registration
    assert copied.get(name="sample") is replacement
    assert copied.generation == registry.generation + 1
    assert copied.unregister(name="sample") is replacement
    assert registry.names() == ("sample",)
    assert copied.names() == ()
    generation = copied.generation
    assert copied.unregister(name="missing") is None
    assert copied.generation == generation


def test_catalog_filters_disabled_unavailable_and_disallowed_tools(registration):
    """Check persisted disabled tools, availability, modes and always-enabled policy"""
    registry = ToolRegistry()
    registry.register(tool=registration)
    settings = Mock()
    settings.get.return_value = ["sample"]
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    assert catalog.get(name="missing") is None
    assert not catalog.is_enabled(name="missing")
    assert catalog.descriptors(mode=AgentMode.AGENT) == ()
    assert len(catalog.all_descriptors()) == 1
    assert catalog.get(name="sample").name == "sample"
    registry.register(
        tool=replace(
            registration,
            descriptor=replace(
                registration.descriptor,
                policy=replace(registration.descriptor.policy, always_enabled=True),
            ),
        )
    )
    other = replace(registration, descriptor=replace(registration.descriptor, name="other"))
    registry.register(tool=other)
    settings.get.reset_mock()
    settings.get.return_value = ["sample", "other"]
    assert [descriptor.name for descriptor in catalog.descriptors(mode=AgentMode.AGENT)] == ["sample"]
    settings.get.assert_called_once_with(key="disabled_tools", default=[])
    assert catalog.descriptors(mode=AgentMode.PLANNING) == ()
    registry.unregister(name="other")
    registry.register(tool=replace(registration, available=lambda: False))
    settings.get.return_value = []
    assert catalog.descriptors(mode=AgentMode.AGENT) == ()


@pytest.mark.parametrize("view", ["get", "all", "mode"])
def test_catalog_descriptor_views_isolate_nested_schemas(registration, view):
    """Check nested mutation of any descriptor view leaves canonical inputs untouched"""
    registry = ToolRegistry()
    registry.register(tool=registration)
    settings = Mock()
    settings.get.return_value = []
    catalog = RegistryToolCatalog(registry=registry, settings=settings)

    if view == "get":
        descriptor = catalog.get(name="sample")
    elif view == "all":
        descriptor = catalog.all_descriptors()[0]
    else:
        descriptor = catalog.descriptors(mode=AgentMode.AGENT)[0]

    descriptor.input_schema["properties"]["items"]["items"]["type"] = "integer"
    assert registration.descriptor.input_schema["properties"]["items"]["items"]["type"] == "string"
    assert (
        catalog.descriptors(mode=AgentMode.AGENT)[0].input_schema["properties"]["items"]["items"][
            "type"
        ]
        == "string"
    )


def test_catalog_isolates_mode_specific_schema(registration):
    """Check effective mode schemas are copied instead of changing registration inputs"""
    mode_schema = {"type": "object", "properties": {"action": {"enum": ["read"]}}}
    projector = Mock(return_value=mode_schema)
    registry = ToolRegistry()
    registry.register(tool=replace(registration, mode_schema=projector))
    settings = Mock()
    settings.get.return_value = []
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    descriptor = catalog.descriptors(mode=AgentMode.AGENT)[0]
    projector.assert_called_once_with(mode="agent")
    descriptor.input_schema["properties"]["action"]["enum"].append("write")
    assert mode_schema["properties"]["action"]["enum"] == ["read"]
    assert "action" not in registration.descriptor.input_schema["properties"]
