from __future__ import annotations

import shutil
import sys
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


async def _step_language(*, settings: SettingsPort, ui: OnboardingUi) -> bool:
    """Let the user choose the interface language"""
    _show_hero(step=1, total=2, title_key="onboarding.title_lang")
    current = settings.get(key="language", default="en")
    items = [
        {"label": LANG_DISPLAY.get(code, code), "hint": code}
        for code in SUPPORTED_LANGS
    ]
    selected = 0

    if current in SUPPORTED_LANGS:
        selected = SUPPORTED_LANGS.index(current)

    choice = await ui.select_menu(
        items=items,
        current=selected,
        title=tr(key="lang.subtitle"),
    )

    if choice is None:
        return False

    settings.set_value(key="language", value=SUPPORTED_LANGS[choice])
    return True


def _theme_list_panel(
    names: list[str],
    selected: int,
    current: str,
    width: int,
    settings: SettingsPort,
    variant: dict,
) -> str:
    """Render the selectable theme list for the theme step"""
    palette = variant["colors"]
    table = Table(
        show_header=False,
        border_style=variant["styles"]["onboarding_border"],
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
            name_style = f"{variant['styles']['strong']} {palette['success']}"
        elif current_item:
            name_style = palette["success"]
        elif selected_item:
            name_style = f"{variant['styles']['strong']} {palette['fg_primary']}"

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
            row_style = RichStyle(bgcolor=palette["bg_select"])

        table.add_row(name_cell, swatches, style=row_style)

    panel = Panel(
        table,
        box=getattr(box, settings.get(key="borders.onboarding")),
        title=tr(key="themes.title"),
        title_align="left",
        subtitle=f"{selected + 1}/{len(names)}",
        subtitle_align="right",
        style=f"{palette['fg_primary']} on {palette['bg_output']}",
        border_style=variant["styles"]["onboarding_border"],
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


async def _step_theme(*, settings: SettingsPort, ui: OnboardingUi) -> bool:
    """Let the user preview and choose the active theme"""
    _show_hero(step=2, total=2, title_key="onboarding.title_theme")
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

    def theme_variant(*, selected: int) -> dict:
        """Read the highlighted theme's first offered variant"""
        theme = settings.get(key="ui.themes")[names[selected]]
        return theme[theme["variants"][0]]

    def background(selected: int) -> str:
        """Return the highlighted theme's terminal background"""
        return theme_variant(selected=selected)["colors"]["bg_output"]

    def render_theme(selected: int) -> str:
        """Render the theme list and preview for one selected index"""
        variant = theme_variant(selected=selected)
        output = _theme_list_panel(
            names=names,
            selected=selected,
            current=current,
            width=list_width,
            settings=settings,
            variant=variant,
        ) + render_theme_preview(
            colors=variant["colors"],
            width=preview_width,
            configuration=variant,
            paint_background=True,
        )

        if get_shell() is None:
            return output

        return "\n".join(output.split("\n")[:body_budget])

    choice = await ui.panel_menu(
        render_fn=render_theme,
        hint_text=tr(key="themes.hint_apply"),
        total=len(names),
        background_fn=background,
    )

    if choice is None:
        return False

    if names[choice] != current:
        theme = settings.get(key="ui.themes")[names[choice]]
        set_theme(name=names[choice], variant=theme["variants"][0], settings=settings)

    return True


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

    settings.set_values(values={"active_api": provider_id, "active_api_model": model_id})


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


async def run_onboarding_async(*, providers: ProviderService, settings: SettingsPort, ui: OnboardingUi) -> bool:
    """Finish setup only after the user confirms language and theme"""
    try:
        if not await _step_language(settings=settings, ui=ui):
            return False

        if not await _step_theme(settings=settings, ui=ui):
            return False
    except (KeyboardInterrupt, EOFError):
        return False
    finally:
        _clear_screen()

    _ensure_default_provider(providers=providers, settings=settings)
    mark_onboarded(settings=settings)
    return True