import sys

import click

from necli.bootstrap.process import initialize_process
from necli.bootstrap.terminal_entry import (
    deferred_headless_invocation,
    deferred_serve_invocation,
    deferred_telegram_invocation,
    deferred_terminal_invocation,
)
from necli.interfaces.cli.commands.interactive import interactive
from necli.interfaces.cli.commands.theme_check import theme_check
from necli.interfaces.headless.command import run_command
from necli.interfaces.headless.server import serve_command
from necli.interfaces.telegram.command import telegram_command


@click.group()
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Run the AI coding agent"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    if ctx.invoked_subcommand not in ("run", "theme-check"):
        initialize_process(cleanup_terminal=ctx.invoked_subcommand != "tg")

    if ctx.obj is None:
        if ctx.invoked_subcommand == "cli":
            ctx.obj = deferred_terminal_invocation()
        elif ctx.invoked_subcommand == "run":
            ctx.obj = deferred_headless_invocation()
        elif ctx.invoked_subcommand == "serve":
            ctx.obj = deferred_serve_invocation()
        elif ctx.invoked_subcommand == "tg":
            ctx.obj = deferred_telegram_invocation()


cli.add_command(interactive)
cli.add_command(run_command)
cli.add_command(serve_command)
cli.add_command(telegram_command)
cli.add_command(theme_check)


if __name__ == "__main__":
    cli()
