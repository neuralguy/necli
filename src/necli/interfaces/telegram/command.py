from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import click


@dataclass(frozen=True, slots=True, kw_only=True)
class DeferredTelegramInvocation:
    """Enter the runtime only after command validation succeeds"""

    resolve: Callable[[], None]


@click.command(name="tg", short_help="Run Telegram without the terminal UI")
@click.option(
    "--workdir", type=click.Path(file_okay=False, exists=True, resolve_path=True, path_type=Path),
    default=".", show_default=True, help="Workspace directory",
)
@click.pass_obj
def telegram_command(start: Callable[..., None] | DeferredTelegramInvocation, workdir: Path) -> None:
    """Run the Telegram frontend in the selected workspace"""
    if not workdir.is_dir():
        raise click.BadParameter(message="Expected a directory", param_hint="--workdir")

    if isinstance(start, DeferredTelegramInvocation):
        start.resolve()
        return

    try:
        start(workdir=workdir)
    except ValueError as error:
        raise click.ClickException(message=str(error)) from error
