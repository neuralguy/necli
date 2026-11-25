from functools import partial

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.frontend_settings import PermissionDecisionValue, PermissionScope
from necli.interfaces.telegram.settings_panel import Button, SettingsPanel


async def show_tools(*, panel: SettingsPanel, services: FrontendServices, page: int = 0) -> None:
    """List tools and allow changing their availability"""
    render = partial(show_tools, panel=panel, services=services)

    async def toggle(*, name: str) -> None:
        """Flip one tool and refresh the current page"""
        services.tools.set_enabled(name=name, enabled=not services.tools.is_enabled(name=name))
        await render(page=page)

    async def detail(*, tool: dict[str, object]) -> None:
        """Show tool information before changing availability"""
        name = str(tool["name"])
        status = panel.status(enabled=services.tools.is_enabled(name=name))
        await panel.show(title=name, detail=str(tool.get("description", "")), buttons=[(f"⚙ {name}: {status}", partial(toggle, name=name))], back=partial(render, page=page))

    buttons = [(f"🛠 {tool['name']}: {panel.status(enabled=bool(tool['enabled']))}", partial(detail, tool=tool)) for tool in services.tools.list_tools(configurable_only=True)]
    await panel.show(title=panel.t(key="tools.title"), detail=panel.t(key="tgm.tools_guide"), buttons=buttons, back="menu:settings", page=page, layout=render)


async def show_permissions(*, panel: SettingsPanel, services: FrontendServices, page: int = 0) -> None:
    """Expose scoped rules for individual tools and the bulk permission actions"""
    permissions = services.permissions

    if permissions is None:
        raise RuntimeError("Permission service is not configured")

    names = [str(tool["name"]) for tool in services.tools.list_tools() if tool["name"] not in {"finish", "compress_history", "poll"}]
    t = panel.t
    render = partial(show_permissions, panel=panel, services=services)
    back = partial(render, page=page)

    async def allow_all(*, scope: PermissionScope) -> None:
        """Override existing rules for all catalog tools"""
        for name in ("*", *names):
            permissions.set_decision(tool=name, decision="allow", scope=scope)

        await back()

    async def choose_scope() -> None:
        """Offer the same bulk scopes as the terminal menu"""
        buttons: list[Button] = []

        for scope in ("session", "process", "forever"):
            buttons.append((f"🔐 {t(key=f'perms.scope_{scope}')}", partial(allow_all, scope=scope)))

        await panel.show(title=t(key="perms.allow_all_title"), buttons=buttons, back=back)

    async def reset_all() -> None:
        """Clear saved decisions and refresh the list"""
        permissions.reset_all()
        await back()

    async def detail(*, name: str) -> None:
        """Show the current decision and the available per-tool rules"""
        reopen = partial(detail, name=name)

        async def set_rule(*, decision: PermissionDecisionValue, scope: PermissionScope) -> None:
            """Save one decision for the selected tool"""
            permissions.set_decision(tool=name, decision=decision, scope=scope)
            await reopen()

        async def reset_tool() -> None:
            """Remove the selected tool rule"""
            permissions.reset_tool(tool=name)
            await reopen()

        options = (("allow", "session"), ("allow", "process"), ("allow", "forever"), ("deny", "session"), ("deny", "forever"))
        buttons = [(f"🔐 {t(key=f'perms.{decision}_{scope}_long')}", partial(set_rule, decision=decision, scope=scope)) for decision, scope in options]
        buttons.append((f"↺ {t(key='perms.reset_one')}", reset_tool))
        status = permissions.get_decision(tool=name)
        scope = permissions.get_scope(tool=name)

        if scope is not None:
            status = f"{status} · {t(key=f'perms.scope.{scope}')}"

        await panel.show(title=name, detail=status, buttons=buttons, back=back)

    buttons = [(t(key="perms.allow_all"), choose_scope), (t(key="perms.reset_all"), partial(panel.confirm, title=t(key="perms.reset_q"), action=reset_all, back=back))]
    buttons.extend((f"🔐 {name}: {permissions.get_decision(tool=name)}", partial(detail, name=name)) for name in names)
    await panel.show(title=t(key="perms.title"), detail=t(key="tgm.permissions_guide"), buttons=buttons, back="menu:settings", page=page, layout=render)
