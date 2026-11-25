from __future__ import annotations

import asyncio
import json
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from click.testing import CliRunner

from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.headless.command import HeadlessInvocation, _HeadlessEventHandler, run_command
from necli.interfaces.headless.bootstrap import create_headless_run
from necli.core.models.agent import ModelSelection
from necli.core.models.providers import ProviderCapabilities
from necli.core.models.tools import ToolCall, ToolResult

PROBE_PROVIDER = "probe-headless"
PROBE_MODEL = "probe-headless-model"


def _separate_stderr_runner() -> CliRunner:
    """Capture stderr separately on both old and new Click releases."""
    options = {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    return CliRunner(**options)


def _make_run(*, text: str = "answer", failure: BaseException | None = None) -> SimpleNamespace:
    """Build a fake frontend run recording submitted requests"""
    captured: list = []

    async def execute(*, request):
        """Capture the canonical request and return the fake outcome"""
        if failure is not None:
            raise failure

        captured.append(request)
        return SimpleNamespace(text=text)

    return SimpleNamespace(execute=execute, close=AsyncMock(), requests=captured)


def _build_invocation(*, provider_view, permissions=None, run=None, selection=None) -> tuple[HeadlessInvocation, Mock]:
    """Build injected frontend test dependencies with mocked providers"""
    run = run or _make_run()
    factory = Mock(return_value=run)
    settings = Mock()
    settings.get.return_value = 3
    providers = Mock()
    providers.get_provider.return_value = provider_view
    services = FrontendServices(providers=providers, model_stats=Mock(), diagnostics=Mock(), git=Mock(), tools=Mock(), sessions=Mock(), runtime=Mock(), integrations=Mock(), settings=settings, background=Mock(), create_agent_run=factory)
    invocation = HeadlessInvocation(services=services, selection=selection or ModelSelection(provider_id=PROBE_PROVIDER, model_id=PROBE_MODEL), permissions=permissions or Mock())
    return invocation, factory


def _ready_provider(*, auth_kind: str = "api_key") -> SimpleNamespace:
    """Build a provider view serving the probe model"""
    return SimpleNamespace(
        models=[SimpleNamespace(model_id=PROBE_MODEL, display_name=PROBE_MODEL), SimpleNamespace(model_id="probe-second-model", display_name="probe-second-model")],
        default_model=PROBE_MODEL,
        descriptor=SimpleNamespace(capabilities=ProviderCapabilities(auth_kind=auth_kind)),
        configuration={"id": PROBE_PROVIDER, "type": "openai_compatible", "base_url": "http://probe.invalid/v1"},
    )


def test_run_json_and_full_json_are_mutually_exclusive() -> None:
    """Assert the flag conflict exits with a usage error"""
    from necli.cli import cli

    result = _separate_stderr_runner().invoke(cli=cli, args=["run", "--json", "--full-json", "hi"])

    assert result.exit_code == 2
    assert "--json and --full-json are mutually exclusive" in result.stderr


def test_run_api_and_base_url_are_mutually_exclusive() -> None:
    """Assert the provider conflict exits with a usage error"""
    from necli.cli import cli

    result = _separate_stderr_runner().invoke(cli=cli, args=["run", "--api", PROBE_PROVIDER, "--base-url", "http://probe.invalid/v1", "hi"])

    assert result.exit_code == 2
    assert "--api and --base-url are mutually exclusive" in result.stderr


def test_run_empty_prompt_exits_with_json_error() -> None:
    """Assert an empty prompt reports a JSON error on stdout"""
    from necli.cli import cli

    result = _separate_stderr_runner().invoke(cli=cli, args=["run", "--json"], input="")

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "empty prompt" in payload["error"]


def test_run_empty_prompt_exits_with_text_error() -> None:
    """Assert an empty prompt reports a text error on stderr"""
    from necli.cli import cli

    result = _separate_stderr_runner().invoke(cli=cli, args=["run"], input="")

    assert result.exit_code == 2
    assert "empty prompt" in result.stderr
    assert result.stdout == ""


def test_run_without_provider_exits_with_usage_error() -> None:
    """Assert a missing provider fails before any model request"""
    invocation, factory = _build_invocation(provider_view=None, run=None, selection=ModelSelection(provider_id="", model_id="", display_name=""))
    invocation.services.providers.get_provider.return_value = None

    result = _separate_stderr_runner().invoke(cli=run_command, args=["hi"], obj=invocation)

    assert result.exit_code == 2
    assert "No API provider selected" in result.stderr
    factory.assert_not_called()


def test_run_unknown_provider_exits_with_usage_error() -> None:
    """Assert an unknown provider name fails with its name"""
    invocation, _ = _build_invocation(provider_view=None, selection=ModelSelection(provider_id="", model_id="", display_name=""))
    invocation.services.providers.get_provider.return_value = None

    result = _separate_stderr_runner().invoke(cli=run_command, args=["hi", "--json", "--api", "no-such-provider"], obj=invocation)

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert "no-such-provider" in payload["error"]


def test_run_missing_workdir_exits_with_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert a nonexistent working directory fails"""
    invocation, factory = _build_invocation(provider_view=_ready_provider())
    monkeypatch.chdir("/")

    result = _separate_stderr_runner().invoke(cli=run_command, args=["hi", "--json", "--api", PROBE_PROVIDER, "--workdir", "/no-such-workdir-xyz"], obj=invocation)

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert "workdir does not exist" in payload["error"]
    factory.assert_not_called()


def test_run_provider_without_models_exits_with_usage_error() -> None:
    """Assert a provider with no models fails"""
    provider = _ready_provider()
    provider.models = []
    provider.default_model = ""
    invocation, _ = _build_invocation(provider_view=provider)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["hi", "--json", "--api", PROBE_PROVIDER], obj=invocation)

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert "no models configured" in payload["error"]


def test_run_base_url_requires_model() -> None:
    """Assert the ephemeral provider path demands a model id"""
    invocation, _ = _build_invocation(provider_view=None)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--base-url", "http://probe.invalid/v1", "hi", "--json"], obj=invocation)

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert "--model is required with --base-url" in payload["error"]


def test_run_json_success_reports_final_text() -> None:
    """Assert the JSON payload carries text, model, and workdir"""
    run = _make_run(text="HEADLESS FINAL ANSWER")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "say something", "--json"], obj=invocation)

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["text"] == "HEADLESS FINAL ANSWER"
    assert payload["model"] == PROBE_MODEL
    assert run.requests[0].request.text == "say something"


def test_run_text_success_prints_final_answer() -> None:
    """Assert text mode prints the answer on stdout and the summary on stderr"""
    run = _make_run(text="PLAIN ANSWER")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "say something"], obj=invocation)

    assert result.exit_code == 0
    assert result.stdout == "PLAIN ANSWER\n"
    assert "✓ Worked" in result.stderr


def test_run_full_json_reports_model_and_tool_stats() -> None:
    """Assert the full report carries model, tool, and usage statistics"""
    run = _make_run(text="FULL REPORT TEXT")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "hi", "--full-json", "--quiet"], obj=invocation)

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["text"] == "FULL REPORT TEXT"
    assert payload["model"] == PROBE_MODEL
    assert payload["stats"]["model_calls"] == 0
    assert payload["responses"] == []
    assert payload["tools"] == []


def test_run_timeout_exits_with_failure() -> None:
    """Assert an exceeded timeout fails the run and closes it once"""
    run = _make_run(failure=TimeoutError())
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "hi", "--json", "--timeout", "1.0", "--allow-all"], obj=invocation)

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    run.close.assert_awaited_once()


def test_run_projection_collects_typed_tool_facts() -> None:
    """Assert the handler collects canonical tool entries from typed events"""
    handler = _HeadlessEventHandler()
    handler.emit(event=ModelResponseReceived(text="answer", usage={"input_tokens": 12, "output_tokens": 6}))
    handler.emit(event=ToolFinished(call=ToolCall(command="echo hi", tool_name="shell", args={"command": "echo hi"}, id="call_1"), result=ToolResult(name="shell", status="ok", output="hi\n", exit_code=0)))

    assert handler.model_calls == 1
    assert handler.input_tokens == 12
    assert handler.output_tokens == 6
    assert handler.tool_calls == 1
    assert handler.responses[0]["text"] == "answer"
    assert handler.tools[0]["name"] == "shell"
    assert handler.tools[0]["args"] == {"command": "echo hi"}
    assert handler.tools[0]["status"] == "ok"
    assert handler.tools[0]["output"] == "hi\n"


def test_run_summary_and_responses_exclude_cached_input() -> None:
    """Display fresh input while preserving the full usage counters"""
    handler = _HeadlessEventHandler()
    handler.emit(event=ModelResponseReceived(
        text="answer", usage={"input_tokens": 1_580_000, "output_tokens": 6, "cache_read_tokens": 1_460_000},
    ))

    assert handler.input_tokens == 1_580_000
    assert handler.cache_read_tokens == 1_460_000
    assert handler.responses[0]["input_tokens"] == 120_000
    assert handler.responses[0]["cache_read_tokens"] == 1_460_000
    assert "♻1.46M ↑120.0K ↓6" in handler.summary_line(duration=1.0)

    handler.emit(event=ModelResponseReceived(
        text="cached", usage={"input_tokens": 100, "output_tokens": 2, "cache_read": 100},
    ))

    assert handler.responses[1]["input_tokens"] == 0
    assert handler.cache_read_tokens == 1_460_100


def test_run_headless_denies_ask_tools_without_allow_all() -> None:
    """Assert ask-mode tools are denied in headless runs"""
    permissions = Mock()
    permissions.get_decision.return_value = "ask"
    run = _make_run(text="DONE")
    invocation, factory = _build_invocation(provider_view=_ready_provider(), permissions=permissions, run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "run the command", "--full-json", "--quiet"], obj=invocation)

    assert result.exit_code == 0
    policy = factory.call_args.kwargs["permission_policy"]
    decision = asyncio.run(policy.decide(request=SimpleNamespace(operation="shell")))
    assert decision.allowed is False
    assert "denied" in decision.reason.lower()
    permissions.set_decision.assert_not_called()


def test_run_merges_argv_and_stdin_into_one_prompt() -> None:
    """Assert piped stdin is appended to the argv prompt"""
    run = _make_run(text="OK")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "argv part", "--full-json", "--quiet"], obj=invocation, input="stdin part")

    assert result.exit_code == 0
    assert run.requests[0].request.text == "argv part\n\n--- STDIN ---\nstdin part"


def test_run_model_override_selects_requested_model() -> None:
    """Assert the model override changes the served model"""
    run = _make_run(text="OK")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "-m", "probe-second-model", "hi", "--full-json", "--quiet"], obj=invocation)

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["model"] == "probe-second-model"


def test_run_key_override_sends_bearer_header_without_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert the run key reaches the transport without persistence"""
    monkeypatch.delenv(name="NECLI_API_KEY", raising=False)
    provider = _ready_provider()
    invocation, _ = _build_invocation(provider_view=provider)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "hi", "--json", "--quiet", "--key", "sk-probe-override"], obj=invocation)

    assert result.exit_code == 0
    commands = [call.kwargs["command"] for call in invocation.services.providers.execute.call_args_list]
    assert commands[-1].action == "ephemeral"
    assert commands[-1].values["api_key"] == "sk-probe-override"
    invocation.services.settings.set.assert_not_called()
    invocation.services.settings.set_value.assert_not_called()


