import json
import sys
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.application.agent.context import AgentContext
from necli.application.conversation import ApiSession
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.planning.service import PlanCommand
from necli.bootstrap.planning import create_plan_service
from necli.bootstrap.session import create_session_service
from necli.core.models.planning import Plan, StepStatus
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.interfaces.cli.commands.agent_presentation import create_run_presenter, restore_session_plan
from necli.interfaces.cli.ui.agent import plan_view, tool_view
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.replay import replay
from necli.interfaces.cli.ui.agent.tool_view import _render_dependencies
from necli.interfaces.cli.ui.overlays import strip_ansi
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


class ImmediateShell(ShellOutputMixin):
    """Exercise real shell output operations with immediate terminal writes"""

    def __init__(self):
        """Initialize dynamic zones and the visible terminal console"""
        self._dynamic_zone_cache = {}
        self._dynamic = {}
        self._dynamic_order = []
        self._dynamic_version = 0
        self._static_tail_blank = False
        self.overlay = None
        self.invalidations = 0
        self.term = Console(width=100, force_terminal=True)
        self.bridge = SimpleNamespace(color_system="standard")

    def invalidate(self):
        """Count requests to redraw the live zones"""
        self.invalidations += 1

    def _emit_static(self, write):
        """Execute the real shell terminal write immediately"""
        write()


@pytest.mark.asyncio
async def test_compression_restores_live_plan_zone(tmp_path):
    """Restore a lost live plan zone after committing compressed model history"""
    storage = create_session_service(
        root=tmp_path / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter(),
    )
    session = storage.create(working_dir=str(object=tmp_path))
    session.add_user_message(content="task")
    service = create_plan_service(directory=storage.location(session=session, create=True))
    service.apply(command=PlanCommand(action="create", data={
        "goal": "Preserve panel", "steps": [
            {"title": "Investigate"}, {"title": "Implement"}, {"title": "Verify"},
        ],
    }))
    shell = ImmediateShell()
    shell.ui = _render_dependencies()[0]
    projection = CliAgentProjection()
    api = ApiSession(provider_id="test", model_id="model", gateway=SimpleNamespace())
    run = SimpleNamespace(
        context=AgentContext(plan_service=service),
        conversation=SimpleNamespace(session=api, reset=api.messages.clear),
        runtime=SimpleNamespace(background=None),
    )
    state = SimpleNamespace(agent_run=run, shell=shell, projection=projection, frontend_services=object())
    run.context.event_handler = create_run_presenter(state=state)
    await FrontendSessionService(session_service=storage).compress(
        agent_run=run, session=session, compressed_text="summary",
    )
    assert "plan" in shell._dynamic
    assert projection.plan_panel._plan is service.plan
    assert projection.plan_panel.render() is not None
    assert service.plan.current_step_index == 0


def test_completed_plan_prints_and_replays_once(monkeypatch, tmp_path, capsys):
    """Print a completed live plan once and replay its reloaded store visibly"""
    shell = ImmediateShell()
    ui = _render_dependencies()[0]
    panel = plan_view.PlanPanel()
    projection = CliAgentProjection()
    plan = Plan(goal="completion-runtime-marker")
    plan.set_steps(steps=[{"title": "first"}, {"title": "second"}, {"title": "third"}])
    plan.ensure_progress()

    with use_cli_projection(projection=projection):
        assert panel.update(plan=plan, shell=shell, projection=projection, ui=ui)
        assert "plan" in shell._dynamic

        for index in range(plan.total):
            plan.update_step(index=index, status=StepStatus.DONE)

        assert panel.update(plan=plan, shell=shell, projection=projection, ui=ui)
        assert panel.update(plan=plan, shell=shell, projection=projection, ui=ui)

    live = strip_ansi(s=capsys.readouterr().out)
    assert live.count("completion-runtime-marker") == 1
    assert "first" in live and "second" in live and "third" in live
    assert "plan" not in shell._dynamic
    assert "plan" not in shell._dynamic_order
    assert shell.invalidations > 0
    assert len(projection.render_store.items) == 1
    item = projection.render_store.items[0]
    assert item.kind == "plan"
    assert item.payload["focus_index"] == 0
    assert "action" not in item.payload
    path = tmp_path / "render-store.json"
    path.write_text(data=json.dumps(obj=projection.render_store.to_dict()), encoding="utf-8")
    restored = RenderStore.from_dict(d=json.loads(s=path.read_text(encoding="utf-8")))
    replayed = []
    monkeypatch.setattr(
        target=sys,
        name="__stdout__",
        value=SimpleNamespace(write=replayed.append, flush=lambda: None),
    )

    with use_cli_projection(projection=projection):
        replay(store=restored, expand=True)

    replay_output = strip_ansi(s="".join(replayed))
    assert replay_output.count("completion-runtime-marker") == 1
    assert "first" in replay_output and "second" in replay_output and "third" in replay_output
    assert len(projection.render_store.items) == 1


