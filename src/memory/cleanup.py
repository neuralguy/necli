"""Schedule and run model-assisted consolidation of persistent memory

Constants:
    AUTO_CLEANUP_ENABLED: Switches the automatic consolidation pass on or off for the whole app
    CLEANUP_MARKER: Stores the timestamp marker used to limit cleanup frequency

Functions:
    cleanup_due: Reports whether automatic cleanup is enabled and its interval has elapsed
    _catalog_records: Builds serializable records for all persistent memories
    _touch_marker: Records the completion time of a cleanup attempt
    maybe_cleanup_memories: Runs cleanup when memory is enabled and due
"""

from __future__ import annotations

import json
import time

from apis.agent_adapter import api_extract_memory
from config.logger import logger
from config.paths import MEMORY_DIR, global_memory_dir
from config.settings import memory_enabled
from memory.extract import apply_memory_decisions, parse_items
from memory.memdir import is_pinned, scan_memories
from prompts.memory import build_memory_cleanup_prompt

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


def _catalog_records(working_dir: str | None) -> list[dict[str, object]]:
    """Build serializable records for all persistent memories"""
    global_root = global_memory_dir()
    records: list[dict[str, object]] = []

    for memory in scan_memories(working_dir=working_dir, scope="all"):
        scope = "project"

        if memory.path.parent == global_root:
            scope = "global"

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


def _touch_marker() -> None:
    """Record the completion time of a cleanup attempt"""
    CLEANUP_MARKER.parent.mkdir(parents=True, exist_ok=True)
    CLEANUP_MARKER.touch()


async def maybe_cleanup_memories(working_dir: str | None = None) -> int:
    """Run cleanup when persistent memory is enabled and due"""

    if not memory_enabled():
        return 0

    if not cleanup_due():
        return 0

    records = _catalog_records(working_dir=working_dir)

    if not records:
        _touch_marker()
        return 0

    raw = await api_extract_memory(
        prompt=build_memory_cleanup_prompt(
            catalog=json.dumps(obj=records, ensure_ascii=False),
        )
    )
    changed = apply_memory_decisions(
        items=parse_items(raw=raw),
        working_dir=working_dir,
    )
    _touch_marker()
    logger.info(f"memory.cleanup: applied {changed} change(s)")
    return changed
