import asyncio
import sys
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Protocol

import click


class InteractiveLauncher(Protocol):
    """Launch a terminal session using composition-owned resources"""

    def __call__(
        self,
        *,
        model: str | None,
        workdir: str | None,
        resume: str | None,
        api_provider: str | None,
        resume_command: str,
    ) -> Awaitable[None]:
        """Receive the public command options and launch metadata"""


@dataclass(frozen=True, slots=True, kw_only=True)
class InteractiveInvocation:
    """Supply the composed interactive launch callback"""

    launch: InteractiveLauncher


@click.command(name="cli", short_help="Interactive terminal chat")
@click.option("--model", "-m", default=None)
@click.option("--workdir", "-w", default=None)
@click.option("--resume", "-r", default=None)
@click.option(
    "--api",
    "-A",
    "api_provider",
    default=None,
    help="API provider (e.g. openai, anthropic). Activates the selected provider on startup",
)
@click.pass_obj
def interactive(
    invocation: InteractiveInvocation,
    model: str | None,
    workdir: str | None,
    resume: str | None,
    api_provider: str | None,
) -> None:
    """Forward unchanged command options to the composed launcher"""
    if not isinstance(invocation, InteractiveInvocation):
        raise click.ClickException(
            "Interactive invocation dependencies must be supplied by composition"
        )
    asyncio.run(
        main=invocation.launch(
            model=model,
            workdir=workdir,
            resume=resume,
            api_provider=api_provider,
            resume_command=f"python {sys.argv[0]} cli --resume",
        )
    )
