from __future__ import annotations

from rich.color import Color
from rich.style import Style

from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings


def t(*, role: str, settings: SettingsPort | None = None) -> str:
    """Read a semantic color from explicit or invocation-owned appearance"""
    if settings is None:
        settings = current_ui_settings()

    color = settings.get(key=f"colors.{role}")

    if color is None:
        raise KeyError(role)

    return color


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


def set_theme(*, name: str, variant: str, settings: SettingsPort) -> None:
    """Select a bundled or user theme variant without removing personal overrides"""
    if name.startswith("themes/"):
        settings.set_value(key="extend", value=f"{name}.toml")
    else:
        settings.set_value(key="extend", value=f"builtin:themes/{name}.toml")

    settings.set_value(key="variant", value=variant)


def get_active_theme_name(*, settings: SettingsPort) -> str:
    """Return the selected parent reference as a readable theme name"""
    reference = settings.get(key="extend")
    return reference.removeprefix("builtin:themes/").removesuffix(".toml")


def get_active_variant(*, settings: SettingsPort) -> str:
    """Return the selected variant of the active theme"""
    return settings.get(key="variant", default="dark")


def list_themes(*, settings: SettingsPort) -> list[str]:
    """List themes supplied by the appearance resource owner"""
    return list(settings.get(key="ui.themes"))
