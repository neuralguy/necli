from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

from necli.application.integrations.service import IntegrationService
from necli.interfaces.cli.commands.menus._style import (
    card_menu,
    confirm_delete,
    facts_line,
    with_spinner,
)
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _status_of(cfg: dict, info: dict, *, ui: UiDependencies) -> tuple[str, str, str]:
    """Return icon, color role, and status text for one MCP server"""
    if not cfg.get("enabled", True):
        return "○", "muted", ui.localization.t(key="mcp.status_off")

    status = str(info.get("status", "disconnected"))

    if status == "connected":
        return (
            "●",
            "success",
            ui.localization.t(key="mcp.status_tools", n=info.get("tool_count", 0)),
        )

    if status == "error":
        return (
            "✗",
            "error",
            ui.localization.t(key="mcp.status_error", msg=str(info.get("error", ""))[:40]),
        )

    return "·", "dim", status


async def _reconnect_one(
    *, service: IntegrationService, server_id: str, shell: Shell, ui: UiDependencies
) -> None:
    """Reconnect one configured server"""
    await with_spinner(
        ui.localization.t(key="mcp.connecting_one", name=server_id),
        partial(service.reconnect_mcp, server_id=server_id),
        shell=shell,
        ui=ui,
    )


async def _reconnect_all(
    *, service: IntegrationService, shell: Shell, ui: UiDependencies, silent: bool = False
) -> None:
    """Reconnect configured MCP servers"""
    if silent:
        await asyncio.to_thread(service.reconnect_mcp)
        return

    await with_spinner(
        ui.localization.t(key="mcp.reconnecting"), service.reconnect_mcp, shell=shell, ui=ui
    )


async def _add_interactive(
    *, service: IntegrationService, shell: Shell, ui: UiDependencies
) -> None:
    """Collect and persist one new stdio MCP server configuration"""
    server_id = await overlays.ask_text(
        label=f"{ui.localization.t(key='mcp.field_server_id')} ({ui.localization.t(key='mcp.add_example')}):",
        shell=shell,
        ui=ui,
    )

    if not server_id or service.mcp_config(server_id=server_id) is not None:
        return

    command = await overlays.ask_text(
        label=f"{ui.localization.t(key='mcp.field_command')}:", shell=shell, ui=ui
    )

    if not command:
        return

    args_raw = await overlays.ask_text(
        label=f"{ui.localization.t(key='mcp.field_args')} ({ui.localization.t(key='mcp.field_args_hint')}):",
        shell=shell,
        ui=ui,
    )

    if args_raw is None:
        return

    env_raw = await overlays.ask_text(
        label=f"{ui.localization.t(key='mcp.field_env')} ({ui.localization.t(key='mcp.field_env_hint')}):",
        shell=shell,
        ui=ui,
    )

    if env_raw is None:
        return

    env = {}

    for token in env_raw.split():
        if "=" in token:
            key, value = token.split("=", 1)
            env[key] = value

    service.add_mcp_config(
        cfg={
            "id": server_id,
            "command": command,
            "args": args_raw.split(),
            "env": env,
            "transport": "stdio",
            "enabled": True,
        }
    )
    await _reconnect_all(service=service, shell=shell, ui=ui, silent=True)


