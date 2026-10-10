from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from rich.markup import escape

from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.task_indicator import TaskIndicator

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.dependencies import UiDependencies
    from necli.interfaces.cli.ui.shell import Shell


class InsightsTasks:
    """Own pending Insights reports for a single terminal run."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self._next_id = 0

    async def start(
        self,
        *,
        generate: Callable[..., Awaitable[dict]],
        ui: UiDependencies,
        shell: Shell,
    ) -> None:
        """Schedule the composed generator without blocking the input loop."""
        if self._closed:
            raise RuntimeError("Insights controller is closed")
        self._next_id += 1
        task = asyncio.create_task(
            self._generate(generate=generate, ui=ui, shell=shell, task_id=self._next_id),
            name=f"insights-{self._next_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _generate(
        self,
        *,
        generate: Callable[..., Awaitable[dict]],
        ui: UiDependencies,
        shell: Shell,
        task_id: int,
    ) -> None:
        localize = ui.localization.t
        stages = {
            "sessions": "insights.stage_sessions",
            "metrics": "insights.stage_metrics",
            "model": "insights.stage_model",
            "render": "insights.stage_render",
        }
        indicator = TaskIndicator(key=f"insights-{task_id}", title="/insights", shell=shell, ui=ui)
        indicator.start()
        try:
            result = await generate(
                on_progress=lambda stage: indicator.update(
                    localize(key=stages[stage]) if stage in stages else stage
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, RuntimeError) and "no sessions" in str(exc):
                message = localize(key="insights.no_sessions")
            else:
                message = localize(key="insights.failed", err=str(exc))
            self._print_result(message=message, error=True, shell=shell, ui=ui)
        else:
            self._print_result(
                message=localize(key="insights.done", path=str(Path(result["report_path"]))),
                error=False,
                shell=shell,
                ui=ui,
            )
        finally:
            indicator.finish()

    @staticmethod
    def _print_result(*, message: str, error: bool, shell: Shell, ui: UiDependencies) -> None:
        """Emit an escaped result to the current shell, not a global terminal."""
        style = theme_color(role="error" if error else "success", settings=ui.settings)
        shell.ensure_static_blank()
        shell.print_static(renderable=f"[{style}]{escape(message)}[/{style}]")
        shell.ensure_static_blank()

    async def close(self) -> None:
        """Cancel and join only tasks started by this controller."""
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()


async def insights_interactive(
    *,
    tasks: InsightsTasks,
    generate: Callable[..., Awaitable[dict]],
    ui: UiDependencies,
    shell: Shell,
) -> None:
    """Start one report using the explicit run-owned controller and workflow."""
    await tasks.start(generate=generate, ui=ui, shell=shell)
