import atexit
import ctypes
import os
import sys

try:
    import resource
except ImportError:  # Only available on Unix-like platforms.
    resource = None

from necli.infrastructure.configuration import logger as logging_service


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


def enable_windows_virtual_terminal() -> None:
    """Enable VT sequences on Windows console handles when available"""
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


def initialize_process(*, cleanup_terminal: bool = True) -> None:
    """Apply process startup configuration and register terminal cleanup"""
    _ignore_proxy_environment()
    logging_service.setup_logging()
    logging_service.info(event_name="application_start")

    if sys.platform != "win32" and resource is not None:
        try:
            soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_NOFILE)
            target_limit = min(hard_limit, 8192)

            if soft_limit < target_limit:
                resource.setrlimit(resource.RLIMIT_NOFILE, (target_limit, hard_limit))
        except (OSError, ValueError) as exc:
            logging_service.warning(
                event_name="open_file_limit_increase_failed",
                error=str(exc),
            )

    if cleanup_terminal:
        from necli.application.diagnostics import NullDiagnosticSink
        from necli.interfaces.cli.ui.terminal_title import reset_terminal_title

        atexit.register(reset_terminal_title, diagnostics=NullDiagnosticSink())