def test_run_api_route_persists_active_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert the provider route records the selection without configuration writes"""
    from necli.infrastructure import configuration as config

    writes = []
    monkeypatch.setattr(config, "set_value", lambda *, key, value: writes.append((key, value)))
    run = _make_run(text="OK")
    invocation, _ = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "hi", "--json", "--quiet"], obj=invocation)

    assert result.exit_code == 0
    assert writes == []


def test_run_ephemeral_base_url_writes_nothing_to_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Assert the base-url route stores no provider or key"""
    monkeypatch.delenv(name="NECLI_API_KEY", raising=False)
    run = _make_run(text="EPHEMERAL OK")
    invocation, _ = _build_invocation(provider_view=None, run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--base-url", "http://ephemeral.invalid/v1", "-m", "ephemeral-model", "hi", "--json", "--quiet", "--key", "sk-ephemeral-probe"], obj=invocation)

    assert result.exit_code == 0
    command = invocation.services.providers.execute.call_args.kwargs["command"]
    assert command.action == "ephemeral"
    assert command.values["api_key"] == "sk-ephemeral-probe"
    # An ephemeral key must activate the wire Authorization header.
    assert command.values["requires_auth"] is True
    invocation.services.settings.set.assert_not_called()
    invocation.services.settings.set_value.assert_not_called()


def test_blocked_prompt_does_not_affect_next_headless_turn() -> None:
    """Assert one blocked run never corrupts the next turn"""
    first = _make_run(text="")
    invocation, first_factory = _build_invocation(provider_view=_ready_provider(), run=first)
    blocked = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "blocked", "--json"], obj=invocation)

    assert blocked.exit_code == 0
    assert json.loads(blocked.stdout)["text"] == ""
    first_factory.assert_called_once()

    second = _make_run(text="NORMAL TURN")
    invocation, second_factory = _build_invocation(provider_view=_ready_provider(), run=second)
    normal = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "normal", "--json"], obj=invocation)

    assert normal.exit_code == 0
    assert json.loads(normal.stdout)["text"] == "NORMAL TURN"
    second_factory.assert_called_once()
    assert second.requests[0].request.text == "normal"


