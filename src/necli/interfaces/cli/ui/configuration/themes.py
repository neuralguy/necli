from __future__ import annotations

from rich.color import Color
from rich.style import Style

from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings


def get_theme(*, settings: SettingsPort) -> dict[str, str]:
    """Return the fully inherited semantic palette"""
    return settings.get(key="colors")


def t(*, role: str, settings: SettingsPort | None = None) -> str:
    """Read a semantic color from explicit or invocation-owned appearance"""
    if settings is None:
        settings = current_ui_settings()

    return get_theme(settings=settings)[role]


def ansi_24bit(*, color: str) -> str:
    """Convert a validated color to an ANSI foreground sequence"""
    rgb = Color.parse(color=color).get_truecolor()
    return f"38;2;{rgb.red};{rgb.green};{rgb.blue}"


def ansi_style(*, name: str, settings: SettingsPort | None = None) -> str:
    """Encode a configured Rich text style as terminal control sequences"""
    if settings is None:
        settings = current_ui_settings()

    return (
        Style.parse(style_definition=settings.get(key=f"styles.{name}"))
        .render(text="\x00", color_system="truecolor")
        .split("\x00", 1)[0]
    )


def set_theme(*, name: str, settings: SettingsPort) -> None:
    """Select a bundled or user theme without removing personal overrides"""
    if name.startswith("themes/"):
        settings.set_value(key="extend", value=f"{name}.toml")
    else:
        settings.set_value(key="extend", value=f"builtin:themes/{name}.toml")


def get_active_theme_name(*, settings: SettingsPort) -> str:
    """Return the selected parent reference as a readable theme name"""
    reference = settings.get(key="extend")
    return reference.removeprefix("builtin:themes/").removesuffix(".toml")


def list_themes(*, settings: SettingsPort) -> list[str]:
    """List themes supplied by the appearance resource owner"""
    return list(settings.get(key="ui.themes"))
