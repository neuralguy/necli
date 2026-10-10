from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from necli.interfaces.cli.commands.menus._editor import open_in_editor
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def insights_reports_interactive(
    *,
    list_saved_reports: Callable[[], Sequence[Path]],
    delete_saved_report: Callable[[Path], None],
    ui: UiDependencies,
    shell: Shell,
) -> None:
    """List, edit and delete saved reports using run-local UI and storage."""
    localize = ui.localization.t
    while True:
        reports = list(list_saved_reports())
        items = [
            {
                "label": report.name,
                "hint": localize(key="insights.reports.file_hint", path=str(report)),
            }
            for report in reports
        ]
        choice = await card_menu(
            items=items,
            title=localize(key="insights.reports.title"),
            facts=[facts_line(localize(key="insights.reports.count"), str(len(reports)))],
            shell=shell,
            ui=ui,
        )
        if choice is None:
            return
        if not 0 <= choice < len(reports):
            continue
        report = reports[choice]
        action = await card_menu(
            items=[
                {
                    "label": localize(key="insights.reports.edit"),
                    "hint": localize(key="insights.reports.edit_hint"),
                    "action": True,
                },
                {
                    "label": localize(key="insights.reports.delete"),
                    "hint": localize(key="insights.reports.delete_hint"),
                    "action": True,
                },
            ],
            title=report.name,
            facts=[facts_line(str(report))],
            expand=True,
            shell=shell,
            ui=ui,
        )
        if action == 0:
            await open_in_editor(path=str(report))
        elif action == 1 and await confirm_delete(
            question=localize(key="insights.reports.delete_q", name=report.name),
            shell=shell,
            ui=ui,
        ):
            delete_saved_report(report)