def test_run_no_session_persistence_for_headless_run() -> None:
    """Assert headless runs create no persisted session directories"""
    run = _make_run(text="OK")
    invocation, factory = _build_invocation(provider_view=_ready_provider(), run=run)

    result = _separate_stderr_runner().invoke(cli=run_command, args=["--api", PROBE_PROVIDER, "hi", "--json", "--quiet"], obj=invocation)

    assert result.exit_code == 0
    invocation.services.sessions.create.assert_not_called()
    invocation.services.sessions.save.assert_not_called()
    factory.assert_called_once()
    assert "session" not in factory.call_args.kwargs
    factory.return_value.close.assert_awaited_once()


def test_run_command_lazy_route_resolves_from_cli_group() -> None:
    """Assert the lazy CLI group resolves the run command"""
    from necli.cli import cli

    result = _separate_stderr_runner().invoke(cli=cli, args=["--help"])

    assert result.exit_code == 0
    assert "run" in result.output
    assert run_command.name == "run"


def test_create_headless_run_uses_injected_interaction_choices() -> None:
    """Assert headless run construction passes neutral interaction choices"""
    permissions = Mock()
    permissions.get_decision.return_value = "ask"
    run = _make_run()
    invocation, factory = _build_invocation(provider_view=_ready_provider(), permissions=permissions, run=run)

    create_headless_run(services=invocation.services, selection=invocation.selection, event_sink=_HeadlessEventHandler(), permissions=permissions, workdir="/tmp")
    asyncio.run(factory.call_args.kwargs["permission_policy"].decide(request=SimpleNamespace(operation="shell")))

    kwargs = factory.call_args.kwargs
    assert kwargs["permission_policy"].__class__.__name__ == "ConfiguredPermissionPolicy"
    assert kwargs["provider_id"] == PROBE_PROVIDER
    assert kwargs["model_id"] == PROBE_MODEL
    assert kwargs["api_session"] is None
    assert "tool_registry" not in kwargs
    assert "session_service" not in kwargs
    assert "integration_service" not in kwargs
    permissions.get_decision.assert_called_once_with(tool="shell")


def test_headless_explicit_prompt_does_not_block_on_idle_inherited_stdin(monkeypatch):
    """A parent may keep a pipe open forever; positional prompts must still run."""
    import os
    from necli.interfaces.headless import command as headless_command

    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(read_fd, "r") as stream:
            monkeypatch.setattr(headless_command.sys, "stdin", stream)
            # The write descriptor remains open, but contains no data.
            assert headless_command._read_stdin_if_piped(has_prompt=True) == ""
    finally:
        os.close(write_fd)
