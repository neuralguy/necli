from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

from necli.application.integrations.service import IntegrationService
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, with_spinner
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def _reconnect_one(*, service: IntegrationService, server_id: str, shell: Shell, ui: UiDependencies) -> None:
    """Reconnect one configured server"""
    await with_spinner(
        label=ui.localization.t(key="mcp.connecting_one", name=server_id),
        fn=partial(service.reconnect_mcp, server_id=server_id),
        shell=shell,
        ui=ui,
    )


async def _add_interactive(*, service: IntegrationService, shell: Shell, ui: UiDependencies) -> None:
    """Collect and persist one new stdio MCP server configuration"""
    server_id = await overlays.ask_text(label=f"{ui.localization.t(key='mcp.field_server_id')} ({ui.localization.t(key='mcp.add_example')}):", shell=shell, ui=ui)

    if not server_id or service.mcp_config(server_id=server_id) is not None:
        return

    command = await overlays.ask_text(label=f"{ui.localization.t(key='mcp.field_command')}:", shell=shell, ui=ui)

    if not command:
        return

    args_raw = await overlays.ask_text(label=f"{ui.localization.t(key='mcp.field_args')} ({ui.localization.t(key='mcp.field_args_hint')}):", shell=shell, ui=ui)

    if args_raw is None:
        return

    env_raw = await overlays.ask_text(label=f"{ui.localization.t(key='mcp.field_env')} ({ui.localization.t(key='mcp.field_env_hint')}):", shell=shell, ui=ui)

    if env_raw is None:
        return

    env = {}

    for token in env_raw.split():
        if "=" in token:
            key, value = token.split("=", 1)
            env[key] = value

    service.add_mcp_config(cfg={"id": server_id, "command": command, "args": args_raw.split(), "env": env, "transport": "stdio", "enabled": True})
    await asyncio.to_thread(service.reconnect_mcp)


async def mcp_interactive(*, service: IntegrationService, shell: Shell, ui: UiDependencies) -> None:
    """Toggle MCP servers directly and remove servers selected with Space"""
    cursor = 0
    selected_ids: set[str] = set()
    translate = ui.localization.t

    while True:
        servers = service.mcp_configs()
        items = []

        for cfg in servers:
            if cfg.get("enabled", True):
                icon = ui.settings.get(key="menu_icons.enabled")
                style = "success"
            else:
                icon = ui.settings.get(key="menu_icons.disabled")
                style = "muted"

            items.append({"icon": icon, "icon_style": style, "label": str(cfg["id"]), "hint": f"{cfg.get('command', '')} {' '.join(cfg.get('args', []))}".strip(), "checkable": True})

        items.extend([
            {"label": translate(key="mcp.add_server"), "action": True, "checkable": False, "divider_before": True},
            {"label": translate(key="integrations.delete_selected"), "role": "error", "action": True, "checkable": False},
        ])
        facts = []

        if not servers:
            facts = [translate(key="mcp.no_servers")]

        choice, checked = await card_menu(current=cursor, items=items, shell=shell, ui=ui, title=translate(key="mcp.title"), facts=facts, framed=True, multi=True, checked={index for index, cfg in enumerate(servers) if cfg["id"] in selected_ids}, hint_text=translate(key="integrations.menu_hint"))
        selected_ids = {str(servers[index]["id"]) for index in checked}

        if choice is None:
            return

        cursor = choice

        if choice == len(servers):
            await _add_interactive(service=service, shell=shell, ui=ui)
            continue

        if choice == len(servers) + 1:
            if selected_ids and await confirm_delete(question=translate(key="integrations.delete_selected_q", n=len(selected_ids)), shell=shell, ui=ui):
                for cfg in servers:
                    server_id = str(cfg["id"])

                    if server_id in selected_ids:
                        service.disconnect_mcp(server_id=server_id)
                        service.remove_mcp_config(server_id=server_id)

                selected_ids.clear()
                cursor = 0

            continue

        cfg = servers[choice]
        server_id = str(cfg["id"])
        enabled = not cfg.get("enabled", True)
        service.set_mcp_enabled(server_id=server_id, enabled=enabled)

        if enabled:
            await _reconnect_one(service=service, server_id=server_id, shell=shell, ui=ui)
        else:
            service.disconnect_mcp(server_id=server_id)