def test_restore_session_plan_loads_persisted_panel_and_switches_sessions(tmp_path):
    """Restore persisted progress into real dynamic shell zones before any agent turn"""
    shell = ImmediateShell()
    shell.ui = _render_dependencies()[0]
    projection = CliAgentProjection()
    first_directory = tmp_path / "first"
    service = create_plan_service(directory=first_directory)
    plan = Plan(goal="restored-plan-marker")
    plan.set_steps(steps=[{"title": "first"}, {"title": "second"}])
    plan.ensure_progress()
    plan.update_step(index=0, status=StepStatus.DONE)
    service.repository.save(plan=plan)
    state = SimpleNamespace(
        agent_run=SimpleNamespace(
            context=SimpleNamespace(plan_service=service),
            runtime=SimpleNamespace(background=None),
        ),
        frontend_services=SimpleNamespace(),
        shell=shell,
        projection=projection,
    )

    with use_cli_projection(projection=projection):
        restore_session_plan(state=state)

    assert service.plan is not None
    assert service.plan.current_step_index == 1
    assert "plan" in shell._dynamic

    with shell.term.capture() as output:
        shell.term.print(shell._dynamic["plan"]())

    assert "restored-plan-marker" in output.get()
    assert "second" in output.get()
    assert not projection.render_store.items
    projection.plan_panel.reset(shell=shell)
    service.relocate(directory=tmp_path / "empty")

    with use_cli_projection(projection=projection):
        restore_session_plan(state=state)

    assert service.plan is None
    assert "plan" not in shell._dynamic
    service.relocate(directory=first_directory)

    with use_cli_projection(projection=projection):
        restore_session_plan(state=state)

    assert "plan" in shell._dynamic
    assert service.plan.current_step_index == 1


@pytest.mark.parametrize("completed", [False, True])
def test_restore_session_plan_without_active_steps(tmp_path, completed):
    """Keep absent and completed persisted plans out of the live terminal panel"""
    service = create_plan_service(directory=tmp_path)

    if completed:
        plan = Plan(goal="completed")
        plan.set_steps(steps=[{"title": "finished", "status": "done"}])
        service.repository.save(plan=plan)

    projection = CliAgentProjection()
    state = SimpleNamespace(
        agent_run=SimpleNamespace(context=SimpleNamespace(plan_service=service)),
        projection=projection,
    )
    restore_session_plan(state=state)
    assert projection.plan_panel is None


def test_static_plan_replay_does_not_store(capsys):
    """Use the shared static plan operation without storing during replay"""
    projection = CliAgentProjection()
    plan = Plan(goal="static-runtime-marker")
    plan.set_steps(steps=[{"title": "first"}, {"title": "second"}, {"title": "third"}])
    with use_cli_projection(projection=projection):
        tool_view.set_static_capture(target=Console(width=100))
        tool_view.set_replay_active(active=True)
        try:
            tool_view.show_plan_update(plan=plan)
        finally:
            tool_view.set_replay_active(active=False)
            tool_view.set_static_capture(target=None)

    assert "static-runtime-marker" in capsys.readouterr().out
    assert not projection.render_store.items
