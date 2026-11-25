from functools import partial

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.telegram.settings_panel import Button, SettingsPanel


async def show_skills(*, panel: SettingsPanel, services: FrontendServices, page: int = 0) -> None:
    """Manage skills in the current agent run"""
    service = services.runtime.agent_run.context.skills
    t = panel.t
    render = partial(show_skills, panel=panel, services=services)
    back = partial(render, page=page)

    async def save(*, name: str, editing: bool = False) -> None:
        """Collect editable skill metadata and instructions as separate fields"""
        description = await panel.ask(prompt=t(key="skills.field_description"))

        if description is None:
            return

        body = await panel.ask(prompt=t(key="tgm.settings_instructions"))

        if body is None:
            return

        current = service.load(name=name)

        if editing:
            if current is None or not service.is_user(skill=current):
                raise ValueError(name)

        elif current is not None:
            raise ValueError(name)

        skill = service.create(name=name, description=description or name, body=body)

        if editing and service.is_active(name=skill.name):
            service.activate(name=skill.name)

        await detail(name=skill.name)

    async def create() -> None:
        """Start a user skill form"""
        name = await panel.ask(prompt=t(key="skills.field_name"))

        if name:
            if service.load(name=name) is not None:
                raise ValueError(name)

            await save(name=name)

    async def detail(*, name: str) -> None:
        """Show the skill's instructions and actions"""
        skill = service.load(name=name)

        if skill is None:
            await back()
            return

        active = service.is_active(name=name)
        reopen = partial(detail, name=name)

        async def toggle() -> None:
            """Apply activation to the current session and refresh the card"""
            if service.is_active(name=name):
                service.deactivate(name=name)
            else:
                service.activate(name=name)

            await reopen()

        async def remove() -> None:
            """Delete a user skill after confirmation"""
            service.remove(name=name)
            await back()

        label = t(key="skills.toggle_enable")

        if active:
            label = t(key="skills.toggle_disable")

        buttons: list[Button] = [(f"⚙ {label}", toggle)]

        if service.is_user(skill=skill):
            buttons.extend([
                (f"✏ {t(key='presets.edit')}", partial(save, name=name, editing=True)),
                (f"🗑 {t(key='api.delete')}", partial(panel.confirm, title=t(key="skills.delete_q", name=name), action=remove, back=reopen)),
            ])

        await panel.show(title=name, detail=f"{skill.description}\n\n{skill.body}", buttons=buttons, back=back)

    buttons: list[Button] = [(t(key="skills.create"), create)]
    buttons.extend((f"📚 {skill.name}: {panel.status(enabled=service.is_active(name=skill.name))}", partial(detail, name=skill.name)) for skill in service.list())
    await panel.show(title=t(key="skills.title"), detail=t(key="tgm.skills_guide"), buttons=buttons, back="menu:settings", page=page, layout=render)
