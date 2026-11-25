import os
import signal
import subprocess
import sys
from pathlib import Path

from necli.bootstrap.process import enable_windows_virtual_terminal, initialize_process
from necli.interfaces.cli.commands.interactive import InteractiveInvocation
from necli.interfaces.headless.command import DeferredHeadlessInvocation, HeadlessInvocation
from necli.interfaces.headless.server import DeferredServeInvocation
from necli.interfaces.telegram.command import DeferredTelegramInvocation


def _exec_composed_runtime() -> None:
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
        os.execvpe(file=sys.executable, args=args, env=environment)
        return

    previous_handler = signal.signal(signalnum=signal.SIGINT, handler=lambda signum, frame: None)

    try:
        result = subprocess.run(args=args, env=environment, check=False)
    finally:
        signal.signal(signalnum=signal.SIGINT, handler=previous_handler)

    raise SystemExit(result.returncode)


def deferred_headless_invocation() -> DeferredHeadlessInvocation:
    """Compose a headless run after the command has validated its input"""

    def resolve() -> HeadlessInvocation:
        """Initialize and compose the headless runtime in the current process"""
        initialize_process(cleanup_terminal=False)
        enable_windows_virtual_terminal()

        from necli.bootstrap.headless_root import build_headless_invocation

        return build_headless_invocation()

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
