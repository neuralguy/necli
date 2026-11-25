from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.configuration.themes import get_active_theme_name, set_theme
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell


async def themes_interactive(*, services: FrontendServices, ui: UiDependencies, shell: Shell) -> None:
    """Select an inherited theme while leaving personal TOML overrides intact"""
    current = get_active_theme_name(settings=services.settings)
    themes = services.settings.get(key="ui.themes")
    names = list(themes)
    initial = 0

    if current in names:
        initial = names.index(current)

    choice = await card_menu(
        items=[
            {
                "label": name,
                "active": name == current,
                "swatch": [palette["colors"][role] for role in ("accent", "success", "warning", "error")],
            }
            for name, palette in themes.items()
        ],
        title=ui.localization.t(key="themes.title"),
        current=initial,
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        set_theme(name=names[choice], settings=services.settings)
