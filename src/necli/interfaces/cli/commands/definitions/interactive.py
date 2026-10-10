import sys

from rich.console import Console

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.providers import ModelConfigurationView
from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.commands.mentor import configure_mentor
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.commands.menus.agents import agents_interactive
from necli.interfaces.cli.commands.menus.api import api_interactive, api_sync_models
from necli.interfaces.cli.commands.menus.autoprune import autoprune_interactive
from necli.interfaces.cli.commands.menus.git import git_interactive
from necli.interfaces.cli.commands.menus.help import help_interactive
from necli.interfaces.cli.commands.menus.insights import insights_interactive
from necli.interfaces.cli.commands.menus.permissions import permissions_interactive
from necli.interfaces.cli.commands.menus.proxy import _validate as validate_proxy
from necli.interfaces.cli.commands.menus.proxy import proxy_interactive
from necli.interfaces.cli.commands.menus.routers import routers_interactive
from necli.interfaces.cli.commands.menus.skills import skills_interactive
from necli.interfaces.cli.commands.menus.stats import stats_interactive
from necli.interfaces.cli.commands.menus.telegram import telegram_interactive
from necli.interfaces.cli.commands.menus.themes import themes_interactive
from necli.interfaces.cli.commands.menus.tools import tools_interactive
from necli.interfaces.cli.commands.registry import by_category, command_label
from necli.interfaces.cli.ui.agent.plan_view import toggle_plan
from necli.interfaces.cli.ui.agent.subagent_view import tasks_interactive
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.menu import select_api_model_menu
from necli.interfaces.cli.ui.overlays import ask_text, refresh_active_panel
from necli.interfaces.cli.ui.provider_usage import format_provider_usage


async def _run_model_menu(*, result: SlashResult, services: FrontendServices, shell) -> SlashResult:
    """Handle provider-aware model selection"""
    translate = shell.ui.localization.t
    service = services.providers
    active_provider = services.settings.get(key="active_api", default="")
    providers = list(service.list_providers())
    providers.sort(key=lambda provider: provider.descriptor.id != active_provider)
    models = []
    provider_ids = []
    labels = []
    usage_unsubscribers = []

    for provider in providers:
        if not provider.enabled and provider.descriptor.id != active_provider:
            continue

        indices = []
        label = provider.descriptor.name

        if provider.descriptor.capabilities.usage_reporting:
            usage = service.usage(provider_id=provider.descriptor.id).values
            label = f"{label} · {format_provider_usage(usage=usage)}"

        for model in provider.models:
            indices.append(len(labels))
            models.append(model)
            provider_ids.append(provider.descriptor.id)
            labels.append(label)

        if provider.descriptor.capabilities.usage_reporting and provider.authenticated:

            def update_usage(snapshot, *, indices=indices, name=provider.descriptor.name):
                """Refresh the displayed usage label for one provider group"""
                formatted = format_provider_usage(usage=snapshot.values)

                for index in indices:
                    labels[index] = f"{name} · {formatted}"

                refresh_active_panel(shell=shell)

            usage_unsubscribers.append(
                service.subscribe_usage(provider_id=provider.descriptor.id, listener=update_usage)
            )
            service.schedule_usage_refresh(provider_id=provider.descriptor.id)

    refresh_index = len(models)
    models.append(
        ModelConfigurationView(
            provider_id="",
            model_id="__refresh_models__",
            display_name=translate(key="api.refresh_models"),
            context_window=0,
            input_price=0,
            output_price=0,
        )
    )
    provider_ids.append("")
    labels.append(translate(key="api.refresh_models"))
    router_index = len(models)
    models.append(
        ModelConfigurationView(
            provider_id="",
            model_id="__router_manager__",
            display_name=translate(key="routers.title"),
            context_window=0,
            input_price=0,
            output_price=0,
        )
    )
    provider_ids.append("")
    labels.append(translate(key="routers.title"))

    try:
        choice = await select_api_model_menu(
            api_models=models,
            current_id=services.settings.get(key="active_api_model", default=""),
            group_labels=labels,
            action_indices=(refresh_index, router_index),
            shell=shell,
            ui=shell.ui,
        )
    finally:
        for unsubscribe in usage_unsubscribers:
            unsubscribe()

    if choice == refresh_index:
        await api_sync_models(services=services, shell=shell, ui=shell.ui)
        return await _run_model_menu(result=result, services=services, shell=shell)

    if choice == router_index:
        await routers_interactive(services=services, ui=shell.ui, shell=shell)
        return await _run_model_menu(result=result, services=services, shell=shell)

    if choice is not None:
        selected = models[choice]
        provider_id = provider_ids[choice]

        if provider_id != active_provider or selected.model_id != services.settings.get(
            key="active_api_model", default=""
        ):
            services.settings.set_value(key="active_api", value=provider_id)
            services.settings.set_value(key="active_api_model", value=selected.model_id)
            result.switch_api = provider_id
            result.switch_api_model = selected.model_id

    return result


