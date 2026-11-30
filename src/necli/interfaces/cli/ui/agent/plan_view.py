from __future__ import annotations

import asyncio

from rich.console import Console, Group
from rich.text import Text

from necli.core.models.planning import Plan, StepStatus, plan_to_snapshot
from necli.interfaces.cli.ui.agent.projection_context import CliAgentProjection
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.text_layout import clip_visible


def render_plan_panel(plan: Plan, *, focus_index: int | None = None, full: bool = True, collapsed: bool = False, hint: str = "Ctrl+O", ui) -> Group:
    """Render the CLI projection of a neutral plan"""
    indices = list(range(len(plan.steps)))

    if not full and plan.steps:
        if focus_index is None:
            focus_index = plan.current_step_index

        if focus_index is None:
            focus_index = 0

        focus_index = max(0, min(focus_index, len(plan.steps) - 1))

        if collapsed:
            indices = list(range(focus_index, min(len(plan.steps), focus_index + 2)))
        else:
            indices = list(range(max(0, focus_index - 1), min(len(plan.steps), focus_index + 2)))

    symbols = ui.settings.get(key="symbols")
    status_styles = {
        StepStatus.PENDING: (symbols["plan_pending"], ui.settings.get(key="styles.secondary")),
        StepStatus.IN_PROGRESS: (symbols["plan_active"], f"{ui.settings.get(key='styles.strong')} {t(role='info', settings=ui.settings)}"),
        StepStatus.DONE: (symbols["plan_done"], t(role="success", settings=ui.settings)),
        StepStatus.SKIPPED: (symbols["plan_skipped"], f"{ui.settings.get(key='styles.secondary')} {t(role='warning', settings=ui.settings)}"),
    }
    lines = Text()

    for position, index in enumerate(indices):
        step = plan.steps[index]
        icon, style = status_styles[step.status]
        lines.append(text=" " * ui.settings.get(key="spacing.plan_indent"))
        lines.append(text=f"{index + 1}. ", style=style)
        lines.append(text=f"{icon} ", style=style)

        if step.status == StepStatus.SKIPPED:
            style = f"{style} {ui.settings.get(key='styles.plan_skipped')}"

        lines.append(text=step.title, style=style)

        if position < len(indices) - 1:
            lines.append(text="\n")

    title = f"{ui.settings.get(key='tools.plan.emoji')} Plan [{plan.progress_str}]"
    border_style = t(role="info", settings=ui.settings)

    if plan.is_complete:
        title = f"{title} {symbols['done']}"
        border_style = t(role="success", settings=ui.settings)
    elif plan.current_step is None:
        border_style = f"{ui.settings.get(key='styles.secondary')} {border_style}"

    header = Text()
    header.append(text=title, style=f"{ui.settings.get(key='styles.strong')} {border_style}")
    subtitle = plan.goal.replace("\n", " ").strip()

    subtitle = clip_visible(s=subtitle, width=ui.settings.get(key="limits.plan_goal_width"), tail=symbols["ellipsis"])

    if subtitle:
        header.append(text=f"  {subtitle}", style=ui.settings.get(key="styles.secondary"))

    header.append(text=f"  {hint}", style=ui.settings.get(key="styles.secondary"))
    return Group(header, lines)


_PLAN_ZONE = "plan"
console = Console()


def print_static(*, shell: Shell | None, projection: CliAgentProjection, renderable) -> None:
    """Write one renderable through the shell or projection capture"""
    if projection.static_capture is not None:
        projection.static_capture.print(renderable)
        return

    if shell is None:
        console.print(renderable)
        return

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(getattr(shell, "app", None), "loop", None)

        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(shell.print_static, renderable)
            return

    shell.print_static(renderable=renderable)


def print_block(*, shell: Shell | None, projection: CliAgentProjection, renderable) -> None:
    """Write one top-level render block with consistent vertical spacing"""
    if projection.static_capture is None and shell is not None and not shell.static_tail_blank():
        renderable = Group(Text(""), renderable)
    elif projection.static_capture is None and shell is None and projection.console_printed_any:
        renderable = Group(Text(""), renderable)

    projection.console_printed_any = True
    print_static(shell=shell, projection=projection, renderable=renderable)


