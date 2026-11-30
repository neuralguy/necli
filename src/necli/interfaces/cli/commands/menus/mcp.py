from __future__ import annotations

import json
from functools import partial
from typing import TYPE_CHECKING

from rich.text import Text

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
    """Choose a transport and save its connection fields"""
    translate = ui.localization.t
    choice = await card_menu(items=[{"label": "stdio"}, {"label": "HTTP"}], title=translate(key="mcp.transport"), shell=shell, ui=ui, framed=True)

    if choice is None:
        return

    server_id = await overlays.ask_text(label=f"{translate(key='mcp.field_server_id')}:", shell=shell, ui=ui)

    if not server_id or service.mcp_config(server_id=server_id) is not None:
        return

    cfg = {"id": server_id, "enabled": True}

    if choice == 1:
        url = await overlays.ask_text(label=f"{translate(key='mcp.field_url')}:", shell=shell, ui=ui)

        if not url:
            return

        raw_headers = await overlays.ask_text(label=f"{translate(key='mcp.field_headers')}:", password=True, shell=shell, ui=ui)

        if raw_headers is None:
            return

        cfg.update(transport="http", url=url)

        if raw_headers:
            try:
                cfg["headers"] = json.loads(raw_headers)
            except json.JSONDecodeError:
                shell.print_block(renderable=Text(text=translate(key="mcp.invalid_headers")))
                return
    else:
        command = await overlays.ask_text(label=f"{translate(key='mcp.field_command')}:", shell=shell, ui=ui)

        if not command:
            return

        args = await overlays.ask_text(label=f"{translate(key='mcp.field_args')} ({translate(key='mcp.field_args_hint')}):", shell=shell, ui=ui)

        if args is None:
            return

        raw_env = await overlays.ask_text(label=f"{translate(key='mcp.field_env')} ({translate(key='mcp.field_env_hint')}):", shell=shell, ui=ui)

        if raw_env is None:
            return

        env = dict(token.split("=", 1) for token in raw_env.split() if "=" in token)
        cfg.update(transport="stdio", command=command, args=args.split(), env=env)

    try:
        service.add_mcp_config(cfg=cfg)
    except ValueError as exc:
        shell.print_block(renderable=Text(text=str(exc)))
        return

    await _reconnect_one(service=service, server_id=server_id, shell=shell, ui=ui)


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

            hint = cfg.get("url", "")

            if cfg.get("transport", "stdio") == "stdio":
                hint = f"{cfg.get('command', '')} {' '.join(cfg.get('args', []))}".strip()

            items.append({"icon": icon, "icon_style": style, "label": str(cfg["id"]), "hint": hint, "checkable": True})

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
