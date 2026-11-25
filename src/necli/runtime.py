import ctypes
import os
import sys

from necli.bootstrap.headless_root import build_headless_invocation, build_serve_invocation
from necli.cli import cli


def _enable_windows_virtual_terminal() -> None:
    """Enable VT sequences on Windows console handles when they are available"""
    if os.name != "nt":
        return

    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.argtypes = [ctypes.c_ulong]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
        kernel32.GetConsoleMode.restype = ctypes.c_int
        kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.SetConsoleMode.restype = ctypes.c_int

        for standard_handle, flag in ((-10, 0x0200), (-11, 0x0004), (-12, 0x0004)):
            handle = kernel32.GetStdHandle(standard_handle)
            mode = ctypes.c_uint()

            if handle and kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | flag)
    except (AttributeError, OSError):
        return


def main() -> None:
    """Run an already-selected Click command with production-owned dependencies."""
    arguments = sys.argv[1:]
    sys.argv[0] = os.environ.pop("NECLI_ORIGINAL_ARGV0", sys.argv[0])

    if arguments[:1] != ["tg"]:
        _enable_windows_virtual_terminal()

    if arguments and arguments[0] == "run":
        invocation = build_headless_invocation()
    elif arguments and arguments[0] == "serve":
        invocation = build_serve_invocation()
    elif arguments and arguments[0] == "cli":
        from necli.bootstrap.terminal_root import build_terminal_invocation

        invocation = build_terminal_invocation()
    elif arguments and arguments[0] == "tg":
        from necli.bootstrap.telegram_root import start_telegram

        invocation = start_telegram
    else:
        # Preserve ordinary Click diagnostics for unknown commands and help.
        invocation = None

    cli(args=arguments, obj=invocation)


if __name__ == "__main__":
    main()