async def git(context: CommandContext) -> SlashResult:
    """Open repository actions for the current session directory"""
    await git_interactive(
        workdir=context.session.working_dir or ".",
        git=context.services.git,
        shell=context.shell,
        diagnostics=context.services.diagnostics,
    )
    return SlashResult()


async def models(context: CommandContext) -> SlashResult:
    """Open provider-aware model selection"""
    return await _run_model_menu(
        result=SlashResult(), services=context.services, shell=context.shell
    )


async def tasks(context: CommandContext) -> SlashResult:
    """Open the task view for the current session"""
    await tasks_interactive(session=context.session)
    return SlashResult()


async def stats(context: CommandContext) -> SlashResult:
    """Open usage statistics for the requested period"""
    period = None

    if context.rest.strip().isdigit():
        period = int(context.rest.strip())

    await stats_interactive(
        session=context.session,
        period=period,
        active_model=context.model,
        sessions=context.services.sessions,
        catalog=context.services.model_stats,
        diagnostics=context.services.diagnostics,
        shell=context.shell,
    )
    return SlashResult()


async def insights(context: CommandContext) -> SlashResult:
    """Open usage insights"""
    if context.insights_tasks is None or context.insights_generate is None:
        raise RuntimeError("Insights workflow is not composed for this terminal run")
    await insights_interactive(
        tasks=context.insights_tasks,
        generate=context.insights_generate,
        ui=context.shell.ui,
        shell=context.shell,
    )
    return SlashResult()


async def skills(context: CommandContext) -> SlashResult:
    """Open skill management using the active skill service"""
    await skills_interactive(service=context.skills, ui=context.shell.ui, shell=context.shell)
    return SlashResult()


async def agents(context: CommandContext) -> SlashResult:
    """Open agent management"""
    if context.services.presets is None:
        raise RuntimeError("Agent preset service is not configured")
    await agents_interactive(
        service=context.services.presets, shell=context.shell, ui=context.shell.ui
    )
    return SlashResult()


async def permissions(context: CommandContext) -> SlashResult:
    """Open permission management"""
    if context.services.permissions is None:
        raise RuntimeError("Permission service is not configured")
    await permissions_interactive(
        permissions=context.services.permissions,
        services=context.services,
        shell=context.shell,
        ui=context.shell.ui,
    )
    return SlashResult()


async def tools(context: CommandContext) -> SlashResult:
    """Open tool management"""
    await tools_interactive(services=context.services, shell=context.shell, ui=context.shell.ui)
    return SlashResult()


async def settings(context: CommandContext) -> SlashResult:
    """Open settings"""
    if context.settings_action is None:
        raise RuntimeError("Settings workflow is not composed for this terminal run")
    await context.settings_action()
    return SlashResult()


async def plan(context: CommandContext) -> SlashResult:
    """Toggle plan presentation"""
    if context.projection is None:
        raise RuntimeError("Plan presentation is not composed for this terminal run")
    message = toggle_plan(shell=context.shell, projection=context.projection, ui=context.shell.ui)
    if message:
        context.shell.print_block(renderable=message)
    return SlashResult()


async def help_command(context: CommandContext) -> SlashResult:
    """Show help through the interactive menu or textual fallback"""
    tr = context.shell.ui.localization.t
    if sys.stdin.isatty() and sys.stderr.isatty():
        await help_interactive(ui=context.shell.ui, shell=context.shell)
    else:
        console = Console()

        for _, category_key, commands in by_category():
            console.print(f"[bold]{tr(key=category_key)}[/bold]")

            for command in commands:
                accent = theme_color(role="accent", settings=context.services.settings)
                console.print(
                    f"  [{accent}]{command_label(name=command.name)}[/{accent}]  {tr(key=command.desc_key)}"
                )

    return SlashResult()


