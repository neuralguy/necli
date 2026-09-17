"""Manage configured MCP servers, live status, and reconnect actions through command menus

Functions:
    _status_of: Returns icon, color role, and status text for one MCP server
    _reconnect_one: Reconnects one configured server and refreshes registered MCP tools
    _reconnect_all: Reconnects every enabled MCP server
    _add_interactive: Collects and persists one new stdio MCP server configuration
    _detail: Opens actions and runtime details for one configured MCP server
    mcp_interactive: Opens the MCP server list and global actions
"""

import asyncio

from apis.mcp_client import MCPManager, _register_in_tool_registry, reconnect_mcp
from commands.menus._style import (
    card_menu,
    confirm_delete,
    facts_line,
    with_spinner,
)
from config.i18n import t as tr
from config.mcp import add_server, get_server, list_servers, remove_server, set_enabled
from tools.runtime.registry import TOOL_REGISTRY
from ui import overlays


def _status_of(cfg: dict, info: dict) -> tuple[str, str, str]:
    """Return icon, color role, and status text for one MCP server"""

    if not cfg.get("enabled", True):
        return "○", "muted", tr(key="mcp.status_off")

    status = str(info.get("status", "disconnected"))

    if status == "connected":
        return (
            "●",
            "success",
            tr(key="mcp.status_tools", n=info.get("tool_count", 0)),
        )

    if status == "error":
        return (
            "✗",
            "error",
            tr(
                key="mcp.status_error",
                msg=str(info.get("error", ""))[:40],
            ),
        )

    return "·", "dim", status


async def _reconnect_one(sid: str) -> None:
    """Reconnect one configured server and refresh registered MCP tools"""
    manager = MCPManager.instance()

    for key in list(TOOL_REGISTRY):
        if key.startswith(f"mcp__{sid}__"):
            TOOL_REGISTRY.pop(key, None)

    manager.disconnect(server_id=sid)
    cfg = get_server(server_id=sid)

    if cfg is None or not cfg.get("enabled", True):
        return

    server = await with_spinner(
        tr(key="mcp.connecting_one", name=sid),
        manager.connect,
        cfg,
    )

    if server.status == "connected":
        _register_in_tool_registry()


async def _reconnect_all(*, silent: bool = False) -> None:
    """Reconnect every enabled MCP server"""

    if silent:
        await asyncio.to_thread(reconnect_mcp)
        return

    await with_spinner(tr(key="mcp.reconnecting"), reconnect_mcp)


async def _add_interactive() -> None:
    """Collect and persist one new stdio MCP server configuration"""
    sid = await overlays.ask_text(
        label=f"{tr(key='mcp.field_server_id')} ({tr(key='mcp.add_example')}):"
    )

    if not sid:
        return

    if get_server(server_id=sid) is not None:
        return

    command = await overlays.ask_text(label=f"{tr(key='mcp.field_command')}:")

    if not command:
        return

    args_raw = await overlays.ask_text(
        label=f"{tr(key='mcp.field_args')} ({tr(key='mcp.field_args_hint')}):"
    )

    if args_raw is None:
        return

    env_raw = await overlays.ask_text(
        label=f"{tr(key='mcp.field_env')} ({tr(key='mcp.field_env_hint')}):"
    )

    if env_raw is None:
        return

    env: dict[str, str] = {}

    for token in env_raw.split():
        if "=" in token:
            key, value = token.split("=", 1)
            env[key] = value

    if args_raw:
        args = args_raw.split()
    else:
        args = []

    add_server(
        cfg={
            "id": sid,
            "command": command,
            "args": args,
            "env": env,
            "transport": "stdio",
            "enabled": True,
        }
    )
    await _reconnect_all(silent=True)


async def _detail(sid: str) -> None:
    """Open actions and runtime details for one configured MCP server"""

    while True:
        cfg = get_server(server_id=sid)

        if cfg is None:
            return

        info_map = {
            info["id"]: info for info in MCPManager.instance().list_servers_info()
        }
        info = info_map.get(sid, {})
        enabled = bool(cfg.get("enabled", True))

        if enabled:
            status = str(info.get("status", "disconnected"))
            toggle_label = tr(key="mcp.disable")
            toggle_icon = "○"
            toggle_style = "warning"
        else:
            status = "off"
            toggle_label = tr(key="mcp.enable")
            toggle_icon = "●"
            toggle_style = "success"

        if status == "connected":
            status_style = "success"
        else:
            status_style = "muted"

        tools = list(info.get("tools", []))
        env = cfg.get("env") or {}
        facts = [
            facts_line(
                str(cfg.get("command", "")),
                " ".join(cfg.get("args", [])),
            )
        ]

        if env:
            facts.append(
                f"{tr(key='mcp.env_keys_label')} {', '.join(env.keys())}"
            )

        if info.get("error"):
            facts.append(f"{tr(key='mcp.error_label')} {info['error']}")

        if tools:
            if len(tools) > 12:
                suffix = " …"
            else:
                suffix = ""

            facts.append(
                f"{tr(key='mcp.tools_label')} ({len(tools)}): "
                f"{', '.join(tools[:12])}{suffix}"
            )

        choice = await card_menu(
            items=[
                {
                    "label": tr(key="mcp.reconnect"),
                    "hint": tr(key="mcp.reconnect_hint"),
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
                    "label": tr(key="api.delete"),
                    "hint": tr(key="api.delete_permanent"),
                    "icon": "✗",
                    "icon_style": "error",
                    "action": True,
                },
            ],
            title=sid,
            status=status,
            status_style=status_style,
            facts=facts,
        )

        if choice is None:
            return

        if choice == 0:
            await _reconnect_one(sid=sid)
            continue

        if choice == 1:
            set_enabled(server_id=sid, enabled=not enabled)
            await _reconnect_all(silent=True)
            continue

        if choice == 2 and await confirm_delete(
            question=tr(key="mcp.delete_q", name=sid)
        ):
            MCPManager.instance().disconnect(server_id=sid)

            for key in list(TOOL_REGISTRY):
                if key.startswith(f"mcp__{sid}__"):
                    TOOL_REGISTRY.pop(key, None)

            remove_server(server_id=sid)
            return


async def mcp_interactive() -> None:
    """Open the MCP server list and global actions"""

    while True:
        servers = list_servers()
        live = {
            info["id"]: info for info in MCPManager.instance().list_servers_info()
        }
        items: list[dict] = []

        for cfg in servers:
            sid = str(cfg["id"])
            icon, role, status = _status_of(cfg=cfg, info=live.get(sid, {}))
            items.append(
                {
                    "icon": icon,
                    "icon_style": role,
                    "label": sid,
                    "hint": f"{cfg.get('command', '')} {' '.join(cfg.get('args', []))}".strip(),
                    "badge": status,
                    "badge_style": role,
                }
            )

        items.append(
            {
                "label": tr(key="mcp.add_server"),
                "hint": tr(key="mcp.add_hint"),
                "action": True,
            }
        )
        items.append(
            {
                "label": tr(key="mcp.reconnect_all"),
                "hint": "",
                "action": True,
            }
        )

        if servers:
            facts = [f"{len(servers)} server(s)"]
        else:
            facts = [tr(key="mcp.no_servers"), tr(key="mcp.examples")]

        choice = await card_menu(
            items=items,
            title=tr(key="mcp.title"),
            facts=facts,
        )

        if choice is None:
            return

        if choice == len(servers):
            await _add_interactive()
            continue

        if choice == len(servers) + 1:
            await _reconnect_all()
            continue

        await _detail(sid=str(servers[choice]["id"]))