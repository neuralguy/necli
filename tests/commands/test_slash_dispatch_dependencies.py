import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.definitions import interactive, session
from necli.interfaces.cli.commands.definitions.contracts import SlashResult


@pytest.mark.parametrize(
    "command, target, injected",
    [
        ("agents", "agents_interactive", "presets"),
        ("permissions", "permissions_interactive", "permissions"),
        ("tools", "tools_interactive", "tools"),
    ],
)
def test_slash_menu_receives_owned_runtime_dependencies(monkeypatch, command, target, injected):
    calls = []
    shell = SimpleNamespace(ui=object())
    services = SimpleNamespace(presets=object(), permissions=object(), tools=object())

    async def menu(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(interactive, target, menu)
    result = asyncio.run(
        getattr(interactive, command)(SimpleNamespace(shell=shell, services=services))
    )
    assert isinstance(result, SlashResult)
    assert len(calls) == 1
    assert calls[0]["shell"] is shell
    assert calls[0]["ui"] is shell.ui
    assert (
        calls[0]["services"] is services
        if injected != "presets"
        else calls[0]["service"] is services.presets
    )
    if injected == "permissions":
        assert calls[0]["permissions"] is services.permissions


def test_sessions_menu_receives_pinned_store(monkeypatch):
    captured = []
    shell = SimpleNamespace(ui=object())
    pinned = object()
    item = {"id": "other", "title": "Other", "updated_at": 0}

    async def pick(**kwargs):
        captured.append(kwargs)
        return 0

    monkeypatch.setattr(session, "select_session_menu", pick)
    context = SimpleNamespace(
        shell=shell,
        services=SimpleNamespace(
            sessions=SimpleNamespace(list_sessions=lambda **kw: [item], load=lambda **kw: SimpleNamespace(messages=[], total_tokens=0, subagent_input_tokens=0, subagent_output_tokens=0)), pinned=pinned
        ),
        session=SimpleNamespace(id="current", working_dir="/work"),
    )
    result = asyncio.run(session.sessions(context))
    assert result.switch_session == "other"
    assert captured[0]["working_dir"] == "/work"
    assert captured[0]["pinned"] is pinned
    assert captured[0]["shell"] is shell
    assert captured[0]["ui"] is shell.ui
