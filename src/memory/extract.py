"""Parse and apply model-selected persistent memory operations

Functions:
    parse_items: Extracts memory operation objects from a model response
    apply_memory_decisions: Validates and applies memory operations independently
"""

from __future__ import annotations

from datetime import datetime

from agent.json_parser import extract_json
from config.logger import logger
from memory.constants import MEMORY_TYPES
from memory.memdir import (
    delete_memory,
    is_pinned,
    memory_path,
    read_memory,
    write_memory,
)


def parse_items(raw: str) -> list[dict]:
    """Extract memory operation objects from a model response"""
    data = extract_json(text=raw)

    if isinstance(data, dict):
        data = [data]

    if not isinstance(data, list):
        return []

    return [item for item in data if isinstance(item, dict)]


def apply_memory_decisions(items: list[dict], working_dir: str | None = None) -> int:
    """Validate and apply model-selected memory operations independently"""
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
            target_path = memory_path(
                name=target_name,
                working_dir=working_dir,
                scope=scope,
            )

            if action == "delete":
                target = read_memory(path=target_path)

                if (
                    target is not None
                    and not is_pinned(memory=target)
                    and delete_memory(
                        name=target_name,
                        working_dir=working_dir,
                        scope=scope,
                    )
                    is not None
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

            if memory_type not in MEMORY_TYPES:
                continue

            if action == "update" and read_memory(path=target_path) is None:
                continue

            if action == "merge":
                sources = item.get("sources")

                if not isinstance(sources, list) or not sources:
                    continue
            else:
                sources = []

            write_memory(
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

                source_path = memory_path(
                    name=source_name,
                    working_dir=working_dir,
                    scope=scope,
                )

                if source_path == target_path or not source_path.exists():
                    continue

                source_memory = read_memory(path=source_path)

                if source_memory is None or is_pinned(memory=source_memory):
                    continue

                delete_memory(
                    name=source_name,
                    working_dir=working_dir,
                    scope=scope,
                )
        except Exception:
            logger.opt(exception=True).warning(f"memory.extract: action for {target_name} failed")

    logger.info(f"memory.extract: applied {changed}/{len(items)} decision(s)")
    return changed
