from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.agent.subagents.roles import ROLE_TOOLS
from necli.application.frontend.dependencies import FrontendServices
from necli.application.presets.service import AgentPresetService
from necli.application.tools.service import ToolService
from necli.core.models.providers import ModelConfigurationView
from necli.core.models.workspace import AgentPreset
from necli.interfaces.cli.commands.menus._editor import editor_command, open_in_editor
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete
from necli.interfaces.cli.commands.menus.helpers import _available_models
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.menu import select_api_model_menu

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _preset_labels(*, preset: AgentPreset, ui: UiDependencies) -> tuple[str, str]:
    """Localize system role labels while preserving user-authored metadata"""
    if preset.system:
        return (
            f"{ui.localization.t(key=f'presets.role_{preset.name}')} ({preset.name})",
            ui.localization.t(key=f"presets.role_{preset.name}_description"),
        )

    return preset.name, preset.description


async def _preset_create_interactive(*, service: AgentPresetService, shell: Shell, ui: UiDependencies) -> None:
    """Create a user role with an explicit base contract"""
    def validate_name(value: str) -> str | None:
        """Reject unsafe, reserved or duplicate role names before creation"""
        name = value.strip()

        if not name or name in {".", ".."} or any(char in name for char in ("/", "\\", "\n", "\r", "\x00")):
            return ui.localization.t(key="presets.invalid")

        if name in ROLE_TOOLS or service.load(name=name) is not None:
            return ui.localization.t(key="presets.name_reserved")

        return None

    name = await overlays.ask_text(label=ui.localization.t(key="presets.role_prompt"), validate=validate_name, shell=shell, ui=ui)

    if name is None:
        return

    name = name.strip()

    bases = ["scout", "implement", "verify"]
    choice = await card_menu(items=[{"label": f"{ui.localization.t(key=f'presets.role_{base}')} ({base})"} for base in bases], title=ui.localization.t(key="presets.base"), current=1, shell=shell, ui=ui)

    if choice is None:
        return

    description = await overlays.ask_text(label=ui.localization.t(key="presets.description_prompt"), shell=shell, ui=ui)

    if description is None:
        return

    preset = service.create(name=name, description=description, body="Describe the role instructions here", base=bases[choice])
    await open_in_editor(path=str(preset.path / "AGENT.md"))


