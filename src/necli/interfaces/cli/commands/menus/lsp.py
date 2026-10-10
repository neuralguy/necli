from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.application.integrations.service import IntegrationService
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _fmt_rss(kb: int | None) -> str:
    """Format resident memory reported in kilobytes for display"""
    if not kb:
        return ""

    if kb < 1024:
        return f"{kb} KB"

    return f"{kb / 1024:.0f} MB"


def _status_of(cfg: dict, live_for_cfg: list[dict], *, ui: UiDependencies) -> tuple[str, str, str]:
    """Return icon, color role, and status text for one server configuration"""
    if not cfg.get("enabled", True):
        return "○", "muted", ui.localization.t(key="lsp.status_off")

    connected = [value for value in live_for_cfg if value.get("status") == "connected"]
    errored = [value for value in live_for_cfg if value.get("status") == "error"]
    if connected:
        rss = _fmt_rss(kb=sum(int(value.get("rss_kb") or 0) for value in connected))
        text = ui.localization.t(key="lsp.status_running", n=len(connected))
        return "●", "success", facts_line(text, rss)

    if errored:
        return (
            "✗",
            "error",
            ui.localization.t(key="lsp.status_error", msg=str(errored[0].get("error", ""))[:40]),
        )

    return "·", "dim", ui.localization.t(key="lsp.status_lazy")


async def _detail(
    *, service: IntegrationService, server_id: str, shell: Shell, ui: UiDependencies
) -> None:
    """Open actions and runtime details for one configured server"""
    while True:
        cfg = next((item for item in service.lsp_configs() if item.get("id") == server_id), None)
        if cfg is None:
            return

        live = [value for value in service.lsp_status() if value["id"].startswith(f"{server_id}@")]
        enabled = bool(cfg.get("enabled", True))
        facts = [
            facts_line(
                f"{ui.localization.t(key='lsp.label_command')} {cfg.get('command', '')}",
                " ".join(cfg.get("args", [])),
            ),
            f"{ui.localization.t(key='lsp.label_extensions')} {', '.join(cfg.get('extensions', []))}",
        ]
        if live:
            facts.extend(
                facts_line(
                    str(value["id"]),
                    f"pid={value.get('pid')}",
                    f"rss={_fmt_rss(kb=value.get('rss_kb'))}",
                    f"status={value['status']}",
                    str(value.get("error") or ""),
                )
                for value in live
            )
        else:
            facts.append(ui.localization.t(key="lsp.not_running_lazy"))

        if enabled:
            toggle_label, toggle_icon, toggle_style = (
                ui.localization.t(key="mcp.disable"),
                "○",
                "warning",
            )
            status, status_style = ui.localization.t(key="lsp.status_on"), "success"
        else:
            toggle_label, toggle_icon, toggle_style = (
                ui.localization.t(key="mcp.enable"),
                "●",
                "success",
            )
            status, status_style = ui.localization.t(key="lsp.status_off"), "muted"

        choice = await card_menu(
            items=[
                {
                    "label": toggle_label,
                    "hint": ui.localization.t(key="lsp.enable_hint"),
                    "icon": toggle_icon,
                    "icon_style": toggle_style,
                    "action": True,
                },
                {
                    "label": ui.localization.t(key="lsp.restart"),
                    "hint": ui.localization.t(key="lsp.restart_hint"),
                    "icon": "↻",
                    "icon_style": "accent",
                    "action": True,
                },
                {
                    "label": ui.localization.t(key="api.delete"),
                    "hint": ui.localization.t(key="lsp.delete_from_config"),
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
            service.set_lsp_enabled(server_id=server_id, enabled=not enabled)
            service.restart_lsp(server_id=server_id)
            continue

        if choice == 1:
            service.restart_lsp(server_id=server_id)
            continue

        if choice == 2 and await confirm_delete(
            question=ui.localization.t(key="lsp.delete_q", name=server_id), shell=shell, ui=ui
        ):
            service.remove_lsp_config(server_id=server_id)
            service.stop_lsp(server_id=server_id)
            service.restart_lsp()
            return


async def lsp_interactive(
    *, service: IntegrationService, services: FrontendServices, shell: Shell, ui: UiDependencies
) -> None:
    """Open the language-server list and global actions"""
    while True:
        servers = service.lsp_configs()
        live = service.lsp_status()
        auto_diagnostics = service.auto_diagnostics()
        items = []
        for cfg in servers:
            server_id = str(cfg.get("id", "?"))
            server_live = [value for value in live if value["id"].startswith(f"{server_id}@")]
            icon, role, status = _status_of(cfg=cfg, live_for_cfg=server_live, ui=ui)
            items.append(
                {
                    "icon": icon,
                    "icon_style": role,
                    "label": server_id,
                    "hint": facts_line(
                        str(cfg.get("command", "")), " ".join(cfg.get("extensions", []))
                    ),
                    "badge": status,
                    "badge_style": role,
                }
            )

        if auto_diagnostics:
            auto_icon, auto_style = "☑", "success"
        else:
            auto_icon, auto_style = "☐", "dim"
        items.extend(
            [
                {
                    "icon": auto_icon,
                    "icon_style": auto_style,
                    "label": ui.localization.t(key="lsp.auto_diag"),
                    "hint": ui.localization.t(key="lsp.auto_diag_hint"),
                    "action": True,
                },
                {
                    "icon": " ",
                    "label": ui.localization.t(key="lsp.stop_all"),
                    "hint": ui.localization.t(key="lsp.stop_all_hint"),
                    "action": True,
                },
            ]
        )
        if servers:
            facts = [f"{len(servers)} server(s)"]
        else:
            facts = [ui.localization.t(key="lsp.no_servers")]
        choice = await card_menu(
            items=items, shell=shell, ui=ui, title=ui.localization.t(key="lsp.title"), facts=facts
        )
        if choice is None:
            return

        if choice == len(servers):
            service.set_auto_diagnostics(enabled=not auto_diagnostics)
            continue

        if choice == len(servers) + 1:
            service.stop_lsp()
            continue

        server_id = servers[choice].get("id")
        if server_id is not None:
            await _detail(service=service, server_id=str(server_id), shell=shell, ui=ui)