async def themes(context: CommandContext) -> SlashResult:
    """Open theme selection"""
    await themes_interactive(services=context.services, ui=context.shell.ui, shell=context.shell)
    return SlashResult()


async def api(context: CommandContext) -> SlashResult:
    """Open provider configuration"""
    return await api_interactive(
        services=context.services, shell=context.shell, ui=context.shell.ui
    )


async def telegram(context: CommandContext) -> SlashResult:
    """Return the requested Telegram enablement transition"""
    return SlashResult(
        tg_toggle=await telegram_interactive(
            bridge=context.telegram_bridge,
            settings=context.services.settings,
            shell=context.shell,
            ui=context.shell.ui,
            diagnostics=context.services.diagnostics,
        )
    )


async def autoprune(context: CommandContext) -> SlashResult:
    """Open automatic pruning settings"""
    await autoprune_interactive(
        settings=context.services.settings,
        shell=context.shell,
        ui=context.shell.ui,
        diagnostics=context.services.diagnostics,
    )
    return SlashResult()


async def proxy(context: CommandContext) -> SlashResult:
    """Apply an inline proxy value or open the proxy editor"""
    value = context.rest.strip()

    if not value:
        await proxy_interactive(services=context.services, ui=context.shell.ui, shell=context.shell)
    elif value.lower() in ("off", "none", "clear", "-"):
        context.services.settings.set_value(key="proxy", value="")
        context.services.runtime.invalidate_model()
    elif validate_proxy(url=value):
        context.services.settings.set_value(key="proxy", value=value)
        context.services.runtime.invalidate_model()

    return SlashResult()


async def mentor(context: CommandContext) -> SlashResult:
    """Open mentor configuration and return its requested transition"""
    tr = context.shell.ui.localization.t
    result = SlashResult()
    enabled = bool(context.services.settings.get(key="mentor_enabled", default=False))

    while True:
        if enabled:
            status = tr(key="mentor.disable")
        else:
            status = tr(key="mentor.enable")
        current_rounds = int(context.services.settings.get(key="mentor_max_rounds", default=10))
        choice = await card_menu(
            items=[
                {"label": status, "hint": tr(key="mentor.toggle_hint"), "action": True},
                {
                    "label": tr(key="mentor.clear"),
                    "hint": tr(key="mentor.clear_hint"),
                    "action": True,
                },
                {
                    "label": tr(key="mentor.instructions_edit"),
                    "hint": tr(key="mentor.instructions_edit_hint"),
                    "action": True,
                },
                {
                    "label": tr(key="mentor.rounds"),
                    "hint": tr(key="mentor.rounds_hint", current=current_rounds),
                    "action": True,
                },
            ],
            title=tr(key="mentor.title"),
            shell=context.shell,
            ui=context.shell.ui,
        )

        if choice is None:
            return result

        if choice == 0:
            if enabled:
                context.services.settings.set_value(key="mentor_enabled", value=False)
                context.shell.set_mentor(text="")
                result.mentor_action = "disable"
                enabled = False
            else:
                result.mentor = await configure_mentor(
                    services=context.services, shell=context.shell, ui=context.shell.ui
                )

                if result.mentor is None:
                    continue

                context.services.settings.set_value(key="mentor_enabled", value=True)
                result.mentor_action = None
                enabled = True

            continue

        if choice == 1:
            result.mentor_action = "clear"
            return result

        if choice == 2:
            result.mentor_action = "instructions"
            result.mentor_text = (
                await ask_text(
                    label=tr(key="mentor.instructions"), shell=context.shell, ui=context.shell.ui
                )
            ) or ""
            return result

        rounds_text = await ask_text(
            label=tr(key="mentor.rounds_prompt", current=current_rounds),
            shell=context.shell,
            ui=context.shell.ui,
        )

        if rounds_text is None:
            continue

        try:
            rounds = int(rounds_text.strip())
        except ValueError:
            continue

        if rounds > 0:
            context.services.settings.set_value(key="mentor_max_rounds", value=rounds)


async def poke(context: CommandContext) -> SlashResult:
    """Return an independently handled mascot question"""
    return SlashResult(poke_question=context.rest.strip())
