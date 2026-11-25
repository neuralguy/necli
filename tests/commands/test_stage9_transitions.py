import asyncio
from types import SimpleNamespace

from necli.application.planning.service import PlanService
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.planning import Plan, PlanStep
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.persistence.plans import MarkdownPlanRepository
from necli.interfaces.cli.commands import agent_presentation, slash_handler
from necli.interfaces.cli.commands.menus import tools
from necli.interfaces.cli.commands.permission_policy import ConfigPermissionPolicy
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


def test_config_permission_policy_denies_blocked_tool_without_confirmation():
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


def test_tools_enter_toggles_without_submenu(tmp_path):
    """Toggle the selected tool in both directions without opening another menu"""
    state = {"name": "read", "description": "Read", "enabled": True}
    calls = []
    service = SimpleNamespace(
        list_tools=lambda **kwargs: [state.copy()],
        set_enabled=lambda *, name, enabled: (calls.append((name, enabled)), state.update(enabled=enabled)),
    )

    settings = UiSettingsAdapter(
        general=SimpleNamespace(get=lambda *, key, default=None: default),
        file=tmp_path / "ui.toml",
    )
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    overlays = []

    async def run_overlay(*, overlay):
        """Exercise the tools overlay without opening a submenu"""
        overlays.append(overlay)
        assert isinstance(overlay, tools.ToolsMenu)
        overlay.future = asyncio.get_running_loop().create_future()
        assert overlay.handle_key(key="enter", event=None)
        assert not overlay.future.done()
        assert overlay.handle_key(key="enter", event=None)
        assert not overlay.future.done()
        assert overlay.handle_key(key="escape", event=None)
        assert await overlay.future is None

    shell = SimpleNamespace(run_overlay=run_overlay)
    asyncio.run(tools.tools_interactive(services=SimpleNamespace(tools=service), shell=shell, ui=ui))
    assert len(overlays) == 1
    assert calls == [("read", False), ("read", True)]


def test_session_transitions_use_injected_service(monkeypatch, tmp_path):
    """Delegate session transitions to the service installed by interactive bootstrap"""
    calls = []
    plan_dir = tmp_path / "new"
    repository = MarkdownPlanRepository(directory=plan_dir)
    plan = Plan(goal="Restore", steps=[PlanStep(title="Continue")])
    repository.save(plan=plan)
    plan_service = PlanService(repository=MarkdownPlanRepository(directory=tmp_path / "old"))
    agent_run = SimpleNamespace(context=SimpleNamespace(plan_service=plan_service))
    old_session = SimpleNamespace(id="old", messages=[], working_dir="/work")
    new_session = SimpleNamespace(
        id="new",
        messages=[],
        compression_round_count=0,
        message_count=0,
    )

    async def switch_session(**kwargs):
        """Record the switch and relocate the plan service"""
        calls.append(("switch", kwargs))
        plan_service.relocate(directory=plan_dir)
        return new_session

    frontend_sessions = SimpleNamespace(
        switch_session=switch_session,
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
    monkeypatch.setattr(
        agent_presentation,
        "create_run_presenter",
        lambda *, state: SimpleNamespace(emit=lambda *, event: calls.append(("plan", event.plan))),
    )

    async def detach(*, state):
        """Record the detached agent run"""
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
        ("plan", plan),
        ("detach", agent_run),
        ("branch", {"agent_run": agent_run, "session": old_session}),
    ]
    assert plan_service.plan == plan


async def _resolved(value):
    """Return a value through an awaitable"""
    return value
