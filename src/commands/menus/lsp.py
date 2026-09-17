"""Manage configured language servers and their live processes through command menus

Functions:
    _fmt_rss: Formats resident memory reported in kilobytes for display
    _status_of: Returns icon, color role, and status text for one server configuration
    _reload_configs: Reloads persisted server configurations into the live manager
    _stop_for_sid: Disconnects every live process belonging to one configured server
    _stop_all: Disconnects every live language-server process and reloads configuration
    _detail: Opens actions and runtime details for one configured server
    lsp_interactive: Opens the language-server list and global actions
"""

from apis.lsp_client import LSPManager
from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from config.lsp import (
    get_auto_diagnostics,
    list_servers,
    remove_server,
    set_auto_diagnostics,
    set_enabled,
)


def _fmt_rss(kb: int | None) -> str:
    """Format resident memory reported in kilobytes for display"""

    if not kb:
        return ""

    if kb < 1024:
        return f"{kb} KB"

    return f"{kb / 1024:.0f} MB"


def _status_of(cfg: dict, live_for_cfg: list[dict]) -> tuple[str, str, str]:
    """Return icon, color role, and status text for one server configuration"""

    if not cfg.get("enabled", True):
        return "○", "muted", tr(key="lsp.status_off")

    connected = [value for value in live_for_cfg if value.get("status") == "connected"]
    errored = [value for value in live_for_cfg if value.get("status") == "error"]

    if connected:
        rss = _fmt_rss(
            kb=sum(int(value.get("rss_kb") or 0) for value in connected)
        )
        text = tr(key="lsp.status_running", n=len(connected))
        return "●", "success", facts_line(text, rss)

    if errored:
        return (
            "✗",
            "error",
            tr(
                key="lsp.status_error",
                msg=str(errored[0].get("error", ""))[:40],
            ),
        )

    return "·", "dim", tr(key="lsp.status_lazy")


def _reload_configs() -> None:
    """Reload persisted server configurations into the live manager"""
    LSPManager.instance().init_from_configs(configs=list_servers())


def _stop_for_sid(sid: str) -> None:
    """Disconnect every live process belonging to one configured server"""
    manager = LSPManager.instance()

    for key in list(manager.servers):
        if key.startswith(f"{sid}@"):
            manager.disconnect_by_key(key=key)


def _stop_all() -> None:
    """Disconnect every live language-server process and reload configuration"""
    manager = LSPManager.instance()

    for key in list(manager.servers):
        manager.disconnect_by_key(key=key)

    _reload_configs()


async def _detail(sid: str) -> None:
    """Open actions and runtime details for one configured server"""

    while True:
        cfg = next((item for item in list_servers() if item.get("id") == sid), None)

        if cfg is None:
            return

        live_for_cfg = [
            value
            for value in LSPManager.instance().list_servers_info()
            if value["id"].startswith(f"{sid}@")
        ]
        enabled = bool(cfg.get("enabled", True))
        facts = [
            facts_line(
                f"{tr(key='lsp.label_command')} {cfg.get('command', '')}",
                " ".join(cfg.get("args", [])),
            ),
            f"{tr(key='lsp.label_extensions')} {', '.join(cfg.get('extensions', []))}",
        ]

        if live_for_cfg:
            facts.extend(
                facts_line(
                    str(value["id"]),
                    f"pid={value.get('pid')}",
                    f"rss={_fmt_rss(kb=value.get('rss_kb'))}",
                    f"status={value['status']}",
                    str(value.get("error") or ""),
                )
                for value in live_for_cfg
            )
        else:
            facts.append(tr(key="lsp.not_running_lazy"))

        if enabled:
            toggle_label = tr(key="mcp.disable")
            toggle_icon = "○"
            toggle_style = "warning"
            status = tr(key="lsp.status_on")
            status_style = "success"
        else:
            toggle_label = tr(key="mcp.enable")
            toggle_icon = "●"
            toggle_style = "success"
            status = tr(key="lsp.status_off")
            status_style = "muted"

        choice = await card_menu(
            items=[
                {
                    "label": toggle_label,
                    "hint": tr(key="lsp.enable_hint"),
                    "icon": toggle_icon,
                    "icon_style": toggle_style,
                    "action": True,
                },
                {
                    "label": tr(key="lsp.restart"),
                    "hint": tr(key="lsp.restart_hint"),
                    "icon": "↻",
                    "icon_style": "accent",
                    "action": True,
                },
                {
                    "label": tr(key="api.delete"),
                    "hint": tr(key="lsp.delete_from_config"),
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
            set_enabled(server_id=sid, enabled=not enabled)

            if enabled:
                _stop_for_sid(sid=sid)
            else:
                _reload_configs()

            continue

        if choice == 1:
            _stop_for_sid(sid=sid)
            _reload_configs()
            continue

        if choice == 2 and await confirm_delete(
            question=tr(key="lsp.delete_q", name=sid)
        ):
            _stop_for_sid(sid=sid)
            remove_server(server_id=sid)
            _reload_configs()
            return


async def lsp_interactive() -> None:
    """Open the language-server list and global actions"""

    while True:
        servers = list_servers()
        live = LSPManager.instance().list_servers_info()
        auto_diagnostics = get_auto_diagnostics()
        items: list[dict] = []

        for cfg in servers:
            sid = str(cfg.get("id", "?"))
            live_for_cfg = [
                value for value in live if value["id"].startswith(f"{sid}@")
            ]
            icon, role, status = _status_of(cfg=cfg, live_for_cfg=live_for_cfg)
            items.append(
                {
                    "icon": icon,
                    "icon_style": role,
                    "label": sid,
                    "hint": facts_line(
                        str(cfg.get("command", "")),
                        " ".join(cfg.get("extensions", [])),
                    ),
                    "badge": status,
                    "badge_style": role,
                }
            )

        if auto_diagnostics:
            auto_icon = "☑"
            auto_style = "success"
        else:
            auto_icon = "☐"
            auto_style = "dim"

        items.append(
            {
                "icon": auto_icon,
                "icon_style": auto_style,
                "label": tr(key="lsp.auto_diag"),
                "hint": tr(key="lsp.auto_diag_hint"),
                "action": True,
            }
        )
        items.append(
            {
                "icon": " ",
                "label": tr(key="lsp.stop_all"),
                "hint": tr(key="lsp.stop_all_hint"),
                "action": True,
            }
        )

        if servers:
            facts = [f"{len(servers)} server(s)"]
        else:
            facts = [tr(key="lsp.no_servers")]

        choice = await card_menu(
            items=items,
            title=tr(key="lsp.title"),
            facts=facts,
        )

        if choice is None:
            return

        if choice == len(servers):
            set_auto_diagnostics(enabled=not auto_diagnostics)
            continue

        if choice == len(servers) + 1:
            _stop_all()
            continue

        sid = servers[choice].get("id")

        if sid is not None:
            await _detail(sid=str(sid))