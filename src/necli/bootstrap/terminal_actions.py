from __future__ import annotations

from pathlib import Path

from necli.bootstrap.insights import bind_insights_generation, bind_insights_reports_menu
from necli.bootstrap.settings_menu import bind_settings_menu
from necli.interfaces.cli.ui.notifications import DesktopNotifications


def bind_terminal_actions(*, state, shell, user_prompts, report_directory: Path) -> None:
    """Supply the slash/settings callbacks after Shell and the run are constructed."""
    if state.permissions is None:
        raise RuntimeError("Terminal settings require explicitly composed permissions")

    ui = shell.ui
    runtime = state.agent_run.runtime
    notifications = DesktopNotifications(
        settings=ui.settings, localization=ui.localization,
        background=runtime.background, diagnostics=runtime.diagnostics,
    )
    state.notifications = notifications
    open_insights = bind_insights_reports_menu(
        report_directory=report_directory, ui=ui, shell=shell,
    )
    state.settings_action = bind_settings_menu(
        services=state.frontend_services, ui=ui, shell=shell,
        user_prompts=user_prompts,
        notifications=notifications,
        open_insights=open_insights,
    )
    if state.insights_analyze is not None:
        state.insights_generate = bind_insights_generation(
            sessions=state.frontend_services.sessions,
            analyze=state.insights_analyze, report_directory=report_directory, ui=ui,
        )
