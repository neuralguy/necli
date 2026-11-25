import atexit
import os
import sys

try:
    import resource
except ImportError:  # Only available on Unix-like platforms.
    resource = None

from necli.infrastructure.configuration import logger as logging_service
from necli.application.diagnostics import NullDiagnosticSink
from necli.interfaces.cli.ui.terminal_title import reset_terminal_title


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
        atexit.register(reset_terminal_title, diagnostics=NullDiagnosticSink())
