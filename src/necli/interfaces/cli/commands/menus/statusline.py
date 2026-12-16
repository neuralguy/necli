from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.formatting import format_tokens, progress_bar
from necli.interfaces.shared.formatting import format_cost

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def build_status_preview(*, ui: UiDependencies) -> str:
    """Show every enabled section using fictional data without width-based omission"""
    settings = ui.settings

    if not settings.get(key="statusline.enabled"):
        return ""

    separator = settings.get(key="symbols.separator")
    sections = {
        "provider": "demo-provider",
        "model": "demo-model",
        "balance": "42.5$",
        "messages": "🗩 12",
        "main_usage": (
            f"main {settings.get(key='symbols.cache_tokens')}{format_tokens(n=24000)} "
            f"{settings.get(key='symbols.input_tokens')}{format_tokens(n=8000)} "
            f"{settings.get(key='symbols.output_tokens')}{format_tokens(n=3000)} "
            f"{settings.get(key='symbols.estimate')}{format_cost(cost=0.15)}"
        ),
        "subagent_usage": (
            f"sub {settings.get(key='symbols.cache_tokens')}{format_tokens(n=6000)} "
            f"{settings.get(key='symbols.input_tokens')}{format_tokens(n=2000)} "
            f"{settings.get(key='symbols.output_tokens')}{format_tokens(n=1000)} "
            f"{settings.get(key='symbols.estimate')}{format_cost(cost=0.04)}"
        ),
        "context": f"{progress_bar(current=32000, total=128000)} {format_tokens(n=32000)}/{format_tokens(n=128000)}",
        "git": "demo-branch +10 ~3 -2",
        "queue": ui.localization.t(key="queue.waiting", n=2),
    }
    parts = []

    for group in (
        ("provider", "model", "balance"),
        ("messages", "main_usage", "subagent_usage", "context"),
        ("git",), ("queue",),
    ):
        values = [sections[name] for name in group if settings.get(key=f"statusline.{name}")]

        if values:
            parts.append(f"[{separator.join(values)}]")

    return separator.join(parts)


async def statusline_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Toggle persisted elements while previewing fictional status data"""
    entries = list(services.settings.get(key="statusline"))
    cursor = 0

    while True:
        items = []

        for name in entries:
            marker = "menu_icons.disabled"

            if services.settings.get(key=f"statusline.{name}"):
                marker = "menu_icons.enabled"

            items.append({
                "label": ui.localization.t(key=f"statusline.{name}"),
                "badge": ui.settings.get(key=marker),
            })

        menu = CardMenu(
            items=items,
            current=cursor,
            title=ui.localization.t(key="statusline.title"),
            framed=True,
            shell=shell,
            ui=ui,
        )
        menu.show_status = True
        menu.status_text = build_status_preview(ui=ui)
        choice = await shell.run_overlay(overlay=menu)

        if choice is None:
            return

        cursor = choice
        key = f"statusline.{entries[choice]}"
        services.settings.set_value(key=key, value=not services.settings.get(key=key))
