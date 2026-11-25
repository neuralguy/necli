import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from necli.interfaces.headless.command import DeferredHeadlessInvocation, run_command
from necli.interfaces.headless.server import DeferredServeInvocation, serve_command
from necli.interfaces.cli.commands.interactive import InteractiveInvocation, interactive
from necli.interfaces.telegram.command import DeferredTelegramInvocation


def _exec_composed_runtime(*, piped_input: str | None = None) -> None:
    """Run the statically composed runtime and preserve its exit status"""
    environment = dict(os.environ)
    root = str(Path(__file__).resolve().parents[2])
    previous_path = environment.get("PYTHONPATH", "")
    paths = []

    if previous_path:
        paths = previous_path.split(os.pathsep)

    if root not in paths:
        environment["PYTHONPATH"] = os.pathsep.join([root, *paths])

    environment["NECLI_ORIGINAL_ARGV0"] = sys.argv[0]
    environment["PYTHONIOENCODING"] = "utf-8"
    args = [sys.executable, "-m", "necli.runtime", *sys.argv[1:]]

    if sys.platform != "win32":
        if piped_input is None:
            os.execvpe(file=sys.executable, args=args, env=environment)
            return

        with tempfile.TemporaryFile() as stream:
            stream.write(piped_input.encode("utf-8"))
            stream.seek(0)
            os.set_inheritable(stream.fileno(), True)
            environment["NECLI_STDIN_FD"] = str(stream.fileno())
            os.execvpe(file=sys.executable, args=args, env=environment)

        return

    input_bytes = None

    if piped_input is not None:
        input_bytes = piped_input.encode("utf-8")
        environment["NECLI_STDIN_PIPED"] = "1"

    previous_handler = signal.signal(signalnum=signal.SIGINT, handler=lambda signum, frame: None)

    try:
        result = subprocess.run(args=args, env=environment, input=input_bytes, check=False)
    finally:
        signal.signal(signalnum=signal.SIGINT, handler=previous_handler)

    raise SystemExit(result.returncode)


def deferred_headless_invocation() -> DeferredHeadlessInvocation:
    """Resolve a headless request by entering the separately composed process."""
    def resolve(*, stdin_text, stdin_was_piped):
        """Forward consumed stdin only when the original input was redirected"""
        if stdin_was_piped:
            return _exec_composed_runtime(piped_input=stdin_text)

        return _exec_composed_runtime()

    return DeferredHeadlessInvocation(resolve=resolve)


def deferred_serve_invocation() -> DeferredServeInvocation:
    """Enter the composed server process only after command validation"""
    return DeferredServeInvocation(resolve=_exec_composed_runtime)


def deferred_telegram_invocation() -> DeferredTelegramInvocation:
    """Enter the composed Telegram process after Click validates the workspace"""
    return DeferredTelegramInvocation(resolve=_exec_composed_runtime)


def deferred_terminal_invocation() -> InteractiveInvocation:
    """Dispatch interactive execution without loading runtime during Click help."""

    async def start_interactive(**kwargs) -> None:
        """Launch the composed terminal runtime through the invocation contract"""
        _exec_composed_runtime()

    return InteractiveInvocation(launch=start_interactive)
