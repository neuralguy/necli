"""Manage persistent memory records and enablement through the settings menu

Functions:
    _records: Collects unique global and project memory records with their scopes
    _record_item: Builds one menu row for a memory record
    _record_action: Opens edit and delete actions for one memory record
    memory_interactive: Opens persistent memory enablement and record management
"""

from __future__ import annotations

from agent.workspace import get_working_dir
from commands.menus._editor import open_in_editor
from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from config.settings import memory_enabled, set_value
from memory import delete_memory, scan_memories
from memory.memdir import MemoryFile
from ui.text_layout import clip_visible


def _records(working_dir: str) -> list[tuple[str, MemoryFile]]:
    """Collect unique global and project memory records with their scopes"""
    records: list[tuple[str, MemoryFile]] = []
    seen = set()

    for scope in ("global", "project"):
        for record in scan_memories(working_dir=working_dir, scope=scope):
            if record.path in seen:
                continue

            seen.add(record.path)
            records.append((scope, record))

    return records


def _record_item(scope: str, record: MemoryFile) -> dict:
    """Build one menu row for a memory record"""
    lines = record.body.splitlines()

    if lines:
        first_line = lines[0]
    else:
        first_line = tr(key="memory.empty")

    first = clip_visible(s=first_line, width=100)
    return {
        "icon": "●",
        "icon_style": "accent",
        "label": record.path.name,
        "hint": f"{tr(key=f'memory.{scope}')} · {record.type} · {first}",
    }


async def _record_action(
    scope: str,
    record: MemoryFile,
    working_dir: str,
) -> bool:
    """Open edit and delete actions for one memory record"""
    preview = record.body.splitlines()[:5]

    if not preview:
        preview = [tr(key="memory.empty")]

    action = await card_menu(
        items=[
            {
                "label": tr(key="memory.edit"),
                "hint": tr(key="memory.edit_hint"),
                "action": True,
            },
            {
                "label": tr(key="memory.delete"),
                "hint": tr(key="memory.delete_hint"),
                "action": True,
            },
        ],
        title=record.path.name,
        status=tr(key=f"memory.{scope}"),
        facts=[facts_line(tr(key="memory.type"), record.type), *preview],
        expand=True,
    )

    if action == 0:
        await open_in_editor(path=str(record.path))
    elif action == 1 and await confirm_delete(
        question=tr(key="memory.delete_q", name=record.path.name)
    ):
        delete_memory(
            name=record.path.name,
            working_dir=working_dir,
            scope=scope,
        )
        return True

    return False


async def memory_interactive(working_dir: str | None = None) -> None:
    """Open persistent memory enablement and record management"""

    if working_dir is None:
        working_dir = get_working_dir()

    while True:
        records = _records(working_dir=working_dir)
        enabled = memory_enabled()

        if enabled:
            toggle_label = tr(key="memory.disable")
            toggle_icon = "●"
            toggle_style = "success"
            status = tr(key="memory.enabled")
            status_style = "success"
        else:
            toggle_label = tr(key="memory.enable")
            toggle_icon = "○"
            toggle_style = "muted"
            status = tr(key="memory.disabled")
            status_style = "muted"

        items = [
            {
                "label": toggle_label,
                "hint": tr(key="memory.toggle_hint"),
                "icon": toggle_icon,
                "icon_style": toggle_style,
                "action": True,
            }
        ]
        items.extend(
            _record_item(scope=scope, record=record)
            for scope, record in records
        )
        choice = await card_menu(
            items=items,
            title=tr(key="memory.title"),
            status=status,
            status_style=status_style,
            facts=[facts_line(tr(key="memory.records"), str(len(records)))],
        )

        if choice is None:
            return

        if choice == 0:
            set_value(key="memory_enabled", value=not enabled)
            continue

        scope, record = records[choice - 1]
        await _record_action(
            scope=scope,
            record=record,
            working_dir=working_dir,
        )