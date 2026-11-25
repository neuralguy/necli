import asyncio
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.infrastructure.observability import loguru_sink
from necli.interfaces.cli.commands import command_dispatch, slash
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.ui.agent.render_store import RenderStore


def test_production_diagnostics_accept_both_level_cases(monkeypatch):
    """Uppercase legacy levels must never abort the action being diagnosed."""
    emitted = []
    for name in ("debug", "info", "warning", "error"):
        monkeypatch.setattr(
            loguru_sink,
            name,
            lambda *, event_name, _name=name, **fields: emitted.append((_name, event_name)),
        )

    sink = loguru_sink.LoguruDiagnosticSink()
    for level in ("INFO", "info", "DEBUG", "WARNING", "ERROR"):
        sink.record(level=level, event_name="command", message="ok", values={})

    assert [name for name, _ in emitted] == ["info", "info", "debug", "warning", "error"]


def test_real_slash_dispatch_with_production_diagnostics(monkeypatch):
    """The original KeyError('INFO') was before command handlers were reached."""
    emitted = []
    monkeypatch.setattr(
        loguru_sink, "info", lambda *, event_name, **fields: emitted.append(event_name)
    )
    services = SimpleNamespace(
        diagnostics=loguru_sink.LoguruDiagnosticSink(), tools=object(), integrations=object()
    )

    async def check():
        result = await slash._handle_slash(
            cmd="/new",
            model="test",
            session=SimpleNamespace(),
            skills=None,
            services=services,
            shell=None,
        )
        assert result.do_new

    asyncio.run(check())
    assert "cli.slash.invoked" in emitted


@pytest.mark.parametrize(argnames="output", argvalues=["Command output is visible", ""])
@pytest.mark.parametrize(
    argnames=("action", "expected_kinds"),
    argvalues=[
        (SlashResult(), ["user"]),
        (SlashResult(do_new=True), []),
        (SlashResult(do_compress=True), ["user", "compressed"]),
    ],
)
def test_slash_output_is_shown_once_without_entering_replay(monkeypatch, output, action, expected_kinds):
    """Show command results immediately and retain only session history transitions"""
    printed = []
    console = Console(file=StringIO(), width=80, force_terminal=False)
    shell = SimpleNamespace(
        print_block_raw=lambda *, text: printed.append(text),
        print_block=lambda *, renderable: printed.append(str(renderable)),
    )
    store = RenderStore()
    store.add_user(text="Existing question")
    state = SimpleNamespace(
        shell=shell,
        cur_model="test",
        session=SimpleNamespace(latest_compression=SimpleNamespace(summary="Context summary")),
        compressed_at=123.0,
        agent_run=SimpleNamespace(context=SimpleNamespace(skills=None)),
        frontend_services=object(),
        projection=SimpleNamespace(render_store=store),
        insights_tasks=None,
        insights_generate=None,
        settings_action=None,
        telegram_bridge=None,
    )

    async def execute(**kwargs):
        """Return the selected action with optional terminal output"""
        if output:
            console.print(output)

        return action

    async def apply(**kwargs):
        """Leave history transitions to the dispatch boundary"""
        return False

    monkeypatch.setattr(command_dispatch, "_handle_slash", execute)
    monkeypatch.setattr(command_dispatch, "handle_slash_result", apply)
    monkeypatch.setattr(command_dispatch, "_refresh_status", lambda *, state: None)
    monkeypatch.setattr(command_dispatch, "_queue_background_resume", lambda *, state: None)
    asyncio.run(command_dispatch._run_slash(state=state, text="/example", console=console))

    if output:
        assert printed == [f"{output}\n"]
    else:
        assert printed == []

    assert [item.kind for item in store.items] == expected_kinds

    if action.do_compress:
        assert store.items[-1].payload == {"timestamp": 123.0, "summary": "Context summary"}


def test_slash_handler_failure_is_reported_to_terminal(monkeypatch):
    """Users must see command errors rather than watching a silent prompt."""
    printed = []
    errors = []
    state = SimpleNamespace(
        shell=SimpleNamespace(show_notice=lambda *, renderable: printed.append(str(renderable))),
        cur_model="test",
        session=object(),
        agent_run=SimpleNamespace(context=SimpleNamespace(skills=None)),
        frontend_services=SimpleNamespace(
            settings=SimpleNamespace(
                get=lambda *, key: {"colors.error": "red"}[key]
            )
        ),
        projection=object(),
        insights_tasks=None,
        insights_generate=None,
        settings_action=None,
        telegram_bridge=None,
    )

    async def broken(**kwargs):
        raise ValueError("command failure")

    monkeypatch.setattr(command_dispatch, "_handle_slash", broken)
    monkeypatch.setattr(command_dispatch, "_diagnose", lambda **kwargs: errors.append(kwargs))
    monkeypatch.setattr(command_dispatch, "_refresh_status", lambda *, state: None)
    monkeypatch.setattr(command_dispatch, "_queue_background_resume", lambda *, state: None)
    asyncio.run(
        command_dispatch._run_slash(state=state, text="/broken", console=Console(file=StringIO()))
    )
    assert errors[0]["event_name"] == "terminal.slash_failed"
    assert any("/broken" in text and "command failure" in text for text in printed)


def test_new_chat_passes_owned_plan_state(monkeypatch):
    """Changing session cannot reset a plan without its shell and projection."""
    from necli.interfaces.cli.commands import slash_handler

    shell, projection = object(), object()
    calls = []
    monkeypatch.setattr(
        slash_handler, "reset_plan_panel", lambda **kwargs: calls.append(("reset", kwargs))
    )

    async def new_chat(*, state, delete_current):
        """Record the new chat request"""
        calls.append(("new", state, delete_current))

    monkeypatch.setattr(slash_handler, "_handle_new_chat", new_chat)
    state = SimpleNamespace(shell=shell, projection=projection)
    for delete_current in (False, True):
        result = asyncio.run(
            slash_handler.handle_slash_result(
                act=SlashResult(do_new=True, delete_current=delete_current), state=state
            )
        )
        assert result is True

    assert calls == [
        ("reset", {"shell": shell, "projection": projection}),
        ("new", state, False),
        ("reset", {"shell": shell, "projection": projection}),
        ("new", state, True),
    ]


def test_plan_command_uses_owned_projection(monkeypatch):
    """The slash /plan handler must pass the injected UI and projection."""
    from necli.interfaces.cli.commands.definitions import interactive
    from necli.interfaces.cli.commands.definitions.contracts import CommandContext

    calls = []
    shell = SimpleNamespace(
        ui=object(), show_notice=lambda *, renderable: calls.append(("notice", renderable))
    )
    projection = object()
    monkeypatch.setattr(
        interactive,
        "toggle_plan",
        lambda **kwargs: calls.append(("toggle", kwargs)) or "no active plan",
    )
    context = CommandContext(
        command_name="/plan",
        model="model",
        session=object(),
        skills=None,
        rest="",
        tool_service=object(),
        integration_service=object(),
        services=object(),
        shell=shell,
        actions={},
        projection=projection,
    )
    result = asyncio.run(interactive.plan(context=context))
    assert result == SlashResult()
    assert calls[0] == ("toggle", {"shell": shell, "projection": projection, "ui": shell.ui})
    assert len(calls) == 2
    assert calls[1][0] == "notice"
