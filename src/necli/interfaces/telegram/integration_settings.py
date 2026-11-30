import asyncio
import json
from functools import partial

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.telegram.settings_panel import Button, SettingsPanel


async def show_integrations(*, panel: SettingsPanel, services: FrontendServices, kind: str, page: int = 0) -> None:
    """Manage configured MCP or LSP servers through the integration service"""
    service = services.integrations
    t = panel.t
    render = partial(show_integrations, panel=panel, services=services, kind=kind)
    back = partial(render, page=page)

    async def add_mcp(*, transport: str) -> None:
        """Collect the selected transport's connection fields"""
        server_id = await panel.ask(prompt=t(key="mcp.field_server_id"))

        if not server_id:
            return

        if service.mcp_config(server_id=server_id) is not None:
            raise ValueError(server_id)

        cfg = {"id": server_id, "transport": transport, "enabled": True}

        if transport == "http":
            url = await panel.ask(prompt=t(key="mcp.field_url"))

            if not url:
                return

            raw_headers = await panel.ask(prompt=t(key="mcp.field_headers"), optional=True)

            if raw_headers is None:
                return

            cfg["url"] = url

            if raw_headers:
                cfg["headers"] = json.loads(raw_headers)
        else:
            command = await panel.ask(prompt=t(key="mcp.field_command"))

            if not command:
                return

            args = await panel.ask(prompt=f"{t(key='mcp.field_args')} ({t(key='mcp.field_args_hint')})", optional=True)

            if args is None:
                return

            raw_env = await panel.ask(prompt=f"{t(key='mcp.field_env')} ({t(key='mcp.field_env_hint')})", optional=True)

            if raw_env is None:
                return

            env = dict(token.split("=", 1) for token in raw_env.split() if "=" in token)
            cfg.update(command=command, args=args.split(), env=env)

        service.add_mcp_config(cfg=cfg)
        await asyncio.to_thread(service.reconnect_mcp, server_id=server_id)
        await back()

    async def choose_transport() -> None:
        """Offer the supported MCP transports before collecting fields"""
        await panel.show(title=t(key="mcp.transport"), buttons=[("stdio", partial(add_mcp, transport="stdio")), ("HTTP", partial(add_mcp, transport="http"))], back=back)

    async def toggle_diagnostics() -> None:
        """Change the automatic LSP diagnostics preference"""
        service.set_auto_diagnostics(enabled=not service.auto_diagnostics())
        await back()

    async def stop_lsp() -> None:
        """Stop the running LSP servers without changing configuration"""
        await asyncio.to_thread(service.stop_lsp)
        await back()

    async def detail(*, config: dict) -> None:
        """Display a server's connection target and lifecycle actions"""
        server_id = str(config["id"])
        enabled = config.get("enabled", True)

        async def toggle() -> None:
            """Apply a new enabled state to both config and runtime"""
            if kind == "mcp":
                service.set_mcp_enabled(server_id=server_id, enabled=not enabled)

                if enabled:
                    await asyncio.to_thread(service.disconnect_mcp, server_id=server_id)
                else:
                    await asyncio.to_thread(service.reconnect_mcp, server_id=server_id)
            else:
                service.set_lsp_enabled(server_id=server_id, enabled=not enabled)
                await asyncio.to_thread(service.restart_lsp, server_id=server_id)

            await back()

        async def remove() -> None:
            """Stop and delete the selected server"""
            if kind == "mcp":
                await asyncio.to_thread(service.disconnect_mcp, server_id=server_id)
                service.remove_mcp_config(server_id=server_id)
            else:
                service.remove_lsp_config(server_id=server_id)
                await asyncio.to_thread(service.stop_lsp, server_id=server_id)
                await asyncio.to_thread(service.restart_lsp)

            await back()

        status = panel.status(enabled=enabled)
        connection = config.get("url", "")

        if config.get("transport", "stdio") == "stdio":
            connection = f"{config.get('command', '')} {' '.join(config.get('args', []))}".strip()

        buttons = [
            (f"⚙ {server_id}: {status}", toggle),
            (f"🗑 {t(key='api.delete')}", partial(panel.confirm, title=t(key="integrations.delete_selected_q", n=1), action=remove, back=partial(detail, config=config))),
        ]
        await panel.show(title=server_id, detail=connection, buttons=buttons, back=back)

    buttons: list[Button] = []

    if kind == "mcp":
        configs = service.mcp_configs()
        buttons.append((f"➕ {t(key='mcp.add_server')}", choose_transport))
    else:
        configs = service.lsp_configs()
        diagnostics = panel.status(enabled=service.auto_diagnostics())
        buttons.extend([(f"⚙ {t(key='lsp.auto_diag')}: {diagnostics}", toggle_diagnostics), (f"⏹ {t(key='lsp.stop_all')}", stop_lsp)])

    for config in configs:
        status = panel.status(enabled=config.get("enabled", True))
        buttons.append((f"🔌 {config['id']}: {status}", partial(detail, config=config)))

    await panel.show(title=t(key=f"{kind}.title"), detail=t(key=f"tgm.{kind}_guide"), buttons=buttons, back="menu:settings", page=page, layout=render)
