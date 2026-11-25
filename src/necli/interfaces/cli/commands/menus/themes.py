from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.agent.theme_preview import render_theme_preview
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

    def preview(index: int, width: int) -> str:
        """Preview the highlighted theme without changing persistent appearance"""
        return render_theme_preview(
            colors=themes[names[index]]["colors"],
            width=width,
            configuration=themes[names[index]],
        )

    def background(index: int) -> str:
        """Read the highlighted theme's terminal background without persisting it"""
        return themes[names[index]]["colors"]["bg_output"]

    choice = await card_menu(
        items=[
            {
                "label": name,
                "active": name == current,
            }
            for name in names
        ],
        title=ui.localization.t(key="themes.title"),
        current=initial,
        preview_fn=preview,
        background_fn=background,
        shell=shell,
        ui=ui,
    )

    if choice is not None:
        set_theme(name=names[choice], settings=services.settings)