async def _detail(
    *, service: IntegrationService, server_id: str, shell: Shell, ui: UiDependencies
) -> None:
    """Open actions and runtime details for one configured server"""
    while True:
        cfg = service.mcp_config(server_id=server_id)

        if cfg is None:
            return

        info = next((item for item in service.mcp_status() if item["id"] == server_id), {})
        enabled = bool(cfg.get("enabled", True))

        if enabled:
            status = str(info.get("status", "disconnected"))
            toggle_label, toggle_icon, toggle_style = (
                ui.localization.t(key="mcp.disable"),
                "○",
                "warning",
            )
        else:
            status = "off"
            toggle_label, toggle_icon, toggle_style = (
                ui.localization.t(key="mcp.enable"),
                "●",
                "success",
            )

        if status == "connected":
            status_style = "success"
        else:
            status_style = "muted"

        tools = list(info.get("tools", []))
        env = cfg.get("env") or {}
        facts = [facts_line(str(cfg.get("command", "")), " ".join(cfg.get("args", [])))]

        if env:
            facts.append(f"{ui.localization.t(key='mcp.env_keys_label')} {', '.join(env.keys())}")

        if info.get("error"):
            facts.append(f"{ui.localization.t(key='mcp.error_label')} {info['error']}")

        if tools:
            suffix = ""

            if len(tools) > 12:
                suffix = " …"

            facts.append(
                f"{ui.localization.t(key='mcp.tools_label')} ({len(tools)}): {', '.join(tools[:12])}{suffix}"
            )

        choice = await card_menu(
            items=[
                {
                    "label": ui.localization.t(key="mcp.reconnect"),
                    "hint": ui.localization.t(key="mcp.reconnect_hint"),
                    "icon": "↻",
                    "icon_style": "accent",
                    "action": True,
                },
                {
                    "label": toggle_label,
                    "icon": toggle_icon,
                    "icon_style": toggle_style,
                    "action": True,
                },
                {
                    "label": ui.localization.t(key="api.delete"),
                    "hint": ui.localization.t(key="api.delete_permanent"),
                    "icon": "✗",
                    "icon_style": "error",
                    "action": True,
                },
            ],
            title=server_id,
            status=status,
            status_style=status_style,
            facts=facts,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        if choice == 0:
            await _reconnect_one(service=service, server_id=server_id, shell=shell, ui=ui)
            continue

        if choice == 1:
            service.set_mcp_enabled(server_id=server_id, enabled=not enabled)
            await _reconnect_all(service=service, shell=shell, ui=ui, silent=True)
            continue

        if choice == 2 and await confirm_delete(
            question=ui.localization.t(key="mcp.delete_q", name=server_id), shell=shell, ui=ui
        ):
            service.disconnect_mcp(server_id=server_id)
            service.remove_mcp_config(server_id=server_id)
            return


async def mcp_interactive(*, service: IntegrationService, shell: Shell, ui: UiDependencies) -> None:
    """Open the MCP server list and global actions"""
    while True:
        servers = service.mcp_configs()
        live = {info["id"]: info for info in service.mcp_status()}
        items = []

        for cfg in servers:
            server_id = str(cfg["id"])
            icon, role, status = _status_of(cfg=cfg, info=live.get(server_id, {}), ui=ui)
            items.append(
                {
                    "icon": icon,
                    "icon_style": role,
                    "label": server_id,
                    "hint": f"{cfg.get('command', '')} {' '.join(cfg.get('args', []))}".strip(),
                    "badge": status,
                    "badge_style": role,
                }
            )

        items.extend(
            [
                {
                    "label": ui.localization.t(key="mcp.add_server"),
                    "hint": ui.localization.t(key="mcp.add_hint"),
                    "action": True,
                },
                {"label": ui.localization.t(key="mcp.reconnect_all"), "hint": "", "action": True},
            ]
        )

        if servers:
            facts = [f"{len(servers)} server(s)"]
        else:
            facts = [ui.localization.t(key="mcp.no_servers"), ui.localization.t(key="mcp.examples")]

        choice = await card_menu(
            items=items, shell=shell, ui=ui, title=ui.localization.t(key="mcp.title"), facts=facts
        )

        if choice is None:
            return

        if choice == len(servers):
            await _add_interactive(service=service, shell=shell, ui=ui)
            continue

        if choice == len(servers) + 1:
            await _reconnect_all(service=service, shell=shell, ui=ui)
            continue

        await _detail(service=service, server_id=str(servers[choice]["id"]), shell=shell, ui=ui)
