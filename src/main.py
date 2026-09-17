"""Configure and expose the application command entry points

Classes:
    LazyCommandGroup - Loads command implementations when the framework requests them
        list_commands - Lists eagerly registered and deferred commands
        get_command - Resolves an eagerly registered or deferred command
        format_commands - Renders deferred commands in the help output

Functions:
    _ignore_proxy_environment - Removes inherited proxy configuration before network clients load
    cli - Defines the root command group used by the installed entry point
"""

import atexit
import importlib
import os
import sys
from typing import ClassVar

import click

from config import logger as logging_service
from ui.terminal_title import reset_terminal_title


def _ignore_proxy_environment() -> None:
    """Remove inherited proxy configuration before network clients load"""

    for name in (
        "ALL_PROXY",
        "DDGS_PROXY",
        "FTP_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "WS_PROXY",
        "WSS_PROXY",
        "all_proxy",
        "ftp_proxy",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "ws_proxy",
        "wss_proxy",
    ):
        os.environ.pop(name, None)

    return None


_ignore_proxy_environment()
logging_service.setup_logging()

if sys.platform != "win32":
    try:
        import resource

        soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_NOFILE)
        target_limit = min(hard_limit, 8192)

        if soft_limit < target_limit:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target_limit, hard_limit))
    except (OSError, ValueError) as exc:
        logging_service.warning(
            event_name="open_file_limit_increase_failed",
            error=str(exc),
        )

atexit.register(reset_terminal_title)


class LazyCommandGroup(click.Group):
    """Load command implementations when the framework requests them"""

    _lazy_commands: ClassVar[dict[str, tuple[str, str, str]]] = {
        "cli": (
            "commands.interactive",
            "interactive",
            "Interactive terminal chat",
        ),
        "run": (
            "commands.headless",
            "run_command",
            "Headless one-shot and continuous integration mode",
        ),
    }

    def list_commands(self, ctx: click.Context) -> list[str]:
        """List eagerly registered and deferred commands"""
        return sorted(set(super().list_commands(ctx=ctx)) | set(self._lazy_commands))

    def get_command(
        self,
        ctx: click.Context,
        cmd_name: str,
    ) -> click.Command | None:
        """Resolve an eagerly registered or deferred command"""
        command = super().get_command(ctx=ctx, cmd_name=cmd_name)

        if command is not None:
            return command

        target = self._lazy_commands.get(cmd_name)

        if target is None:
            return None

        module_name, attribute_name, _ = target
        return getattr(importlib.import_module(name=module_name), attribute_name)

    def format_commands(
        self,
        ctx: click.Context,
        formatter: click.HelpFormatter,
    ) -> None:
        """Render deferred commands in the help output"""

        with formatter.section(name="Commands"):
            formatter.write_dl(
                rows=[
                    (command_name, target[2])
                    for command_name, target in self._lazy_commands.items()
                ]
            )

        return None


@click.group(cls=LazyCommandGroup)
def cli() -> None:
    """Run the AI coding agent for the terminal"""
    logging_service.info(event_name="application_start")
    return None


if __name__ == "__main__":
    cli()
