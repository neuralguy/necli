import sys

import click

from necli.bootstrap.process import initialize_process
from necli.bootstrap.terminal_entry import deferred_headless_invocation, deferred_serve_invocation, deferred_terminal_invocation, interactive, run_command, serve_command


@click.group()
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Run the AI coding agent for the terminal"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    initialize_process()

    if ctx.obj is None:
        if ctx.invoked_subcommand == "cli":
            ctx.obj = deferred_terminal_invocation()
        elif ctx.invoked_subcommand == "run":
            ctx.obj = deferred_headless_invocation()
        elif ctx.invoked_subcommand == "serve":
            ctx.obj = deferred_serve_invocation()


cli.add_command(interactive)
cli.add_command(run_command)
cli.add_command(serve_command)


if __name__ == "__main__":
    cli()
