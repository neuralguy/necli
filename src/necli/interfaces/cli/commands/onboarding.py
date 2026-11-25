from __future__ import annotations

import asyncio
import shutil
import sys
from functools import partial
from io import StringIO

from rich import box
from rich.align import Align
from rich.console import Console
from rich.panel import Panel
from rich.style import Style as RichStyle
from rich.table import Table
from rich.text import Text

from necli.application.providers.service import ProviderService
from necli.core.models.providers import ProviderCommand
from necli.core.ports.onboarding import OnboardingUi
from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.agent.shell_scope import get_shell, print_static
from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview
from necli.interfaces.cli.ui.configuration.i18n import LANG_DISPLAY, SUPPORTED_LANGS
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import (
    get_active_theme_name,
    list_themes,
    set_theme,
)
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.menu import run_ui_sync
from necli.interfaces.cli.ui.onboarding_standalone import DirectOnboardingUi


def needs_onboarding(*, settings: SettingsPort) -> bool:
    """Return whether first-start setup has not been completed"""
    return not bool(settings.get(key="onboarded", default=False))


def mark_onboarded(*, settings: SettingsPort) -> None:
    """Persist completion of first-start setup"""
    settings.set_value(key="onboarded", value=True)


def _clear_screen() -> None:
    """Clear the terminal when no interactive shell currently owns it"""

    if get_shell() is not None:
        return

    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.flush()


def _hero_panel(step: int, total: int, title_key: str) -> Panel:
    """Build the progress header shown above one onboarding step"""
    accent = theme_color(role="accent")
    success = theme_color(role="success")
    muted = theme_color(role="muted")
    first_line = Text("  ")
    first_line.append(tr(key="welcome.tagline"), style=f"{current_ui_settings().get(key='styles.strong')} {success}")
    second_line = Text()
    second_line.append("  ", style="")

    for index in range(1, total + 1):
        marker = current_ui_settings().get(key="menu_icons.disabled")
        marker_style = muted

        if index < step:
            marker = current_ui_settings().get(key="menu_icons.enabled")
            marker_style = success
        elif index == step:
            marker = current_ui_settings().get(key="menu_icons.enabled")
            marker_style = f"{current_ui_settings().get(key='styles.strong')} {accent}"

        second_line.append(marker, style=marker_style)

        if index < total:
            second_line.append(f" {current_ui_settings().get(key='symbols.horizontal')} ", style=muted)

    second_line.append(
        f"   {tr(key='onboarding.step', n=step, total=total)}: {tr(key=title_key)}",
        style=current_ui_settings().get(key="styles.secondary"),
    )
    body = Text("\n").join([first_line, second_line])
    return Panel(Align.left(body), box=getattr(box, current_ui_settings().get(key="borders.welcome")), border_style=accent, padding=tuple(current_ui_settings().get(key="paddings.welcome")))


def _show_hero(step: int, total: int, title_key: str) -> None:
    """Clear standalone output and render the current onboarding header"""
    _clear_screen()
    print_static(renderable=_hero_panel(step=step, total=total, title_key=title_key))
    print_static(renderable="")


async def _step_language(start: int = 0, *, settings: SettingsPort, ui: OnboardingUi) -> tuple[bool, int]:
    """Let the user choose the interface language"""
    _show_hero(step=1, total=3, title_key="onboarding.title_lang")
    current = settings.get(key="language", default="en")
    items = [
        {
            "label": LANG_DISPLAY.get(code, code),
            "hint": code,
            "active": code == current,
        }
        for code in SUPPORTED_LANGS
    ]
    choice = await ui.select_menu(
        items=items,
        current=start,
        title=tr(key="lang.subtitle"),
        allow_forward=True,
    )

    if choice is None:
        return False, start

    if choice >= 0:
        settings.set_value(key="language", value=SUPPORTED_LANGS[choice])

    return False, max(choice, 0)


