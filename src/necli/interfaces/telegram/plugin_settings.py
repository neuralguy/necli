import asyncio
from functools import partial

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.telegram import IncomingMessage
from necli.interfaces.telegram.settings_panel import Action, Button, SettingsPanel
from necli.interfaces.telegram.view_helpers import escape_html


async def show_plugins(*, panel: SettingsPanel, services: FrontendServices, page: int = 0) -> None:
    """Manage installed plugins, marketplace sources, and plugin instructions"""
    manager = services.plugins

    if manager is None:
        raise RuntimeError("Plugin manager is not configured")

    t = panel.t
    render = partial(show_plugins, panel=panel, services=services)
    back = partial(render, page=page)

    async def apply(*, action, refresh: Action, deactivate: str | None = None) -> None:
        """Run a package operation and refresh skills and MCP integrations"""
        await asyncio.to_thread(action)

        if deactivate is not None:
            skills = services.runtime.agent_run.context.skills

            for name in list(skills.state.active):
                if name.startswith(f"{deactivate}:"):
                    skills.deactivate(name=name)

        await asyncio.to_thread(services.integrations.reconnect_mcp)
        await refresh()

    async def direct_install() -> None:
        """Install from the source supplied in chat"""
        source = await panel.ask(prompt=t(key="plugin.source"))

        if source:
            await apply(action=partial(manager.install, source=source), refresh=back)

    async def marketplaces(*, page: int = 0) -> None:
        """List available marketplaces and add new sources"""
        catalog = partial(marketplaces, page=page)

        async def add() -> None:
            """Persist one marketplace source"""
            source = await panel.ask(prompt=t(key="plugin.source"))

            if source:
                await asyncio.to_thread(manager.add_marketplace, source=source)
                await catalog()

        async def browse(*, market: dict, page: int = 0) -> None:
            """Discover packages and expose removal of the selected marketplace"""
            name = market["name"]
            entries = await asyncio.to_thread(manager.discover, name=name)
            reopen = partial(browse, market=market, page=page)

            async def remove() -> None:
                """Remove the marketplace without uninstalling its plugins"""
                await asyncio.to_thread(manager.remove_marketplace, name=name)
                await catalog()

            async def package(*, entry: dict) -> None:
                """Show metadata and offer installation of a marketplace package"""
                source = f"{entry['name']}@{name}"
                detail = f"{entry.get('description', '')}\n\n{t(key='plugin.repository')}: {market['source']}"

                if entry.get("version"):
                    detail += f"\n{t(key='plugin.version')}: {entry['version']}"

                await panel.show(title=source, detail=detail, buttons=[(f"⬇ {t(key='plugin.install')}", partial(apply, action=partial(manager.install, source=source), refresh=reopen))], back=reopen)

            buttons: list[Button] = [(f"🗑 {t(key='plugin.marketplace_remove')}", partial(panel.confirm, title=f"{t(key='plugin.marketplace_remove')}: {name}", action=remove, back=reopen))]
            buttons.extend((f"🧩 {entry['name']}", partial(package, entry=entry)) for entry in entries)
            await panel.show(title=name, detail=market["source"], buttons=buttons, back=catalog, page=page)

        entries = await asyncio.to_thread(manager.marketplaces)
        buttons: list[Button] = [(f"➕ {t(key='plugin.marketplace_add')}", add)]
        buttons.extend((f"🧩 {market['name']}", partial(browse, market=market)) for market in entries)
        await panel.show(title=t(key="plugin.marketplaces"), buttons=buttons, back=back, page=page)

    async def detail(*, name: str) -> None:
        """Expose lifecycle actions and enabled instructions for one plugin"""
        entries = await asyncio.to_thread(manager.list)
        entry = next((item for item in entries if item["name"] == name), None)

        if entry is None:
            await back()
            return

        reopen = partial(detail, name=name)

        async def instructions() -> None:
            """Display available instructions and submit a selection as an agent turn"""
            skills = services.runtime.agent_run.context.skills
            entries = [skill for skill in skills.list() if skill.name.startswith(f"{name}:")]

            async def run(*, instruction: str) -> None:
                """Submit the selected plugin instruction through the normal queue"""
                skill = services.runtime.agent_run.context.skills.load(name=instruction)
                queue = panel.bridge.incoming_queue
                chat_id = panel.bridge.chat_id

                if skill is None or queue is None or chat_id is None:
                    raise ValueError(instruction)

                text = skill.body.replace("$ARGUMENTS", "").strip()

                if not text:
                    raise ValueError(instruction)

                message_id = await panel.bridge.send_immediate(text=f"▶ {escape_html(value=instruction)}")
                queue.put_nowait(IncomingMessage(text=text, chat_id=chat_id, user_id=0, username="", message_id=message_id))
                await reopen()

            buttons = [(f"▶ {skill.name}", partial(run, instruction=skill.name)) for skill in entries]
            info = ""

            if not entries:
                info = t(key="plugin.no_instructions")

            await panel.show(title=t(key="plugin.run"), detail=info, buttons=buttons, back=reopen)

        enabled = entry["enabled"]
        toggle = "enable"
        deactivate = None

        if enabled:
            toggle = "disable"
            deactivate = name

        buttons: list[Button] = [
            (f"▶ {t(key='plugin.run')}", instructions),
            (f"⚙ {t(key=f'plugin.{toggle}')}", partial(apply, action=partial(manager.set_enabled, name=name, enabled=not enabled), refresh=reopen, deactivate=deactivate)),
            (f"🔄 {t(key='plugin.update')}", partial(apply, action=partial(manager.update, name=name), refresh=reopen, deactivate=name)),
            (f"🗑 {t(key='plugin.remove')}", partial(panel.confirm, title=f"{t(key='plugin.remove')}: {name}", action=partial(apply, action=partial(manager.remove, name=name), refresh=back, deactivate=name), back=reopen)),
        ]
        await panel.show(title=name, detail=f"{entry['version']} · {entry['source']}\n\n{entry['description']}", buttons=buttons, back=back)

    entries = await asyncio.to_thread(manager.list)
    buttons: list[Button] = [(f"⬇ {t(key='plugin.install')}", direct_install), (f"🧩 {t(key='plugin.marketplaces')}", marketplaces)]
    buttons.extend((f"🧩 {entry['name']}: {panel.status(enabled=entry['enabled'])}", partial(detail, name=entry['name'])) for entry in entries)
    await panel.show(title=t(key="plugin.title"), detail=t(key="tgm.plugins_guide"), buttons=buttons, back="menu:settings", page=page, layout=render)
