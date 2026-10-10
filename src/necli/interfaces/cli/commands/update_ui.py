from __future__ import annotations

import asyncio
from traceback import format_exception
from typing import TYPE_CHECKING

from necli.core.models.update import UpdateInfo
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.update import UpdateService
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import select_menu

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def offer_update(
    info: UpdateInfo, *, updates: UpdateService, shell: Shell, ui: UiDependencies
) -> None:
    """Present and handle the update choices"""
    for line in info.commits:
        shell.print_static(renderable=f"  · {line}")

    choice = await select_menu(
        items=[
            {"label": ui.localization.t(key="update.apply")},
            {"label": ui.localization.t(key="update.skip")},
            {"label": ui.localization.t(key="update.skip_next")},
        ],
        title=ui.localization.t(key="update.available", short=info.remote_sha[:7]),
        shell=shell,
        ui=ui,
    )
    if choice is None or choice == 1:
        return

    if choice == 2:
        updates.mark_skipped_until_next(remote_sha=info.remote_sha)
        return

    ok, detail = await asyncio.to_thread(updates.apply_update, branch=info.branch)
    if ok and not detail:
        shell.print_static(
            renderable=ui.localization.t(key="update.updated", short=info.remote_sha[:7])
        )
        return

    if ok and detail == "sync_failed":
        shell.print_static(renderable=ui.localization.t(key="update.sync_failed"))
        return

    if detail == "dirty":
        shell.print_static(renderable=ui.localization.t(key="update.dirty"))
        return

    shell.print_static(renderable=ui.localization.t(key="update.failed", error=detail))


async def startup_check(
    fetch_task: asyncio.Task[UpdateInfo] | None = None,
    *,
    shell: Shell,
    ui: UiDependencies,
    diagnostics: DiagnosticSink,
    updates: UpdateService,
) -> None:
    """Wait briefly for a background check and offer its result"""
    try:
        if fetch_task is None:
            info = await asyncio.to_thread(updates.check)
        else:
            info = await asyncio.wait_for(
                fut=asyncio.shield(arg=fetch_task),
                timeout=5,
            )
    except TimeoutError:
        return
    except Exception as error:
        diagnostics.record(
            level="warning",
            event_name="cli.update.check_failed",
            message="Update check failed",
            values={
                "error": str(error),
                "error_type": type(error).__name__,
                "traceback": "".join(format_exception(error)),
            },
        )
        return

    if not updates.should_prompt(info=info):
        return

    try:
        await offer_update(info=info, updates=updates, shell=shell, ui=ui)
    except Exception as error:
        diagnostics.record(
            level="warning",
            event_name="cli.update.offer_failed",
            message="Update offer failed",
            values={
                "error": str(error),
                "error_type": type(error).__name__,
                "traceback": "".join(format_exception(error)),
            },
        )