async def _preset_detail_menu(*, preset: AgentPreset, service: AgentPresetService, tools: ToolService, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Configure execution settings and expose editing only for user roles"""
    cursor = 0

    while True:
        model_label = preset.model or ui.localization.t(key="presets.model_default")

        if preset.provider and preset.model:
            model_label = f"{preset.provider}/{preset.model}"

        actions = [
            {"label": ui.localization.t(key="presets.model_prompt"), "badge": model_label},
            {"label": ui.localization.t(key="params.reasoning_effort_title"), "badge": ui.localization.t(key=f"params.effort_{preset.effort}")},
            {"label": ui.localization.t(key="presets.tools")},
        ]

        if preset.system and preset.name == "verify":
            actions.append({"label": ui.localization.t(key="presets.check_rounds"), "badge": str(preset.check_rounds)})

        if not preset.system:
            actions.extend([
                {"label": ui.localization.t(key="presets.edit"), "hint": editor_command()},
                {"label": ui.localization.t(key="api.delete"), "action": True},
            ])

        title, description = _preset_labels(preset=preset, ui=ui)
        facts = [description]

        if not preset.system:
            facts.extend(preset.body[:400].splitlines()[:6])

        choice = await card_menu(current=cursor, items=actions, title=title, facts=facts, shell=shell, ui=ui)

        if choice is None:
            return

        cursor = choice

        if choice == 0:
            models, _, labels = _available_models(services=services, ui=ui)
            default_index = len(models)
            models.append(ModelConfigurationView(provider_id="", model_id="", display_name=ui.localization.t(key="presets.model_default"), context_window=0, input_price=0, output_price=0))
            labels.append(ui.localization.t(key="presets.model_default"))
            current_provider = preset.provider or ""

            if preset.model and not current_provider:
                resolved = services.providers.resolve_model(query=preset.model)

                if resolved is not None:
                    current_provider = resolved[0]

            selected = await select_api_model_menu(
                api_models=models,
                current_id=preset.model or "",
                current_provider_id=current_provider,
                group_labels=labels,
                title=ui.localization.t(key="presets.model_prompt"),
                action_indices=(default_index,),
                catalog=True,
                shell=shell,
                ui=ui,
            )

            if selected is not None:
                preset = service.configure(name=preset.name, model=models[selected].model_id or None, provider=models[selected].provider_id, effort=preset.effort, tools=preset.tools)
        elif choice == 1:
            efforts = ["default", "low", "medium", "high", "xhigh", "max"]
            selected = await card_menu(items=[{"label": ui.localization.t(key=f"params.effort_{effort}")} for effort in efforts], title=ui.localization.t(key="params.reasoning_effort_title"), current=efforts.index(preset.effort), shell=shell, ui=ui)

            if selected is not None:
                preset = service.configure(name=preset.name, model=preset.model, effort=efforts[selected], tools=preset.tools)
        elif choice == 2:
            available = sorted(descriptor.name for descriptor in tools.catalog.all_descriptors() if descriptor.policy.allowed_roles and descriptor.name not in {"plan", "poll", "subagent"})
            enabled = preset.tools

            if enabled is None:
                enabled = ROLE_TOOLS[preset.base]

            selected, checked = await card_menu(items=[{"label": name} for name in available], title=ui.localization.t(key="presets.tools"), multi=True, checked={index for index, name in enumerate(available) if name in enabled}, shell=shell, ui=ui)

            if selected is not None:
                preset = service.configure(name=preset.name, model=preset.model, effort=preset.effort, tools=tuple(available[index] for index in sorted(checked)))
        elif choice == 3 and preset.system and preset.name == "verify":
            def validate_rounds(value: str) -> str | None:
                """Require a positive integer number of verifier runs"""
                if not value.isascii() or not value.isdecimal() or int(value) < 1:
                    return ui.localization.t(key="presets.check_rounds_invalid")

                return None

            raw = await overlays.ask_text(label=ui.localization.t(key="presets.check_rounds"), default=str(preset.check_rounds), validate=validate_rounds, shell=shell, ui=ui)

            if raw is not None:
                preset = service.configure(name=preset.name, model=preset.model, effort=preset.effort, tools=preset.tools, check_rounds=int(raw))
        elif choice == 3 and not preset.system:
            await open_in_editor(path=str(preset.path / "AGENT.md"))
            preset = service.load(name=preset.name)

            if preset is None:
                return
        elif choice == 4 and not preset.system:
            if await confirm_delete(question=ui.localization.t(key="presets.delete_confirm", name=preset.name), shell=shell, ui=ui):
                service.remove(name=preset.name)
                return


async def agents_interactive(*, service: AgentPresetService, tools: ToolService, services: FrontendServices, shell: Shell, ui: UiDependencies) -> None:
    """Show separate system and user role menus"""
    group_cursor = 0

    while True:
        group = await card_menu(current=group_cursor, items=[{"label": ui.localization.t(key="presets.system")}, {"label": ui.localization.t(key="presets.user")}], title=ui.localization.t(key="presets.title"), shell=shell, ui=ui, framed=True)

        if group is None:
            return

        group_cursor = group
        cursor = 0

        while True:
            presets = [preset for preset in service.list() if preset.system == (group == 0)]
            items = []

            for preset in presets:
                model_label = preset.model or ui.localization.t(key="presets.model_default")

                if preset.provider and preset.model:
                    model_label = f"{preset.provider}/{preset.model}"

                label, description = _preset_labels(preset=preset, ui=ui)
                items.append({"label": label, "hint": description, "badge": model_label})

            if group == 1:
                items.append({"label": ui.localization.t(key="presets.create"), "action": True})

            choice = await card_menu(current=cursor, items=items, title=ui.localization.t(key="presets.title"), shell=shell, ui=ui)

            if choice is None:
                break

            cursor = choice

            if choice == len(presets):
                await _preset_create_interactive(service=service, shell=shell, ui=ui)
            else:
                await _preset_detail_menu(preset=presets[choice], service=service, tools=tools, services=services, shell=shell, ui=ui)
