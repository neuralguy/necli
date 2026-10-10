import time
from collections.abc import Awaitable, Callable

from necli.application.diagnostics import NullDiagnosticSink
from necli.application.memory.cleanup import MemoryCleanupService
from necli.application.memory.service import MemoryService
from necli.core.ports.memory import MemoryRepository
from necli.infrastructure.configuration.paths import MEMORY_DIR
from necli.infrastructure.memory.filesystem import FilesystemMemoryRepository
from necli.infrastructure.persistence.settings_store import memory_enabled
from necli.resources.prompts.memory import build_memory_cleanup_prompt

AUTO_CLEANUP_ENABLED = False
CLEANUP_MARKER = MEMORY_DIR / ".last_model_cleanup"


def cleanup_due() -> bool:
    """Report whether automatic cleanup is enabled and its interval has elapsed"""

    if not AUTO_CLEANUP_ENABLED:
        return False

    try:
        return time.time() - CLEANUP_MARKER.stat().st_mtime >= 3 * 24 * 60 * 60  # Three days
    except FileNotFoundError:
        return True


def _touch_marker() -> None:
    """Record the completion time of a cleanup attempt"""
    CLEANUP_MARKER.parent.mkdir(parents=True, exist_ok=True)
    CLEANUP_MARKER.touch()


def create_memory_repository() -> MemoryRepository:
    """Build the filesystem-backed memory repository"""

    return FilesystemMemoryRepository()


def create_memory_service() -> MemoryService:
    """Build the memory ranking and formatting service"""

    return MemoryService(repository=create_memory_repository())


def create_memory_cleanup_service(
    *, invoker: Callable[[str], Awaitable[str]]
) -> MemoryCleanupService:
    """Build the model-assisted memory cleanup workflow"""

    return MemoryCleanupService(
        repository=create_memory_repository(),
        cleanup_prompt=build_memory_cleanup_prompt(catalog="{catalog}"),
        diagnostics=NullDiagnosticSink(),
        invoker=invoker,
        enabled=memory_enabled,
        due=cleanup_due,
        mark=_touch_marker,
    )
