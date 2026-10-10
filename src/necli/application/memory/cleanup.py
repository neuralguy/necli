import json
from collections.abc import Awaitable, Callable

from necli.application.diagnostics import emit
from necli.application.memory.extract import apply_memory_decisions, parse_items
from necli.application.memory.service import is_pinned
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.memory import MemoryRepository


class MemoryCleanupService:
    """Coordinate the memory audit workflow through injected dependencies"""

    def __init__(
        self,
        *,
        repository: MemoryRepository,
        cleanup_prompt: str,
        diagnostics: DiagnosticSink,
        invoker: Callable[[str], Awaitable[str]],
        enabled: Callable[[], bool],
        due: Callable[[], bool],
        mark: Callable[[], None],
    ) -> None:
        """Store the repository, model invoker, and scheduling callbacks"""
        self.repository = repository
        self.cleanup_prompt = cleanup_prompt
        self.diagnostics = diagnostics
        self.invoker = invoker
        self.enabled = enabled
        self.due = due
        self.mark = mark

    async def run(self, *, working_dir: str | None = None) -> int:
        """Run one cleanup pass when persistent memory is enabled and due"""
        if not self.enabled():
            return 0

        if not self.due():
            return 0

        records = _catalog_records(repository=self.repository, working_dir=working_dir)

        if not records:
            self.mark()
            return 0

        raw = await self.invoker(
            self.cleanup_prompt.replace("{catalog}", json.dumps(obj=records, ensure_ascii=False)),
        )
        changed = apply_memory_decisions(
            items=parse_items(raw=raw),
            repository=self.repository,
            diagnostics=self.diagnostics,
            working_dir=working_dir,
        )
        self.mark()
        emit(
            sink=self.diagnostics,
            level="info",
            event_name="memory.cleanup",
            message=f"memory.cleanup: applied {changed} change(s)",
            values={"changed": changed},
        )
        return changed


def _catalog_records(
    *, repository: MemoryRepository, working_dir: str | None
) -> list[dict[str, object]]:
    """Build serializable records for all persistent memories consumed by the audit prompt"""
    records: list[dict[str, object]] = []

    for scope, memories in (
        ("global", repository.scan(working_dir=working_dir, scope="global")),
        ("project", repository.scan(working_dir=working_dir, scope="project")),
    ):
        for memory in memories:
            records.append(
                {
                    "name": memory.path.name,
                    "scope": scope,
                    "type": memory.type,
                    "created": memory.created,
                    "updated": memory.updated,
                    "pinned": is_pinned(memory=memory),
                    "body": memory.body,
                }
            )

    return records
