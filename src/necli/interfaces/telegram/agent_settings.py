from functools import partial

from necli.application.agent.subagents.roles import ROLE_TOOLS
from necli.application.frontend.dependencies import FrontendServices
from necli.application.presets.service import AgentPresetService
from necli.core.models.workspace import AgentPreset
from necli.interfaces.telegram.model_settings import choose_model
from necli.interfaces.telegram.settings_panel import Action, Button, SettingsPanel


def _label(*, panel: SettingsPanel, preset: AgentPreset) -> str:
    """Keep user names and localize built-in roles"""
    if preset.system:
        return f"{panel.t(key=f'presets.role_{preset.name}')} ({preset.name})"

    return preset.name


async def _preset_detail(*, panel: SettingsPanel, services: FrontendServices, service: AgentPresetService, name: str, back: Action) -> None:
    """Edit model, effort, allowed tools, and user role instructions"""
    preset = service.load(name=name)

    if preset is None:
        await back()
        return

    t = panel.t
    reopen = partial(_preset_detail, panel=panel, services=services, service=service, name=name, back=back)

    async def model(*, provider_id: str | None, model_id: str | None) -> None:
        """Set explicit or default model routing"""
        service.configure(name=name, model=model_id, provider=provider_id, effort=preset.effort, tools=preset.tools)
        await reopen()

    async def set_effort(*, effort: str) -> None:
        """Set the requested effort without changing model or tools"""
        service.configure(name=name, model=preset.model, effort=effort, tools=preset.tools)
        await reopen()

    async def efforts() -> None:
        """Display available effort levels"""
        buttons = [(f"🧠 {t(key=f'params.effort_{effort}')}", partial(set_effort, effort=effort)) for effort in ("default", "low", "medium", "high", "xhigh", "max")]
        await panel.show(title=t(key="params.reasoning_effort_title"), buttons=buttons, back=reopen)

    async def tools(*, page: int = 0) -> None:
        """Toggle tools shared by the configurable subagent roles"""
        current = service.load(name=name)

        if current is None:
            await back()
            return

        enabled = set(ROLE_TOOLS[current.base])

        if current.tools is not None:
            enabled = set(current.tools)

        async def toggle(*, tool: str) -> None:
            """Apply one change to the role's tool selection"""
            service.configure(name=name, model=current.model, effort=current.effort, tools=tuple(sorted(enabled ^ {tool})))
            await tools(page=page)

        async def reset() -> None:
            """Restore the role's default tools"""
            service.configure(name=name, model=current.model, effort=current.effort, tools=None)
            await tools(page=page)

        buttons: list[Button] = [(f"↺ {t(key='tgm.settings_default_tools')}", reset)]
        descriptors = sorted(services.tools.catalog.all_descriptors(), key=lambda descriptor: descriptor.name)

        for descriptor in descriptors:
            tool = descriptor.name

            if descriptor.policy.allowed_roles and tool not in {"plan", "poll", "subagent"}:
                buttons.append((f"🛠 {tool}: {panel.status(enabled=tool in enabled)}", partial(toggle, tool=tool)))

        await panel.show(title=t(key="presets.tools"), buttons=buttons, back=reopen, page=page, layout=tools)

    async def edit() -> None:
        """Replace the editable text while preserving execution settings"""
        description = await panel.ask(prompt=t(key="presets.description_prompt"))

        if description is None:
            return

        body = await panel.ask(prompt=t(key="tgm.settings_instructions"))

        if body is None:
            return

        current = service.load(name=name)

        if current is None or current.system:
            raise ValueError(name)

        service.create(name=name, description=description, body=body, model=current.model, provider=current.provider, base=current.base, effort=current.effort, tools=current.tools)
        await reopen()

    async def remove() -> None:
        """Remove a user preset after confirmation"""
        service.remove(name=name)
        await back()

    route = preset.model or t(key="presets.model_default")

    if preset.provider and preset.model:
        route = f"{preset.provider}/{preset.model}"

    title = t(key="presets.model_prompt")
    buttons = [
        (f"🤖 {title} {route}", partial(choose_model, panel=panel, services=services, title=title, select=model, back=reopen, default=t(key="presets.model_default"))),
        (f"🧠 {t(key='params.reasoning_effort_title')}: {t(key=f'params.effort_{preset.effort}')}", efforts),
        (f"🛠 {t(key='presets.tools')}", tools),
    ]
    detail = t(key=f"presets.role_{name}_description")

    if not preset.system:
        detail = f"{preset.description}\n\n{preset.body}"
        buttons.extend([
            (f"✏ {t(key='presets.edit')}", edit),
            (f"🗑 {t(key='api.delete')}", partial(panel.confirm, title=t(key="presets.delete_confirm", name=name), action=remove, back=reopen)),
        ])

    await panel.show(title=_label(panel=panel, preset=preset), detail=detail, buttons=buttons, back=back)


async def show_agents(*, panel: SettingsPanel, services: FrontendServices) -> None:
    """Show system and user agent presets in separate catalogs"""
    service = services.presets

    if service is None:
        raise RuntimeError("Agent preset service is not configured")

    t = panel.t
    back = partial(show_agents, panel=panel, services=services)

    async def group(*, system: bool, page: int = 0) -> None:
        """Render one class of agent presets"""
        render = partial(group, system=system)
        catalog = partial(render, page=page)

        async def create(*, base: str) -> None:
            """Collect a new role's name, description and instructions"""
            name = await panel.ask(prompt=t(key="presets.role_prompt"))

            if name is None:
                return

            if name in ROLE_TOOLS or service.load(name=name) is not None:
                raise ValueError(t(key="presets.name_reserved"))

            description = await panel.ask(prompt=t(key="presets.description_prompt"))

            if description is None:
                return

            body = await panel.ask(prompt=t(key="tgm.settings_instructions"))

            if body is None:
                return

            if service.load(name=name) is not None:
                raise ValueError(t(key="presets.name_reserved"))

            preset = service.create(name=name, description=description, body=body, base=base)
            await _preset_detail(panel=panel, services=services, service=service, name=preset.name, back=catalog)

        async def choose_base() -> None:
            """Choose the base role before editing text"""
            buttons = [(f"🤖 {t(key=f'presets.role_{base}')}", partial(create, base=base)) for base in ("scout", "implement", "verify")]
            await panel.show(title=t(key="presets.base"), buttons=buttons, back=catalog)

        buttons: list[Button] = []
        title = t(key="presets.system")

        if not system:
            title = t(key="presets.user")
            buttons.append((f"➕ {t(key='presets.create')}", choose_base))

        for preset in service.list():
            if preset.system == system:
                buttons.append((f"🤖 {_label(panel=panel, preset=preset)}", partial(_preset_detail, panel=panel, services=services, service=service, name=preset.name, back=catalog)))

        await panel.show(title=title, buttons=buttons, back=back, page=page, layout=render)

    buttons = [(f"🤖 {t(key='presets.system')}", partial(group, system=True)), (f"👤 {t(key='presets.user')}", partial(group, system=False))]
    await panel.show(title=t(key="presets.title"), detail=t(key="tgm.agents_guide"), buttons=buttons, back="menu:settings")
