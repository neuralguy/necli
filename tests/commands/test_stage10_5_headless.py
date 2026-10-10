import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import click
import pytest
from click.testing import CliRunner

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.agent import ModelSelection
from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.headless.bootstrap import create_headless_run
from necli.interfaces.headless.command import (
    HeadlessInvocation,
    _HeadlessEventHandler,
    _run_once,
    run_command,
)
from necli.interfaces.headless.projection import HeadlessProjection


@pytest.fixture
def invocation():
    """Build explicitly composed frontend test dependencies"""
    run = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(text="answer")), close=AsyncMock()
    )
    factory = Mock(return_value=run)
    settings = Mock()
    settings.get.return_value = 3
    providers = Mock()
    permissions = Mock()
    permissions.get_decision.return_value = "ask"
    services = FrontendServices(
        providers=providers,
        model_stats=Mock(),
        diagnostics=Mock(),
        git=Mock(),
        tools=Mock(),
        sessions=Mock(),
        runtime=Mock(),
        integrations=Mock(),
        settings=settings,
        background=Mock(),
        create_agent_run=factory,
    )
    return HeadlessInvocation(
        services=services,
        selection=ModelSelection(provider_id="probe", model_id="model"),
        permissions=permissions,
    )


def test_click_requires_injection():
    """Reject a command without composed dependencies"""
    result = CliRunner().invoke(cli=run_command, args=["hello"])
    assert result.exit_code == 1
    assert "supplied by composition" in result.output


def test_click_ephemeral_provider(invocation, monkeypatch):
    """Execute a no-key transient provider without saving settings"""
    monkeypatch.delenv(name="NECLI_API_KEY", raising=False)
    result = CliRunner().invoke(
        cli=run_command,
        args=[
            "--base-url",
            "http://example.invalid/v1",
            "--model",
            "ephemeral-model",
            "--full-json",
            "--allow-all",
            "hello",
        ],
        obj=invocation,
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["text"] == "answer"
    assert payload["model"] == "ephemeral-model"
    command = invocation.services.providers.execute.call_args.kwargs["command"]
    assert command.action == "ephemeral"
    assert command.values["api_key"] == ""
    assert command.values["requires_auth"] is False
    invocation.services.settings.set.assert_not_called()
    invocation.permissions.set_decision.assert_called_once_with(
        tool="*", decision="allow", scope="process"
    )
    factory = invocation.services.create_agent_run
    factory.assert_called_once()
    assert "tool_registry" not in factory.call_args.kwargs
    assert "session_service" not in factory.call_args.kwargs
    assert "integration_service" not in factory.call_args.kwargs
    assert "session" not in factory.call_args.kwargs
    factory.return_value.execute.assert_awaited_once()
    factory.return_value.close.assert_awaited_once()


@pytest.mark.parametrize("failure", [None, RuntimeError("broken"), TimeoutError()])
def test_run_once_cleanup(invocation, failure):
    """Close the run once on success, failure, and timeout"""
    run = invocation.services.create_agent_run.return_value
    run.execute.side_effect = failure
    coroutine = _run_once(
        services=invocation.services,
        selection=invocation.selection,
        permissions=invocation.permissions,
        prompt="hello",
        workdir="/tmp",
        handler=_HeadlessEventHandler(quiet=True),
        timeout=1,
    )

    if failure is None:
        text, metadata = asyncio.run(coroutine)
        assert text == "answer"
        assert metadata["model"] == "model"
    elif isinstance(failure, TimeoutError):
        with pytest.raises(expected_exception=click.ClickException, match="timeout"):
            asyncio.run(coroutine)
    else:
        with pytest.raises(expected_exception=RuntimeError, match="broken"):
            asyncio.run(coroutine)

    invocation.services.create_agent_run.assert_called_once()
    run.execute.assert_awaited_once()
    run.close.assert_awaited_once()


@pytest.mark.parametrize("decision, allowed", [("ask", False), ("deny", False), ("allow", True)])
def test_permission_policy(invocation, decision, allowed):
    """Use injected permission decisions without interactive confirmation"""
    invocation.permissions.get_decision.return_value = decision
    create_headless_run(
        services=invocation.services,
        selection=invocation.selection,
        event_sink=_HeadlessEventHandler(),
        permissions=invocation.permissions,
        workdir="/tmp",
    )
    policy = invocation.services.create_agent_run.call_args.kwargs["permission_policy"]
    result = asyncio.run(policy.decide(request=SimpleNamespace(operation="shell")))
    assert result.allowed is allowed
    invocation.permissions.get_decision.assert_called_once_with(tool="shell")


def test_projection_counts():
    """Count typed responses and tools without builtin special cases"""
    projection = HeadlessProjection()
    projection.emit(
        event=ModelResponseReceived(text="answer", usage={"input_tokens": 7, "output_tokens": 4})
    )

    for name in ("shell", "plan", "poll", "subagent", "custom"):
        projection.emit(
            event=ToolFinished(
                call=ToolCall(command="", tool_name=name, args={}, id=name),
                result=ToolResult(name=name, status="ok", output="done"),
            )
        )

    assert projection.model_calls == 1
    assert projection.input_tokens == 7
    assert projection.output_tokens == 4
    assert projection.tool_calls == 5
    assert [tool["name"] for tool in projection.tools] == [
        "shell",
        "plan",
        "poll",
        "subagent",
        "custom",
    ]
