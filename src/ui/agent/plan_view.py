"""Maintain the live plan panel shown in the shell dynamic zone

Constants:
    _PLAN_ZONE - Identifies the shell dynamic zone occupied by the live plan panel

Objects:
    _PANEL - Stores the single live plan panel shared by plan event handlers and commands

Classes:
    PlanPanel - Stores the active plan and controls its live shell rendering
        __init__ - Initializes empty live-plan state
        update - Replaces the active plan and updates or finalizes its live rendering
        _print_final - Moves one completed plan from the dynamic zone into static scrollback
        toggle - Toggles compact and expanded plan rendering and returns the localized status
        reset - Clears active plan state and removes the dynamic zone
        render - Builds the current compact or expanded plan renderable

Functions:
    _shell - Returns the active shell unless the current agent context suppresses terminal output
    handle_plan_update - Routes one plan update through the live panel when available
    toggle_plan - Toggles the live plan panel between compact and expanded views
    reset_plan_panel - Clears the live plan panel when session context changes
"""

from __future__ import annotations

from agent.context import get_current_context
from agent.planner import render_plan_panel
from config.i18n import t as tr
from ui.agent.tool_view import show_plan_update
from ui.shell import get_shell

_PLAN_ZONE = "plan"


def _shell():
    """Return the active shell unless the current agent context suppresses terminal output"""
    ctx = get_current_context()

    if ctx is not None and getattr(ctx, "silent_console", False):
        return None

    return get_shell()


class PlanPanel:
    """Store the active plan and control its live shell rendering"""

    def __init__(self) -> None:
        """Initialize empty live-plan state"""
        self._plan = None
        self._expanded = False
        self._final_printed = False

    def update(self, plan) -> bool:
        """Replace the active plan and update or finalize its live rendering"""
        shell = _shell()

        if shell is None or plan is None or not getattr(plan, "steps", None):
            return False

        self._plan = plan

        if plan.is_complete:
            self._print_final(shell=shell)
            return True

        self._final_printed = False
        shell.set_dynamic(key=_PLAN_ZONE, renderable=self.render)
        shell.invalidate()
        return True

    def _print_final(self, shell) -> None:
        """Move one completed plan from the dynamic zone into static scrollback"""
        if self._final_printed:
            return

        self._final_printed = True
        shell.clear_dynamic(key=_PLAN_ZONE)
        show_plan_update(plan=self._plan)

    def toggle(self) -> str:
        """Toggle compact and expanded plan rendering and return the localized status"""
        if self._plan is None or not self._plan.steps:
            return tr(key="plan.none")

        if self._plan.is_complete:
            return tr(key="plan.completed")

        self._expanded = not self._expanded
        shell = _shell()

        if shell is not None:
            shell.set_dynamic(key=_PLAN_ZONE, renderable=self.render)
            shell.invalidate()

        if self._expanded:
            return tr(key="plan.expanded")

        return tr(key="plan.collapsed")

    def reset(self) -> None:
        """Clear active plan state and remove the dynamic zone"""
        self._plan = None
        self._expanded = False
        self._final_printed = False
        shell = _shell()

        if shell is not None:
            shell.clear_dynamic(key=_PLAN_ZONE)
            shell.invalidate()

    def render(self):
        """Build the current compact or expanded plan renderable"""
        plan = self._plan

        if plan is None or not plan.steps:
            return ""

        if self._expanded:
            return render_plan_panel(plan=plan, full=True, hint="/plan")

        return render_plan_panel(
            plan=plan,
            full=False,
            focus_index=plan.current_step_index,
            collapsed=True,
            hint="/plan",
        )


_PANEL = PlanPanel()


def handle_plan_update(plan) -> bool:
    """Route one plan update through the live panel when available"""
    return _PANEL.update(plan=plan)


def toggle_plan() -> str:
    """Toggle the live plan panel between compact and expanded views"""
    return _PANEL.toggle()


def reset_plan_panel() -> None:
    """Clear the live plan panel when session context changes"""
    _PANEL.reset()
