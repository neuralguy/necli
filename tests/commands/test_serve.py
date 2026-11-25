from unittest.mock import Mock

import pytest
from click.testing import CliRunner

import necli.cli as main
from necli.bootstrap import headless_root, terminal_entry
from necli.interfaces.headless.server import ServeInvocation, serve_command


@pytest.mark.parametrize(
    "arguments",
    [
        ["--port", "65536"],
        ["--timeout", "0"],
        ["--max_tokens", "-1"],
        ["--effort", "invalid"],
        ["--api", "provider", "--base-url", "http://localhost/v1"],
        ["--base-url", "http://localhost/v1"],
        ["--host", "0.0.0.0"],
        ["--workdir", "/__missing_server_workspace__"],
    ],
)
def test_serve_rejects_invalid_configuration_before_composition(monkeypatch, arguments):
    """Reject invalid server settings before entering the composed runtime"""
    monkeypatch.setattr(target=main, name="initialize_process", value=lambda **kwargs: None)
    monkeypatch.delenv(name="NECLI_SERVE_TOKEN", raising=False)
    launch = Mock(side_effect=AssertionError("Unexpected runtime construction"))
    monkeypatch.setattr(target=terminal_entry, name="_exec_composed_runtime", value=launch)
    result = CliRunner().invoke(cli=main.cli, args=["serve", *arguments])
    assert result.exit_code == 2, result.output
    launch.assert_not_called()


def test_serve_passes_transient_settings_and_environment_credentials(monkeypatch, tmp_path):
    """Pass validated settings into composition without reading standard input"""
    monkeypatch.setenv(name="NECLI_SERVE_TOKEN", value="server-secret")
    monkeypatch.setenv(name="NECLI_API_KEY", value="provider-secret")
    launch = Mock()
    result = CliRunner().invoke(
        cli=serve_command,
        args=["--host", "0.0.0.0", "--port", "0", "--base-url", "http://localhost/v1", "--model", "mock", "--effort", "HIGH", "--max_tokens", "1234", "--workdir", str(tmp_path), "--allow-all"],
        obj=ServeInvocation(start=launch),
    )
    assert result.exit_code == 0, result.output
    options = launch.call_args.kwargs["options"]
    assert options.host == "0.0.0.0"
    assert options.port == 0
    assert options.token == "server-secret"
    assert options.api_key == "provider-secret"
    assert options.model == "mock"
    assert options.effort == "high"
    assert options.max_tokens == 1234
    assert options.workdir == str(tmp_path)
    assert options.allow_all is True


def test_serve_runtime_worker_selects_server_composition(monkeypatch):
    """Select the server invocation through the production runtime entry point"""
    import necli.runtime as runtime

    invocation = object()
    launch = Mock()
    monkeypatch.setattr(target=headless_root, name="build_serve_invocation", value=lambda: invocation)
    monkeypatch.setattr(target=runtime, name="cli", value=launch)
    monkeypatch.setattr(target=runtime.sys, name="argv", value=["runtime.py", "serve", "--port", "0"])
    runtime.main()
    launch.assert_called_once_with(args=["serve", "--port", "0"], obj=invocation)
