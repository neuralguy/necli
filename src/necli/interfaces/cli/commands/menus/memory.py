from __future__ import annotations

from typing import TYPE_CHECKING

from necli.interfaces.cli.commands.menus._editor import open_in_editor
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.core.models.memory import MemoryFile
from necli.core.ports.memory import MemoryRepository
from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.text_layout import clip_visible

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _records(*, working_dir: str, repository: MemoryRepository) -> list[tuple[str, MemoryFile]]:
    """Collect unique global and project memory records with their scopes"""
    records: list[tuple[str, MemoryFile]] = []
    seen = set()

    for scope in ("global", "project"):
        for record in repository.scan(working_dir=working_dir, scope=scope):
            if record.path in seen:
                continue

            seen.add(record.path)
            records.append((scope, record))

    return records


def _record_item(scope: str, record: MemoryFile, *, ui: UiDependencies) -> dict:
    """Build one menu row for a memory record"""
    lines = record.body.splitlines()

    if lines:
        first_line = lines[0]
    else:
        first_line = ui.localization.t(key="memory.empty")

    first = clip_visible(s=first_line, width=100)
    return {
        "icon": ui.settings.get(key="menu_icons.enabled"),
        "icon_style": "accent",
        "label": record.path.name,
        "hint": facts_line(ui.localization.t(key=f"memory.{scope}"), record.type, first, ui=ui),
    }


async def _record_action(
    scope: str,
    record: MemoryFile,
    working_dir: str,
    repository: MemoryRepository,
    shell: Shell,
    ui: UiDependencies,
) -> bool:
    """Open edit and delete actions for one memory record"""
    preview = record.body.splitlines()[:5]

    if not preview:
        preview = [ui.localization.t(key="memory.empty")]

    action = await card_menu(
        items=[
            {
                "label": ui.localization.t(key="memory.edit"),
                "hint": ui.localization.t(key="memory.edit_hint"),
                "action": True,
            },
            {
                "label": ui.localization.t(key="memory.delete"),
                "hint": ui.localization.t(key="memory.delete_hint"),
                "action": True,
            },
        ],
        title=record.path.name,
        status=ui.localization.t(key=f"memory.{scope}"),
        facts=[facts_line(ui.localization.t(key="memory.type"), record.type, ui=ui), *preview],
        expand=True,
        shell=shell,
        ui=ui,
    )

    if action == 0:
        await open_in_editor(path=str(record.path))
    elif action == 1 and await confirm_delete(
        question=ui.localization.t(key="memory.delete_q", name=record.path.name),
        shell=shell,
        ui=ui,
    ):
        repository.delete(
            path=repository.path(
                name=record.path.name,
                working_dir=working_dir,
                scope=scope,
            )
        )
        return True

    return False


async def memory_interactive(
    *,
    working_dir: str,
    repository: MemoryRepository,
    settings: SettingsPort,
    shell: Shell,
    ui: UiDependencies,
) -> None:
    """Manage memory without ambient workspace/configuration or repository factories."""
    cursor = 0

    while True:
        records = _records(working_dir=working_dir, repository=repository)
        enabled = bool(settings.get(key="memory_enabled", default=False))

        if enabled:
            toggle_label = ui.localization.t(key="memory.disable")
            toggle_icon = ui.settings.get(key="menu_icons.enabled")
            toggle_style = "success"
            status = ui.localization.t(key="memory.enabled")
            status_style = "success"
        else:
            toggle_label = ui.localization.t(key="memory.enable")
            toggle_icon = ui.settings.get(key="menu_icons.disabled")
            toggle_style = "muted"
            status = ui.localization.t(key="memory.disabled")
            status_style = "muted"

        items = [
            {
                "label": toggle_label,
                "hint": ui.localization.t(key="memory.toggle_hint"),
                "icon": toggle_icon,
                "icon_style": toggle_style,
                "action": True,
            }
        ]
        items.extend(
            _record_item(scope=scope, record=record, ui=ui)
            for scope, record in records
        )
        choice = await card_menu(
            current=cursor,
            items=items,
            title=ui.localization.t(key="memory.title"),
            catalog=True,
            status=status,
            status_style=status_style,
            facts=[facts_line(ui.localization.t(key="memory.records"), str(len(records)), ui=ui)],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            settings.set_value(key="memory_enabled", value=not enabled)
            continue

        scope, record = records[choice - 1]
        await _record_action(
            scope=scope,
            record=record,
            working_dir=working_dir,
            repository=repository,
            shell=shell,
            ui=ui,
        )