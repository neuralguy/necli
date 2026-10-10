from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from necli.application.insights.service import generate_insights
from necli.infrastructure.persistence.insights_report import list_reports, write_report
from necli.interfaces.cli.commands.menus.insights_reports import insights_reports_interactive
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.insights.renderer import render_html
from necli.resources.prompts.insights import build_insights_prompt

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def bind_insights_reports_menu(
    *,
    report_directory: Path,
    ui: UiDependencies,
    shell: Shell,
) -> Callable[[], Awaitable[None]]:
    """Return a zero-argument settings action bound to one report directory."""

    def list_saved_reports() -> list[Path]:
        return list_reports(report_directory=report_directory)

    def delete_saved_report(path: Path) -> None:
        # Reject arbitrary and symlink-escaped paths, even if the menu is
        # accidentally supplied a stale or untrusted report listing.
        if path.name not in {report.name for report in list_saved_reports()}:
            raise ValueError("Not a saved insights report")
        if path.resolve().parent != report_directory.resolve():
            raise ValueError("Report path escapes the configured directory")
        path.unlink()

    async def open_menu() -> None:
        await insights_reports_interactive(
            list_saved_reports=list_saved_reports,
            delete_saved_report=delete_saved_report,
            ui=ui,
            shell=shell,
        )

    return open_menu


def bind_insights_generation(
    *,
    sessions,
    analyze,
    report_directory: Path,
    ui: UiDependencies,
) -> Callable[..., Awaitable[dict]]:
    """Bind persistence, reporting and model analysis at the composition boundary.

    `analyze` is the explicitly constructed application ModelHelperService.insights
    method, not a global provider lookup. The language is read at invocation time.
    """

    async def run(*, on_progress=None) -> dict:
        async def analyze_prompt(*, prompt, schema):
            return await analyze(prompt, schema)

        return await generate_insights(
            sessions=sessions,
            build_prompt=build_insights_prompt,
            analyze=analyze_prompt,
            render=partial(render_html, localize=ui.localization.t),
            write=partial(write_report, report_directory=report_directory),
            language=ui.localization.get_lang(),
            on_progress=on_progress,
        )

    return run