def _theme_list_panel(
    names: list[str],
    selected: int,
    current: str,
    width: int,
    settings: SettingsPort,
) -> str:
    """Render the selectable theme list for the theme step"""
    background = theme_color(role="bg_select")
    table = Table(
        show_header=False,
        border_style=settings.get(key="styles.onboarding_border"),
        padding=tuple(settings.get(key="paddings.onboarding")),
        show_edge=False,
        show_lines=False,
        expand=True,
    )
    table.add_column("Name", no_wrap=True, ratio=1)
    table.add_column("Palette", no_wrap=True, ratio=2)

    for index, name in enumerate(names):
        theme = settings.get(key="ui.themes")[name]
        colors = theme[theme["variants"][0]]["colors"]
        selected_item = index == selected
        current_item = name == current
        marker = "  "

        if selected_item:
            marker = settings.get(key="menu_icons.cursor") + " "

        name_style = ""

        if current_item and selected_item:
            name_style = f"{current_ui_settings().get(key='styles.strong')} {theme_color(role='success')}"
        elif current_item:
            name_style = theme_color(role="success")
        elif selected_item:
            name_style = f"{current_ui_settings().get(key='styles.strong')} {theme_color(role='fg_primary')}"

        suffix = ""

        if current_item:
            suffix = " " + settings.get(key="menu_icons.enabled")

        name_cell = Text(f"{marker}{name}{suffix}", style=name_style)
        swatches = Text()

        for role in (
            "accent",
            "success",
            "warning",
            "error",
            "info",
            "subagent",
            "syntax_keyword",
        ):
            swatches.append(settings.get(key="menu_icons.swatch") * 2, style=colors[role])
            swatches.append(" ", style=settings.get(key="styles.plain"))

        row_style = RichStyle.null()

        if selected_item:
            row_style = RichStyle(bgcolor=background)

        table.add_row(name_cell, swatches, style=row_style)

    panel = Panel(
        table,
        box=getattr(box, settings.get(key="borders.onboarding")),
        title=tr(key="themes.title"),
        title_align="left",
        subtitle=f"{selected + 1}/{len(names)}",
        subtitle_align="right",
        border_style=settings.get(key="styles.onboarding_border"),
        padding=tuple(settings.get(key="paddings.onboarding")),
        width=width,
    )
    buffer = StringIO()
    Console(
        file=buffer,
        highlight=False,
        force_terminal=True,
        width=width,
        color_system="truecolor",
    ).print(panel)
    return buffer.getvalue()


async def _step_theme(start: int = 0, *, settings: SettingsPort, ui: OnboardingUi) -> tuple[bool, int]:
    """Let the user preview and choose the active theme"""
    _show_hero(step=2, total=3, title_key="onboarding.title_theme")
    names = list_themes(settings=settings)
    current = get_active_theme_name(settings=settings)
    terminal = shutil.get_terminal_size(fallback=(100, 24))
    preview_width = min(
        settings.get(key="limits.theme_preview_width"),
        terminal.columns - settings.get(key="limits.theme_preview_horizontal_margin"),
    )
    list_width = min(
        terminal.columns,
        preview_width + settings.get(key="limits.theme_list_extra_width"),
    )
    body_budget = max(
        8,
        terminal.lines - settings.get(key="limits.onboarding_vertical_reserve"),
    )

    def render_theme(selected: int) -> str:
        """Render the theme list and preview for one selected index"""
        theme = settings.get(key="ui.themes")[names[selected]]
        variant = theme[theme["variants"][0]]
        output = _theme_list_panel(
            names=names,
            selected=selected,
            current=current,
            width=list_width,
            settings=settings,
        ) + render_theme_preview(
            colors=variant["colors"],
            width=preview_width,
            configuration=variant,
        )

        if get_shell() is None:
            return output

        return "\n".join(output.split("\n")[:body_budget])

    choice = await ui.panel_menu(
        render_fn=render_theme,
        hint_text=tr(key="themes.hint_apply"),
        total=len(names),
        initial_selected=start,
        allow_back=True,
        allow_forward=True,
    )

    if choice is None:
        return False, start

    if choice >= 0:
        if names[choice] != current:
            theme = settings.get(key="ui.themes")[names[choice]]
            set_theme(name=names[choice], variant=theme["variants"][0], settings=settings)

        return False, choice

    return True, -(choice + 2)


def _activate_provider(*, provider_id: str, providers: ProviderService, settings: SettingsPort) -> None:
    """Select a configured provider and its default or first available model"""
    provider = providers.get_provider(provider_id=provider_id)

    if provider is None:
        return

    model_id = provider.default_model

    if not model_id and provider.models:
        model_id = provider.models[0].model_id

    if not model_id:
        return

    settings.set_value(key="active_api", value=provider_id)
    settings.set_value(key="active_api_model", value=model_id)


async def _step_provider(start: int = 0, *, providers: ProviderService, settings: SettingsPort, ui: OnboardingUi) -> tuple[bool, int]:
    """Create the selected provider and request credentials when needed"""
    _show_hero(step=3, total=3, title_key="onboarding.title_provider")
    templates = sorted(
        (template for template in providers.templates() if template.onboarding_order is not None),
        key=lambda template: template.onboarding_order,
    )
    items = [
        {"label": template.name, "hint": template.base_url}
        for template in templates
    ]
    items.append(
        {
            "label": tr(key="onboarding.skip_provider"),
            "hint": tr(key="onboarding.skip_hint"),
        }
    )
    choice = await ui.select_menu(
        items=items,
        current=start,
        title=tr(key="onboarding.pick_provider"),
        allow_back=True,
        allow_forward=True,
    )

    if choice is None:
        _ensure_default_provider(providers=providers, settings=settings)
        return False, start

    if choice == len(templates):
        _ensure_default_provider(providers=providers, settings=settings)
        return False, choice

    if choice <= -2:
        return True, -(choice + 2)

    template = templates[choice]
    provider_id = template.id
    name = template.name
    providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="template_create",
            values={"template_id": template.id},
        )
    )
    print_static(
        renderable=f"[{theme_color(role='success')}]{current_ui_settings().get(key='symbols.done')}[/{theme_color(role='success')}] "
        f"{tr(key='api.added', name=name)}"
    )

    if template.capabilities.auth_kind == "oauth":
        await _ask_oauth_login(provider_id=provider_id, providers=providers)
    elif template.capabilities.auth_kind == "api_key":
        await _ask_api_key(provider_id=provider_id, name=name, providers=providers, ui=ui)

    _activate_provider(provider_id=provider_id, providers=providers, settings=settings)

    if not providers.list_providers():
        _ensure_default_provider(providers=providers, settings=settings)

    return False, choice