def render_store_for_output(*, projection: CliAgentProjection):
    """Return the render store owned by a projection"""
    if projection.replay_active:
        return None

    return projection.render_store


def show_plan_update(*, plan: Plan | None, action: str = "", focus_index: int | None = None, shell: Shell | None, projection: CliAgentProjection, ui) -> None:
    """Render and store one plan update"""
    if plan is None or not plan.steps:
        return

    if focus_index is None:
        focus_index = plan.current_step_index

    if focus_index is None:
        focus_index = 0

    print_block(shell=shell, projection=projection, renderable=render_plan_panel(plan=plan, focus_index=focus_index, ui=ui))
    store = render_store_for_output(projection=projection)

    if store is not None:
        store.add_plan(plan_snapshot=plan_to_snapshot(plan=plan), action=action, focus_index=focus_index)




class PlanPanel:
    """Store the active plan and control its live shell rendering"""

    def __init__(self) -> None:
        """Initialize empty live-plan state"""
        self._plan = None
        self._expanded = False
        self._final_printed = False
        self._ui = None

    def update(self, *, plan, shell: Shell | None, projection: CliAgentProjection, ui) -> bool:
        """Replace the active plan and update or finalize its live rendering"""

        if plan is None or not getattr(plan, "steps", None):
            return False

        projection.plan_panel = self

        if shell is None:
            return False

        self._plan = plan
        self._ui = ui
        projection.plan_panel = self

        if plan.is_complete:
            self._print_final(shell=shell, projection=projection, ui=ui)
            return True

        self._final_printed = False
        shell.set_dynamic(key=_PLAN_ZONE, renderable=self.render)
        shell.invalidate()
        return True

    def _print_final(self, *, shell: Shell, projection: CliAgentProjection, ui) -> None:
        """Move one completed plan from the dynamic zone into static scrollback"""
        if self._final_printed:
            return

        self._final_printed = True
        shell.clear_dynamic(key=_PLAN_ZONE)
        show_plan_update(plan=self._plan, shell=shell, projection=projection, ui=ui)

    def toggle(self, *, shell: Shell | None) -> str:
        """Toggle compact and expanded plan rendering and return the localized status"""
        if self._plan is None or not self._plan.steps:
            return tr(key="plan.none")

        if self._plan.is_complete:
            return tr(key="plan.completed")

        self._expanded = not self._expanded
        if shell is not None:
            shell.set_dynamic(key=_PLAN_ZONE, renderable=self.render)
            shell.invalidate()

        if self._expanded:
            return tr(key="plan.expanded")

        return tr(key="plan.collapsed")

    def reset(self, *, shell: Shell | None) -> None:
        """Clear active plan state and remove the dynamic zone"""
        self._plan = None
        self._expanded = False
        self._final_printed = False
        if shell is not None:
            shell.clear_dynamic(key=_PLAN_ZONE)
            shell.invalidate()

    def render(self):
        """Build the current compact or expanded plan renderable"""
        plan = self._plan

        if plan is None or not plan.steps:
            return ""

        ui = self._ui

        if self._expanded:
            return render_plan_panel(plan=plan, full=True, hint="/plan", ui=ui)

        return render_plan_panel(
            plan=plan,
            full=False,
            focus_index=plan.current_step_index,
            collapsed=True,
            hint="/plan",
            ui=ui,
        )


def handle_plan_update(*, plan, action: str = "", focus_index: int | None = None, shell: Shell | None, projection: CliAgentProjection, ui) -> bool:
    """Route one plan update through the live panel when available"""
    if projection.plan_panel is None:
        projection.plan_panel = PlanPanel()

    return projection.plan_panel.update(plan=plan, shell=shell, projection=projection, ui=ui)


def toggle_plan(*, shell: Shell | None, projection: CliAgentProjection, ui) -> str:
    """Toggle the live plan panel between compact and expanded views"""
    if projection.plan_panel is None:
        projection.plan_panel = PlanPanel()

    return projection.plan_panel.toggle(shell=shell)


def reset_plan_panel(*, shell: Shell | None, projection: CliAgentProjection) -> None:
    """Clear the live plan panel when session context changes"""
    if projection.plan_panel is not None:
        projection.plan_panel.reset(shell=shell)
