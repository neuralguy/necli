from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from click.testing import CliRunner

from necli.core.models.agent import ModelSelection
from necli.interfaces.headless.command import HeadlessInvocation, run_command


def test_headless_execution_failure_closes_created_run_once(tmp_path):
    """Close a created headless run exactly once after execution fails"""
    agent_run = SimpleNamespace(
        execute=AsyncMock(side_effect=RuntimeError("run failed")),
        close=AsyncMock(),
    )
    services = SimpleNamespace(
        providers=SimpleNamespace(
            get_provider=lambda *, provider_id: SimpleNamespace(
                models=(SimpleNamespace(model_id="model"),), default_model="model"
            )
        ),
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
        create_agent_run=Mock(return_value=agent_run),
    )
    permissions = SimpleNamespace(set_decision=Mock(), get_decision=Mock())
    invocation = HeadlessInvocation(
        services=services,
        selection=ModelSelection(provider_id="provider", model_id="model", display_name="model"),
        permissions=permissions,
    )

    result = CliRunner().invoke(
        cli=run_command,
        args=["--json", "prompt"],
        obj=invocation,
        catch_exceptions=True,
    )

    assert result.exit_code == 1
    assert '"error": "RuntimeError: run failed"' in result.output
    services.create_agent_run.assert_called_once()
    agent_run.execute.assert_awaited_once()
    agent_run.close.assert_awaited_once()
