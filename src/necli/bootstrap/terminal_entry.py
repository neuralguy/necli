import os
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

from necli.interfaces.cli.commands.interactive import InteractiveInvocation
from necli.interfaces.cli.commands.interactive import interactive as interactive
from necli.interfaces.headless.command import DeferredHeadlessInvocation
from necli.interfaces.headless.command import run_command as run_command


def _exec_composed_runtime(*, piped_input: str | None = None) -> NoReturn:
    """Replace the lightweight Click process with the statically composed runtime."""
    environment = dict(os.environ)
    root = str(Path(__file__).resolve().parents[2])
    previous_path = environment.get("PYTHONPATH", "")
    paths = previous_path.split(os.pathsep) if previous_path else []
    if root not in paths:
        environment["PYTHONPATH"] = os.pathsep.join([root, *paths])
    environment["NECLI_ORIGINAL_ARGV0"] = sys.argv[0]
    if piped_input is not None:
        # Preserve already-consumed stdin without placing potentially sensitive
        # prompt text in process arguments or environment variables.
        stream = tempfile.TemporaryFile(mode="w+b")
        stream.write(piped_input.encode(sys.stdin.encoding or "utf-8"))
        stream.seek(0)
        os.set_inheritable(stream.fileno(), True)
        environment["NECLI_STDIN_FD"] = str(stream.fileno())
    os.execvpe(
        sys.executable,
        [sys.executable, "-m", "necli.runtime", *sys.argv[1:]],
        environment,
    )
    raise RuntimeError("runtime process replacement unexpectedly returned")


def deferred_headless_invocation() -> DeferredHeadlessInvocation:
    """Resolve a headless request by entering the separately composed process."""
    return DeferredHeadlessInvocation(
        resolve=lambda *, stdin_text, stdin_was_piped: _exec_composed_runtime(
            piped_input=stdin_text if stdin_was_piped else None,
        ),
    )


def deferred_terminal_invocation() -> InteractiveInvocation:
    """Dispatch interactive execution without loading runtime during Click help."""

    async def start_interactive(**kwargs) -> None:
        _exec_composed_runtime()

    return InteractiveInvocation(launch=start_interactive)
