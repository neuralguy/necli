import os
import sys

from necli.bootstrap.process import enable_windows_virtual_terminal
from necli.cli import cli


def main() -> None:
    """Run a Click command with production-owned dependencies"""
    arguments = sys.argv[1:]
    sys.argv[0] = os.environ.pop("NECLI_ORIGINAL_ARGV0", sys.argv[0])

    if arguments[:1] not in (["run"], ["tg"]):
        enable_windows_virtual_terminal()

    if arguments and arguments[0] == "serve":
        from necli.bootstrap.headless_root import build_serve_invocation

        invocation = build_serve_invocation()
    elif arguments and arguments[0] == "cli":
        from necli.bootstrap.terminal_root import build_terminal_invocation

        invocation = build_terminal_invocation()
    elif arguments and arguments[0] == "tg":
        from necli.bootstrap.telegram_root import start_telegram

        invocation = start_telegram
    else:
        invocation = None

    cli(args=arguments, obj=invocation)


if __name__ == "__main__":
    main()
