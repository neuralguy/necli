from datetime import datetime

from necli.application.diagnostics import emit
from necli.application.memory.service import is_pinned
from necli.core.json_parser import extract_json
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.memory import MemoryRepository


def parse_items(raw: str) -> list[dict]:
    """Extract memory operation objects from a model response"""
    data = extract_json(text=raw)

    if isinstance(data, dict):
        data = [data]

    if not isinstance(data, list):
        return []

    return [item for item in data if isinstance(item, dict)]


def apply_memory_decisions(
    items: list[dict],
    *,
    repository: MemoryRepository,
    diagnostics: DiagnosticSink,
    working_dir: str | None = None,
) -> int:
    """Validate and apply model-selected memory operations through the injected repository"""
    changed = 0

    for item in items[:6]:
        action = item.get("action")

        if not isinstance(action, str):
            continue

        action = action.strip().lower()

        if action == "ignore":
            continue

        if action not in {"update", "merge", "delete"}:
            continue

        target_name = item.get("target")

        if not isinstance(target_name, str):
            continue

        target_name = target_name.strip()

        if not target_name:
            continue

        scope = item.get("scope")

        if not isinstance(scope, str):
            continue

        scope = scope.strip().lower()

        if scope not in {"project", "global"}:
            continue

        try:
            target_path = repository.path(
                name=target_name,
                working_dir=working_dir,
                scope=scope,
            )

            if action == "delete":
                target = repository.read(path=target_path)

                if (
                    target is not None
                    and not is_pinned(memory=target)
                    and repository.delete(path=target_path) is not None
                ):
                    changed += 1

                continue

            body = item.get("body")
            memory_type = item.get("type")

            if not isinstance(body, str):
                continue

            body = body.strip()

            if not body:
                continue

            if not isinstance(memory_type, str):
                continue

            memory_type = memory_type.strip().lower()

            if memory_type not in ("user", "feedback", "project", "reference"):
                continue

            if action == "update" and repository.read(path=target_path) is None:
                continue

            if action == "merge":
                sources = item.get("sources")

                if not isinstance(sources, list) or not sources:
                    continue
            else:
                sources = []

            repository.write(
                name=target_name,
                body=body,
                mtype=memory_type,
                timestamp=datetime.now().astimezone().isoformat(timespec="seconds"),
                working_dir=working_dir,
                scope=scope,
            )
            changed += 1

            for source in sources:
                if not isinstance(source, str):
                    continue

                source_name = source.strip()

                if not source_name:
                    continue

                source_path = repository.path(
                    name=source_name,
                    working_dir=working_dir,
                    scope=scope,
                )

                if source_path == target_path:
                    continue

                source_memory = repository.read(path=source_path)

                if source_memory is None or is_pinned(memory=source_memory):
                    continue

                repository.delete(path=source_path)
        except Exception as error:
            emit(
                sink=diagnostics,
                level="warning",
                event_name="memory.extract: action failed",
                message=f"memory.extract: action for {target_name} failed",
                values={"target": target_name, "exception": error},
            )

    emit(
        sink=diagnostics,
        level="info",
        event_name="memory.extract",
        message=f"memory.extract: applied {changed}/{len(items)} decision(s)",
        values={"changed": changed, "total": len(items)},
    )
    return changed
