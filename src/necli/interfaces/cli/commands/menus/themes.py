from necli.interfaces.cli.ui.configuration.i18n import t as tr
"""Manage terminal themes, custom palette roles, and live previews through command menus

Objects:
    _preview_cache: Caches rendered theme previews by palette identity and width

Functions:
    _preview: Returns an indented cached preview for one palette and width
    _preview_width: Returns the bounded terminal width used for theme previews
    _validate_hex: Validates optional six-digit hexadecimal color input
    _theme_customize: Opens custom color editing for semantic palette roles
    themes_interactive: Opens theme selection, reset, and customization actions
"""

import re

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.configuration.themes import (
    BUILTIN_THEMES,
    FALLBACK,
    ROLE_LABELS,
    ROLES,
    get_active_theme_name,
    get_theme,
    has_custom_overrides,
    list_themes,
    reset_custom,
    set_custom_color,
    set_theme,
)
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview
from necli.interfaces.cli.ui.menu import render_width

_preview_cache: dict[tuple[str, int], str] = {}


def _preview(colors: dict, key: str, width: int) -> str:
    """Return an indented cached preview for one palette and width"""
    cache_key = (key, width)
    cached = _preview_cache.get(cache_key)

    if cached is None:
        body = render_theme_preview(colors=colors, width=width).rstrip("\n")
        cached = "\n".join(f"  {line}" for line in body.split("\n"))
        _preview_cache[cache_key] = cached

    return "\n".join(["", *cached.split("\n")])


def _preview_width(*, shell: Shell) -> int:
    """Return the bounded terminal width used for theme previews"""
    return max(30, min(76, render_width(shell=shell) - 6))


def _validate_hex(raw: str, *, ui: UiDependencies) -> str | None:
    """Validate optional six-digit hexadecimal color input"""

    if not raw:
        return None

    # Matches a complete six-digit hexadecimal color written as #RRGGBB
    if re.fullmatch(pattern=r"#[0-9a-fA-F]{6}", string=raw):
        return None

    return ui.localization.t(key="themes.cust_invalid")


async def _theme_customize(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open custom color editing for semantic palette roles"""

    while True:
        current_colors = get_theme(settings=services.settings)
        custom_overrides = services.settings.get(key="theme_custom", default={})

        if not isinstance(custom_overrides, dict):
            custom_overrides = {}

        roles = list(ROLES)
        items: list[dict] = []

        for role in roles:
            color = current_colors.get(role, FALLBACK)

            if role in custom_overrides:
                icon = "✎"
            else:
                icon = " "

            items.append(
                {
                    "icon": icon,
                    "icon_style": "warning",
                    "label": ROLE_LABELS.get(role, role),
                    "swatch": [color],
                    "badge": color,
                    "badge_style": "dim",
                }
            )

        def footer(_selected: int, _colors: dict = current_colors) -> str:
            """Render the current custom palette preview below the role list"""
            return _preview(
                colors=_colors,
                key="current",
                width=_preview_width(shell=shell),
            )

        choice = await card_menu(
            items=items,
            title=tr(key="themes.cust_title"),
            facts=[tr(key="themes.cust_subtitle")],
            hint_text=tr(key="themes.hint_edit"),
            footer_fn=footer,
            expand=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        role = roles[choice]
        role_label = ROLE_LABELS.get(role, role)
        current_value = current_colors.get(role, FALLBACK)
        new_value = await overlays.ask_text(
            label=(
                f"{role_label} · {tr(key='themes.cust_new_color')} "
                f"({current_value}):"
            ),
            validate=lambda raw: _validate_hex(raw=raw, ui=ui),
            shell=shell,
            ui=ui,
        )

        if not new_value:
            continue

        set_custom_color(role=role, color=new_value, settings=services.settings)
        _preview_cache.clear()


async def themes_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Open theme selection, reset, and customization actions"""

    while True:
        current = get_active_theme_name(settings=services.settings)
        custom = has_custom_overrides(settings=services.settings)
        theme_names = list_themes()
        initial = 0
        items: list[dict] = []

        for index, name in enumerate(theme_names):
            if name == current:
                initial = index

            colors = BUILTIN_THEMES[name]

            if name == current:
                badge = f"● {tr(key='themes.current')}"

                if custom:
                    badge += f" {tr(key='themes.plus_custom')}"
            else:
                badge = ""

            items.append(
                {
                    "label": name,
                    "swatch": [
                        colors[role]
                        for role in (
                            "accent",
                            "success",
                            "warning",
                            "error",
                            "info",
                            "magenta",
                            "purple",
                        )
                    ],
                    "badge": badge,
                    "badge_style": "success",
                }
            )

        custom_index = len(theme_names)
        items.append(
            {
                "label": tr(key="themes.customize"),
                "hint": tr(key="themes.customize_hint"),
                "action": True,
            }
        )

        if custom:
            items.append(
                {
                    "label": tr(key="themes.reset"),
                    "hint": tr(key="themes.reset_hint"),
                    "action": True,
                }
            )

        def footer(selected: int, _names: list[str] = theme_names) -> str:
            """Render the highlighted theme or current custom palette preview"""

            if selected < len(_names):
                colors = BUILTIN_THEMES[_names[selected]]
                key = _names[selected]
            else:
                colors = get_theme(settings=services.settings)
                key = "current"

            return _preview(colors=colors, key=key, width=_preview_width(shell=shell))

        choice = await card_menu(
            items=items,
            title=tr(key="themes.title"),
            current=initial,
            hint_text=tr(key="themes.hint_apply"),
            footer_fn=footer,
            expand=True,
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        if custom and choice == custom_index + 1:
            reset_custom(settings=services.settings)
            _preview_cache.clear()
            return

        if choice == custom_index:
            await _theme_customize(services=services, ui=ui, shell=shell)
            continue

        chosen_name = theme_names[choice]

        if chosen_name != current or custom:
            set_theme(name=chosen_name, settings=services.settings)

        return