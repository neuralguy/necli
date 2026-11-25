import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.conversation import ApiSession
from necli.application.diagnostics import NullDiagnosticSink
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.run_tools import RegistryRunToolServicesFactory
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionDecision
from necli.core.models.prompts import PromptTemplates
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.files.create_file import TOOL as CREATE
from necli.infrastructure.tools.files.grep import TOOL as GREP
from necli.infrastructure.tools.files.read import TOOL as READ
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.runtime.cancellation import CancellationScope
from necli.infrastructure.tools.runtime.catalog import RegisteredTool, ToolRegistry
from necli.infrastructure.tools.shell import TOOL as SHELL
from necli.resources.prompts import base
from tests.agent.explicit_services import MemoryCache


def builder():
    """Compose real mode guides through the public prompt templates"""
    return PromptBuilder(templates=PromptTemplates(role=base.ROLE, role_enforcement=base.ROLE_ENFORCEMENT, base=base.BASE, mode_planning=base.MODE_PLANNING, subagents_agent=base.SUBAGENTS_AGENT, subagents_swarm=base.SUBAGENTS_SWARM))


def test_mode_switch_updates_runtime_without_duplicate_history_instructions():
    """Mode instructions are rebuilt in the next system prompt, not copied to history."""
    session = ApiSession(provider_id="p", model_id="m", gateway=Mock())
    archive = Mock()
    context = SimpleNamespace(mode="agent", prompt_builder=builder(), api_session=session)
    run = SimpleNamespace(mode=AgentMode.AGENT, context=context, session=archive)
    runtime = FrontendRuntimeService(agent_run=run)
    runtime.set_mode(mode="swarm")
    assert context.mode == "swarm"
    assert run.mode == AgentMode.SWARM
    runtime.set_mode(mode="agent")
    assert context.mode == "agent"
    assert run.mode == AgentMode.AGENT
    runtime.set_mode(mode="agent")
    assert session.messages == []
    archive.add_system_message.assert_not_called()


@pytest.mark.parametrize(argnames="name", argvalues=["create_file", "patch_file", "web_search"])
def test_swarm_catalog_and_executor_allow_agent_tools(tmp_path, name):
    """Expose agent tools in swarm and execute them through permissions"""
    registry = ToolRegistry()
    handler = Mock(return_value=ToolResult(name=name, status="ok", output="completed"))

    for tool_name in ("read", "grep", "shell", "create_file", "patch_file", "web_search", "subagent", "plan", "poll", "tasks", "finish"):
        registry.register(tool=RegisteredTool(descriptor=ToolDescriptor(name=tool_name, description=tool_name, category="test", input_schema={"type": "object"}, policy=ToolPolicy(allowed_modes=frozenset({AgentMode.AGENT}), scheduling="serial", stream_phase="after_stream")), handler=handler, permission_assessor=Mock()))

    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    assert {descriptor.name for descriptor in catalog.descriptors(mode=AgentMode.SWARM)} == {"read", "grep", "shell", "create_file", "patch_file", "web_search", "subagent", "plan", "poll", "tasks", "finish"}
    executor = RegistryToolExecutor(registry=registry, catalog=catalog, permission_policy=SimpleNamespace(decide=AsyncMock(return_value=PermissionDecision(allowed=True, reason=""))), event_sink=Mock(), hooks=SimpleNamespace(run=Mock(return_value={})), diagnostics=Mock(), cancellation_factory=Mock(), mode=AgentMode.SWARM, handler_context=lambda **kwargs: nullcontext(), bind_cancellation=Mock())
    result = asyncio.run(main=executor.execute(call=ToolCall(tool_name=name, command=name, args={}), working_directory=tmp_path))
    assert result.status == "ok", result.output
    assert result.output == "completed"
    handler.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(argnames="allowed", argvalues=[True, False])
@pytest.mark.parametrize(argnames=("tool", "args", "expected"), argvalues=[
    (CREATE, {"path": "created.txt", "content": "created-content"}, "created.txt"),
    (READ, {"path": "sample.txt"}, "swarm-marker"),
    (GREP, {"pattern": "swarm-marker", "path": "sample.txt"}, "swarm-marker"),
    (SHELL, {"command": "ls sample.txt"}, "sample.txt"),
])
async def test_swarm_inspection_tools_execute_with_permissions(tmp_path, tool, args, expected, allowed):
    """Exercise real file and process handlers through run composition and permissions"""
    sample = tmp_path / "sample.txt"
    sample.write_text(data="swarm-marker\n", encoding="utf-8")
    registry = ToolRegistry()
    registry.register(tool=tool)
    events = NullEventSink()
    background = BackgroundSupervisor(event_sink=events)
    permissions = SimpleNamespace(
        decide=AsyncMock(return_value=PermissionDecision(allowed=allowed, reason="denied")),
    )
    hooks = SimpleNamespace(run=Mock(return_value={}))
    context = SimpleNamespace(
        mode="swarm",
        working_dir=f"{tmp_path}",
        event_handler=events,
        permission_policy=permissions,
        tool_cancel_scope=None,
        result_cache=MemoryCache(),
    )
    factory = RegistryRunToolServicesFactory(
        registry=registry,
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
        hooks=hooks,
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=lambda: CancellationScope(processes=background),
        background_process_control=background,
    )
    services = factory(context=context, model=Mock(), interaction=None, background=False)
    assert {item.name for item in services.catalog.descriptors(mode=AgentMode.SWARM)} == {
        tool.descriptor.name,
    }
    call = ToolCall(tool_name=tool.descriptor.name, command=tool.descriptor.name, args=args)
    result = await services.executor.execute(call=call, working_directory=tmp_path)
    permissions.decide.assert_awaited_once()

    if allowed:
        assert result.status == "ok", result.output
        assert expected in result.output
        assert hooks.run.call_count == 2
    else:
        assert result.status == "error"
        assert "[permission denied] denied" in result.output
        hooks.run.assert_not_called()

    assert sample.read_text(encoding="utf-8") == "swarm-marker\n"

    if tool is CREATE:
        if allowed:
            assert (tmp_path / "created.txt").read_text(encoding="utf-8") == "created-content"
        else:
            assert not (tmp_path / "created.txt").exists()
