from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.integrations.service import IntegrationService
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def lsp_interactive(*, service: IntegrationService, shell: Shell, ui: UiDependencies) -> None:
    """Toggle language servers directly and remove servers selected with Space"""
    cursor = 0
    selected_ids: set[str] = set()
    translate = ui.localization.t

    while True:
        servers = service.lsp_configs()
        auto_diagnostics = service.auto_diagnostics()
        items = []

        for cfg in servers:
            if cfg.get("enabled", True):
                icon = ui.settings.get(key="menu_icons.enabled")
                style = "success"
            else:
                icon = ui.settings.get(key="menu_icons.disabled")
                style = "muted"

            items.append({"icon": icon, "icon_style": style, "label": str(cfg["id"]), "hint": facts_line(str(cfg.get("command", "")), " ".join(cfg.get("extensions", [])), ui=ui), "checkable": True})

        if auto_diagnostics:
            auto_icon = ui.settings.get(key="menu_icons.enabled")
            auto_style = "success"
        else:
            auto_icon = ui.settings.get(key="menu_icons.disabled")
            auto_style = "muted"

        items.extend([
            {"icon": auto_icon, "icon_style": auto_style, "label": translate(key="lsp.auto_diag"), "action": True, "checkable": False, "divider_before": True},
            {"label": translate(key="lsp.stop_all"), "action": True, "checkable": False},
            {"label": translate(key="integrations.delete_selected"), "role": "error", "action": True, "checkable": False},
        ])
        facts = []

        if not servers:
            facts = [translate(key="lsp.no_servers")]

        choice, checked = await card_menu(current=cursor, items=items, shell=shell, ui=ui, title=translate(key="lsp.title"), facts=facts, framed=True, multi=True, checked={index for index, cfg in enumerate(servers) if cfg["id"] in selected_ids}, hint_text=translate(key="integrations.menu_hint"))
        selected_ids = {str(servers[index]["id"]) for index in checked}

        if choice is None:
            return

        cursor = choice

        if choice == len(servers):
            service.set_auto_diagnostics(enabled=not auto_diagnostics)
            continue

        if choice == len(servers) + 1:
            service.stop_lsp()
            continue

        if choice == len(servers) + 2:
            if selected_ids and await confirm_delete(question=translate(key="integrations.delete_selected_q", n=len(selected_ids)), shell=shell, ui=ui):
                for cfg in servers:
                    server_id = str(cfg["id"])

                    if server_id in selected_ids:
                        service.remove_lsp_config(server_id=server_id)
                        service.stop_lsp(server_id=server_id)

                service.restart_lsp()
                selected_ids.clear()
                cursor = 0

            continue

        cfg = servers[choice]
        service.set_lsp_enabled(server_id=str(cfg["id"]), enabled=not cfg.get("enabled", True))
        service.restart_lsp(server_id=str(cfg["id"]))
