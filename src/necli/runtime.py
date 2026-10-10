import os
import sys

from necli.bootstrap.terminal_root import build_headless_invocation, build_terminal_invocation
from necli.cli import cli


def main() -> None:
    """Run an already-selected Click command with production-owned dependencies."""
    arguments = sys.argv[1:]
    sys.argv[0] = os.environ.pop("NECLI_ORIGINAL_ARGV0", sys.argv[0])
    stdin_fd = os.environ.pop("NECLI_STDIN_FD", None)
    if stdin_fd is not None:
        fd = int(stdin_fd)
        os.dup2(fd, 0)
        if fd != 0:
            os.close(fd)

    if arguments and arguments[0] == "run":
        invocation = build_headless_invocation()
    elif arguments and arguments[0] == "cli":
        invocation = build_terminal_invocation()
    else:
        # Preserve ordinary Click diagnostics for unknown commands and help.
        invocation = None

    cli(args=arguments, obj=invocation)


if __name__ == "__main__":
    main()
