from contextlib import nullcontext
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.files.patch import TOOL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("invalid_patch", "reason"),
    [
        ("bad", "'bad' is not of type 'object'"),
        (None, "None is not of type 'object'"),
        (1, "1 is not of type 'object'"),
        (["find", "replace"], "['find', 'replace'] is not of type 'object'"),
    ],
)
async def test_patch_validation_error_reaches_terminal_and_replay(
    bound_ui_settings, monkeypatch, tmp_path, expanded, invalid_patch, reason,
):
    """Return the schema error through the real executor and terminal presenter"""
    bound_ui_settings.set_value(key="limits.tool_summary_error_width", value=200)
    rendered = []
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: rendered.append(renderable),
    )
    handler = Mock()
    policy = Mock()
    registry = ToolRegistry()
    registry.register(tool=replace(TOOL, handler=handler))
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    projection = CliAgentProjection()
    presenter = RichAgentPresenter(
        projection=projection,
        shell=SimpleNamespace(),
        ui=SimpleNamespace(settings=current_ui_settings()),
        processes=object(),
    )
    executor = RegistryToolExecutor(
        registry=registry,
        catalog=catalog,
        settings=settings,
        permission_policy=policy,
        event_sink=presenter,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=Mock(),
        mode=AgentMode.AGENT,
        handler_context=lambda **kwargs: nullcontext(),
        bind_cancellation=lambda **kwargs: None,
    )
    call = ToolCall(
        command="patch_file",
        tool_name="patch_file",
        id="invalid-patch",
        args={"path": "example.txt", "patches": [invalid_patch]},
    )
    expected_error = f"Invalid arguments for patch_file at $.patches[0]: {reason}"

    with use_cli_projection(projection=projection):
        tool_view.set_expanded_preview(active=expanded)
        result = await executor.execute(call=call, working_directory=tmp_path)

    assert result.status == "error"
    assert result.exit_code == 1
    assert result.source_call_id == "invalid-patch"
    assert result.output == expected_error
    handler.assert_not_called()
    policy.decide.assert_not_called()
    assert not (tmp_path / "example.txt").exists()
    assert projection.render_store.items[0].payload["result"]["output"] == expected_error
    assert projection.render_store.items[0].payload["call"]["args"] == call.args
    output = StringIO()

    for renderable in rendered:
        Console(file=output, width=200).print(renderable)

    assert output.getvalue().splitlines()[1].strip().endswith(expected_error)