async def _ask_api_key(*, provider_id: str, name: str, providers: ProviderService, ui: OnboardingUi) -> None:
    """Request and store an optional provider API key"""
    print_static(renderable="")
    print_static(renderable=f"[dim]{tr(key='onboarding.key_prompt_hint')}[/dim]")
    key = await ui.ask_text(
        label=f"{tr(key='api.field_api_key')} ({tr(key='onboarding.optional')}):",
        password=True,
    )

    if key is None:
        key = ""

    key = key.strip()

    if key:
        providers.execute(
            command=ProviderCommand(
                provider_id=provider_id,
                action="api_key",
                values={"key": key},
            )
        )
        print_static(
            renderable=f"[{theme_color(role='success')}]{current_ui_settings().get(key='symbols.done')}[/{theme_color(role='success')}] "
            f"{tr(key='api.key_set')}"
        )
        return

    print_static(
        renderable=f"  [{theme_color(role='warning')}]{current_ui_settings().get(key='symbols.warning')}[/{theme_color(role='warning')}] "
        f"{tr(key='onboarding.key_skipped', name=name)}"
    )


async def _ask_oauth_login(*, provider_id: str, providers: ProviderService) -> None:
    """Authenticate an OAuth provider and synchronize its model catalog"""
    print_static(renderable="")
    print_static(renderable=f"[dim]{tr(key='onboarding.chatgpt_browser_hint')}[/dim]")

    try:
        await providers.authenticate(provider_id=provider_id)
    except RuntimeError as exc:
        print_static(renderable=f"[{theme_color(role='warning')}]{current_ui_settings().get(key='symbols.warning')}[/{theme_color(role='warning')}] {exc}")
    else:
        print_static(
            renderable=f"[{theme_color(role='success')}]{current_ui_settings().get(key='symbols.done')}[/{theme_color(role='success')}] "
            f"{tr(key='api.chatgpt_connected')}"
        )

        try:
            await asyncio.to_thread(
                providers.sync_models,
                provider_id=provider_id,
                replace=True,
            )
        except Exception as exc:
            print_static(
                renderable=f"[{theme_color(role='warning')}]{current_ui_settings().get(key='symbols.warning')}[/{theme_color(role='warning')}] {exc}"
            )


def _ensure_default_provider(*, providers: ProviderService, settings: SettingsPort) -> None:
    """Ensure setup leaves one configured active provider when possible"""
    configured = providers.list_providers()

    if configured:
        if settings.get(key="active_api", default=""):
            return

        _activate_provider(provider_id=configured[0].descriptor.id, providers=providers, settings=settings)

        return

    template = next(
        template
        for template in sorted(
            (item for item in providers.templates() if item.onboarding_order is not None),
            key=lambda item: item.onboarding_order,
        )
        if template.capabilities.auth_kind != "oauth"
    )
    provider_id = template.id
    providers.execute(
        command=ProviderCommand(
            provider_id=provider_id,
            action="template_create",
            values={"template_id": template.id},
        )
    )
    _activate_provider(provider_id=provider_id, providers=providers, settings=settings)


async def run_onboarding_async(*, providers: ProviderService, settings: SettingsPort, ui: OnboardingUi) -> None:
    """Run all onboarding steps with backward navigation"""
    steps = [partial(_step_language, settings=settings, ui=ui), partial(_step_theme, settings=settings, ui=ui), partial(_step_provider, providers=providers, settings=settings, ui=ui)]
    cursors = [0] * len(steps)
    index = 0

    try:
        while index < len(steps):
            go_back, cursor = await steps[index](start=cursors[index])
            cursors[index] = cursor

            if go_back and index > 0:
                index -= 1
            else:
                index += 1
    except (KeyboardInterrupt, EOFError):
        print_static(renderable="")
        _ensure_default_provider(providers=providers, settings=settings)
    # A failed renderer, persistence operation, or provider setup must not
    # permanently mark first-run configuration as finished.
    mark_onboarded(settings=settings)

    _clear_screen()


def run_onboarding(*, providers: ProviderService, settings: SettingsPort) -> None:
    """Run the asynchronous onboarding flow from synchronous startup code"""
    run_ui_sync(coro=run_onboarding_async(providers=providers, settings=settings, ui=DirectOnboardingUi()), shell=get_shell())