"""Run the insights report in the background while keeping the terminal responsive

Objects:
    _background_tasks: Tracks active report tasks for orderly shutdown

Functions:
    _print_result: Prints one completed or failed report message to static terminal output
    _generate: Runs one insights report and updates its task indicator
    insights_interactive: Starts a report task and immediately returns control to the terminal
    insights_reports_interactive: Edits or deletes persisted insights reports
    stop_background_insights_tasks: Cancels unfinished report tasks during interactive shutdown
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from rich.markup import escape

from commands.menus._editor import open_in_editor
from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from config.logger import logger
from config.themes import t
from insights.report import list_reports
from insights.service import generate_insights
from ui.shell import ensure_static_blank, print_static
from ui.task_indicator import TaskIndicator

_background_tasks: set[asyncio.Task] = set()


def _print_result(message: str, *, error: bool = False) -> None:
    """Print one completed or failed report message to static terminal output"""

    if error:
        role = "error"
    else:
        role = "success"

    ensure_static_blank()
    print_static(renderable=f"[{t(role=role)}]{escape(message)}[/{t(role=role)}]")
    ensure_static_blank()


async def _generate() -> None:
    """Run one insights report and update its task indicator"""

    def _stage_label(stage: str) -> str:
        """Map one service progress stage to its localized label"""

        if stage == "sessions":
            return tr(key="insights.stage_sessions")

        if stage == "metrics":
            return tr(key="insights.stage_metrics")

        if stage == "model":
            return tr(key="insights.stage_model")

        if stage == "render":
            return tr(key="insights.stage_render")

        return stage

    indicator = TaskIndicator(key="insights", title="/insights")
    indicator.start()

    try:
        result = await generate_insights(
            on_progress=lambda stage: indicator.update(_stage_label(stage))
        )
    except asyncio.CancelledError:
        raise
    except RuntimeError as exc:
        if "no sessions" in str(exc):
            _print_result(message=tr(key="insights.no_sessions"), error=True)
            return

        logger.warning(f"insights failed: {exc}")
        _print_result(
            message=tr(key="insights.failed", err=str(exc)),
            error=True,
        )
        return
    except Exception as exc:
        logger.opt(exception=True).warning(f"insights failed: {exc}")
        _print_result(
            message=tr(key="insights.failed", err=str(exc)),
            error=True,
        )
        return
    finally:
        indicator.finish()

    report_path = Path(result["report_path"])
    _print_result(message=tr(key="insights.done", path=str(report_path)))


async def insights_interactive() -> None:
    """Start a report task and immediately return control to the terminal"""
    task = asyncio.create_task(coro=_generate(), name="insights")
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def insights_reports_interactive() -> None:
    """Edit or delete persisted insights reports"""

    while True:
        reports = list_reports()
        items = [
            {
                "label": report.name,
                "hint": tr(key="insights.reports.file_hint", path=str(report)),
            }
            for report in reports
        ]
        choice = await card_menu(
            items=items,
            title=tr(key="insights.reports.title"),
            facts=[facts_line(tr(key="insights.reports.count"), str(len(reports)))],
        )

        if choice is None:
            return

        report = reports[choice]
        action = await card_menu(
            items=[
                {
                    "label": tr(key="insights.reports.edit"),
                    "hint": tr(key="insights.reports.edit_hint"),
                    "action": True,
                },
                {
                    "label": tr(key="insights.reports.delete"),
                    "hint": tr(key="insights.reports.delete_hint"),
                    "action": True,
                },
            ],
            title=report.name,
            facts=[facts_line(str(report))],
            expand=True,
        )

        if action == 0:
            await open_in_editor(path=str(report))
        elif action == 1 and await confirm_delete(
            question=tr(key="insights.reports.delete_q", name=report.name)
        ):
            report.unlink()


async def stop_background_insights_tasks() -> None:
    """Cancel unfinished report tasks during interactive shutdown"""
    tasks = set(_background_tasks)
    _background_tasks.clear()

    for task in tasks:
        task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)