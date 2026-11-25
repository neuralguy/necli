import asyncio
from types import SimpleNamespace

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands import slash_handler
from necli.interfaces.cli.commands.permission_policy import ConfigPermissionPolicy


def test_config_permission_policy_uses_application_policy(monkeypatch):
    permissions = SimpleNamespace(get_decision=lambda *, tool: "deny")
    confirmation = SimpleNamespace(
        decide=lambda **kwargs: (_ for _ in ()).throw(AssertionError("unexpected confirmation"))
    )
    request = PermissionRequest(
        risk=RiskAssessment(level="unknown"),
        operation="example",
        parameters={},
    )

    result = asyncio.run(
        ConfigPermissionPolicy(permissions=permissions, confirmation=confirmation).decide(
            request=request
        )
    )

    assert result.allowed is False
    assert (
        result.reason
        == "Tool 'example' is blocked by permission settings (deny). Manage via: /permissions"
    )


def test_tools_menu_uses_injected_tool_service(monkeypatch):
    from necli.interfaces.cli.commands.menus import tools

    service = SimpleNamespace(list_tools=lambda: [])
    captured = []

    async def card_menu(**kwargs):
        captured.append(kwargs)
        return None

    monkeypatch.setattr(tools, "card_menu", card_menu)
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kwargs: key))
    asyncio.run(
        tools.tools_interactive(services=SimpleNamespace(tools=service), shell=object(), ui=ui)
    )

    assert captured and captured[0]["items"] == []


def test_tools_enter_toggles_without_submenu(monkeypatch):
    """Toggle the selected tool in both directions without opening another menu"""
    from necli.interfaces.cli.commands.menus import tools

    state = {"name": "read", "description": "Read", "enabled": True}
    calls = []
    choices = iter([0, 0, None])
    service = SimpleNamespace(
        list_tools=lambda: [state.copy()],
        set_enabled=lambda *, name, enabled: (calls.append((name, enabled)), state.update(enabled=enabled)),
    )

    async def card_menu(**kwargs):
        """Select the tool twice and then exit"""
        assert kwargs["title"] == "tools.title"
        return next(choices)

    monkeypatch.setattr(tools, "card_menu", card_menu)
    ui = SimpleNamespace(
        localization=SimpleNamespace(t=lambda *, key, **kwargs: key),
        settings=SimpleNamespace(get=lambda *, key: " · "),
    )
    asyncio.run(tools.tools_interactive(services=SimpleNamespace(tools=service), shell=object(), ui=ui))
    assert calls == [("read", False), ("read", True)]


def test_session_transitions_use_injected_service(monkeypatch):
    """Delegate session transitions to the service installed by interactive bootstrap"""
    calls = []
    agent_run = object()
    old_session = SimpleNamespace(id="old", messages=[], working_dir="/work")
    new_session = SimpleNamespace(
        id="new",
        messages=[],
        compression_round_count=0,
        message_count=0,
    )
    frontend_sessions = SimpleNamespace(
        switch_session=lambda **kwargs: calls.append(("switch", kwargs)) or _resolved(new_session),
        branch=lambda **kwargs: calls.append(("branch", kwargs)) or _resolved(new_session),
    )
    state = SimpleNamespace(
        shell=None,
        session=old_session,
        agent_run=agent_run,
        frontend_sessions=frontend_sessions,
        frontend_services=SimpleNamespace(diagnostics=SimpleNamespace(record=lambda **kw: None)),
        projection=SimpleNamespace(render_store=SimpleNamespace(clear=lambda: None)),
        save_session=lambda: None,
        mentor_pending_messages=[],
        mentor_session=None,
    )
    monkeypatch.setattr(
        "necli.bootstrap.frontend.create_frontend_runtime",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError()),
    )
    monkeypatch.setattr(slash_handler, "clear_terminal", lambda: None)
    monkeypatch.setattr(slash_handler, "print_session_history", lambda **kwargs: None)
    monkeypatch.setattr(slash_handler, "_title", lambda state: None)

    async def detach(*, state):
        calls.append(("detach", state.agent_run))

    monkeypatch.setattr(slash_handler, "_detach_previous_session_background", detach)

    asyncio.run(
        slash_handler._handle_switch_session(
            act=SimpleNamespace(switch_session="target"), state=state
        )
    )
    state.session = old_session
    asyncio.run(slash_handler._handle_branch(state=state))

    assert calls == [
        ("detach", agent_run),
        ("switch", {"agent_run": agent_run, "session_id": "target"}),
        ("detach", agent_run),
        ("branch", {"agent_run": agent_run, "session": old_session}),
    ]


async def _resolved(value):
    return value
