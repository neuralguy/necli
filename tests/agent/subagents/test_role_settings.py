import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.model_access import ApplicationModelAccess
from necli.bootstrap.subagents import _RoleExecutor
from necli.core.models.provider_messages import AIMessage
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.workspace import AgentPreset
from necli.infrastructure.providers.anthropic import AnthropicProvider
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from tests.agent.subagents.test_injected_boundaries import worker


class PayloadProvider(BaseProvider):
    """Capture fully constructed provider payloads without network access"""

    def __init__(self):
        """Provide a global effort to detect unwanted inheritance"""
        super().__init__(streaming=False, reasoning_effort="max")
        self.payloads = []

    async def ainvoke(self, *, messages, **options):
        """Run the real provider parameter builder"""
        self.payloads.append(self._build_params(**options))
        return AIMessage(content="answer")


@pytest.mark.parametrize("role_effort,task_effort,expected", [("default", "default", None), ("high", "default", "high"), ("high", "low", "low")])
def test_worker_effort_reaches_provider_payload(tmp_path, role_effort, task_effort, expected):
    """Exercise worker, application access, gateway and actual payload construction"""
    provider = PayloadProvider()
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: {"reasoning_effort": "max"}.get(key, default)
    gateway = ProviderModelGateway(provider_factory=lambda **kwargs: provider, settings=settings)
    access = ApplicationModelAccess(schema_provider=lambda **kwargs: [], gateway=gateway)
    preset = AgentPreset(name="research", description="Find", base="scout", effort=role_effort)
    runner = worker(tmp_path=tmp_path, model_access=access, preset=preset, effort=task_effort)
    asyncio.run(main=runner._call_model())
    assert provider.payloads[0].get("reasoning_effort") == expected


def test_configured_tools_match_schema_and_execution(tmp_path):
    """Allow an explicit tool override and reject disabled tools at both boundaries"""
    preset = AgentPreset(name="research", description="Find", base="scout", tools=("shell",))
    runner = worker(tmp_path=tmp_path, preset=preset)
    delegate = Mock(execute=AsyncMock(return_value=ToolResult(name="shell", status="ok", output="done")))
    runner.executor = _RoleExecutor(delegate=delegate, catalog=runner.catalog, role="scout", preset=preset)
    assert [schema["function"]["name"] for schema in runner._tools_schema()] == ["shell"]
    results = asyncio.run(main=runner._execute_tool_calls(calls=[ToolCall(id="allowed", command="pwd", tool_name="shell", args={"command": "pwd"})]))
    assert results[0].status == "ok"
    assert delegate.execute.await_count == 1
    runner.preset = AgentPreset(name="research", description="Find", base="scout", tools=())
    assert runner._tools_schema() == []
    results = asyncio.run(main=runner._execute_tool_calls(calls=[ToolCall(id="blocked", command="pwd", tool_name="shell", args={"command": "pwd"})]))
    assert results[0].status == "error"
    assert delegate.execute.await_count == 1


@pytest.mark.parametrize("effort", ["default", "high"])
def test_anthropic_effort_payload(effort):
    """Use the native Anthropic output configuration only for explicit effort"""
    provider = AnthropicProvider(reasoning_effort="max")
    params = provider._build_params_anthropic(reasoning_effort=effort)

    if effort == "default":
        assert "output_config" not in params
    else:
        assert params["output_config"] == {"effort": "high"}
