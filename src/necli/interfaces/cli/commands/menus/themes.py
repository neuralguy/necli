from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview
from necli.interfaces.cli.ui.configuration.themes import (
    get_active_theme_name,
    get_active_variant,
    set_theme,
)
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell


async def themes_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Select a theme and cycle its variants while leaving personal TOML overrides intact"""
    current = get_active_theme_name(settings=services.settings)
    current_variant = get_active_variant(settings=services.settings)
    themes = services.settings.get(key="ui.themes")
    names = list(themes)
    variants = []

    for name in names:
        offered = themes[name]["variants"]
        applied = current_variant if name == current and current_variant in offered else offered[0]
        variants.append(applied)

    items = [
        {
            "label": name,
            "icon": ui.settings.get(key=f"menu_icons.theme_{variants[index]}"),
            "icon_style": "accent",
            "active": name == current and variants[index] == current_variant,
        }
        for index, name in enumerate(names)
    ]

    def document(index: int) -> dict:
        """Read the highlighted theme under its currently shown variant"""
        return themes[names[index]][variants[index]]

    def preview(index: int, width: int) -> str:
        """Preview the highlighted variant without changing persistent appearance"""
        return render_theme_preview(
            colors=document(index)["colors"],
            width=width,
            configuration=document(index),
        )

    def background(index: int) -> str:
        """Read the highlighted variant's terminal background without persisting it"""
        return document(index)["colors"]["bg_output"]

    def footer(index: int) -> str:
        """Name the highlighted theme and its shown variant below the list"""
        return f"{names[index]} · {ui.localization.t(key=f'themes.variant_{variants[index]}')}"

    def toggle_variant(key: str, index: int, overlay) -> bool:
        """Cycle the highlighted theme between its offered variants on space"""
        if key not in ("space", " "):
            return False

        offered = themes[names[index]]["variants"]

        if len(offered) > 1:
            variants[index] = "light" if variants[index] == "dark" else "dark"
            items[index]["icon"] = ui.settings.get(key=f"menu_icons.theme_{variants[index]}")
            items[index]["active"] = names[index] == current and variants[index] == current_variant
            overlay.invalidate_layout()

        return True

    initial = 0

    if current in names:
        initial = names.index(current)

    choice = await card_menu(
        items=items,
        title=ui.localization.t(key="themes.title"),
        current=initial,
        preview_fn=preview,
        background_fn=background,
        on_key=toggle_variant,
        footer_fn=footer,
        hint_text=ui.localization.t(key="themes.hint_variants"),
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        set_theme(name=names[choice], variant=variants[choice], settings=services.settings)
