from __future__ import annotations

from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings

# Semantic roles shared by renderers and customization menus
ROLES = (
    "accent",
    "success",
    "warning",
    "error",
    "info",
    "magenta",
    "purple",
    "muted",
    "dim_text",
    "fg_primary",
    "dim_alt",
    "bar_filled",
    "bg_code",
    "bg_output",
    "bg_select",
    "diff_del_fg",
    "diff_del_bg",
    "diff_add_fg",
    "diff_add_bg",
)

ROLE_LABELS = {
    "accent": "Акцент (промпт, поиск)",
    "success": "Успех (ответ, ОК)",
    "warning": "Предупреждение (shell)",
    "error": "Ошибка",
    "info": "Информация (read, list)",
    "magenta": "Субагент",
    "purple": "Метки режимов",
    "muted": "Приглушённый (разделители)",
    "dim_text": "Тусклый текст",
    "fg_primary": "Основной текст",
    "dim_alt": "Тусклый текст (подсказки)",
    "bar_filled": "Прогресс-бар",
    "bg_code": "Фон кода",
    "bg_output": "Фон вывода",
    "bg_select": "Фон выделения",
    "diff_del_fg": "Diff: удаление (текст)",
    "diff_del_bg": "Diff: удаление (фон)",
    "diff_add_fg": "Diff: добавление (текст)",
    "diff_add_bg": "Diff: добавление (фон)",
}

BUILTIN_THEMES: dict[str, dict[str, str]] = {
    "dracula": {
        "accent": "#4a9eff",
        "success": "#50fa7b",
        "warning": "#f1fa8c",
        "error": "#ff5555",
        "info": "#8be9fd",
        "magenta": "#ff79c6",
        "purple": "#bd93f9",
        "muted": "#444444",
        "dim_text": "#666666",
        "bar_filled": "#5b21b6",
        "bg_code": "#1a1a2e",
        "bg_output": "#0d1117",
        "bg_select": "#1e1e2e",
        "fg_primary": "#e8e8e8",
        "dim_alt": "#888888",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "monokai": {
        "accent": "#66d9ef",
        "success": "#a6e22e",
        "warning": "#e6db74",
        "error": "#f92672",
        "info": "#66d9ef",
        "magenta": "#fd5ff0",
        "purple": "#ae81ff",
        "muted": "#49483e",
        "dim_text": "#75715e",
        "bar_filled": "#ae81ff",
        "bg_code": "#272822",
        "bg_output": "#1e1f1c",
        "bg_select": "#3e3d32",
        "fg_primary": "#f8f8f2",
        "dim_alt": "#8f908a",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "catppuccin": {
        "accent": "#89b4fa",
        "success": "#a6e3a1",
        "warning": "#f9e2af",
        "error": "#f38ba8",
        "info": "#94e2d5",
        "magenta": "#f5c2e7",
        "purple": "#cba6f7",
        "muted": "#45475a",
        "dim_text": "#6c7086",
        "bar_filled": "#cba6f7",
        "bg_code": "#1e1e2e",
        "bg_output": "#181825",
        "bg_select": "#313244",
        "fg_primary": "#cdd6f4",
        "dim_alt": "#7f849c",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "nord": {
        "accent": "#88c0d0",
        "success": "#a3be8c",
        "warning": "#ebcb8b",
        "error": "#bf616a",
        "info": "#88c0d0",
        "magenta": "#b48ead",
        "purple": "#b48ead",
        "muted": "#434c5e",
        "dim_text": "#616e88",
        "bar_filled": "#5e81ac",
        "bg_code": "#2e3440",
        "bg_output": "#272c36",
        "bg_select": "#3b4252",
        "fg_primary": "#d8dee9",
        "dim_alt": "#7b88a1",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "gruvbox": {
        "accent": "#83a598",
        "success": "#b8bb26",
        "warning": "#fabd2f",
        "error": "#fb4934",
        "info": "#8ec07c",
        "magenta": "#d3869b",
        "purple": "#d3869b",
        "muted": "#504945",
        "dim_text": "#7c6f64",
        "bar_filled": "#d65d0e",
        "bg_code": "#282828",
        "bg_output": "#1d2021",
        "bg_select": "#3c3836",
        "fg_primary": "#ebdbb2",
        "dim_alt": "#928374",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "tokyo-night": {
        "accent": "#7aa2f7",
        "success": "#9ece6a",
        "warning": "#e0af68",
        "error": "#f7768e",
        "info": "#7dcfff",
        "magenta": "#bb9af7",
        "purple": "#bb9af7",
        "muted": "#3b4261",
        "dim_text": "#565f89",
        "bar_filled": "#7aa2f7",
        "bg_code": "#1a1b26",
        "bg_output": "#16161e",
        "bg_select": "#283457",
        "fg_primary": "#c0caf5",
        "dim_alt": "#737aa2",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "solarized": {
        "accent": "#268bd2",
        "success": "#859900",
        "warning": "#b58900",
        "error": "#dc322f",
        "info": "#2aa198",
        "magenta": "#d33682",
        "purple": "#6c71c4",
        "muted": "#586e75",
        "dim_text": "#657b83",
        "bar_filled": "#6c71c4",
        "bg_code": "#002b36",
        "bg_output": "#00212b",
        "bg_select": "#073642",
        "fg_primary": "#93a1a1",
        "dim_alt": "#657b83",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
    "one-dark": {
        "accent": "#61afef",
        "success": "#98c379",
        "warning": "#e5c07b",
        "error": "#e06c75",
        "info": "#56b6c2",
        "magenta": "#c678dd",
        "purple": "#c678dd",
        "muted": "#3e4451",
        "dim_text": "#5c6370",
        "bar_filled": "#c678dd",
        "bg_code": "#282c34",
        "bg_output": "#21252b",
        "bg_select": "#2c313a",
        "fg_primary": "#abb2bf",
        "dim_alt": "#7f848e",
        "diff_del_fg": "#ff6b6b",
        "diff_del_bg": "#2a0808",
        "diff_add_fg": "#6bff6b",
        "diff_add_bg": "#082a08",
    },
}

DEFAULT_THEME = "dracula"

FALLBACK = "#E8E8E8"


def _resolved_palette(*, settings: SettingsPort) -> dict[str, str]:
    """Resolve the configured built-in theme overlaid by persisted custom colors"""
    name = settings.get(key="theme", default=DEFAULT_THEME)
    custom = settings.get(key="theme_custom", default={})

    if isinstance(name, str) and name in BUILTIN_THEMES:
        base = dict(BUILTIN_THEMES[name])
    else:
        base = dict(BUILTIN_THEMES[DEFAULT_THEME])

    if isinstance(custom, dict):
        for role in ROLES:
            if role in custom and isinstance(custom[role], str):
                base[role] = custom[role]

    return base


def get_theme(*, settings: SettingsPort) -> dict[str, str]:
    """Return the configured palette with custom role colors applied"""
    return _resolved_palette(settings=settings)


def t(*, role: str, settings: SettingsPort | None = None) -> str:
    """Return a color from explicit or context-owned settings (legacy callers)."""
    return _resolved_palette(
        settings=settings if settings is not None else current_ui_settings()
    ).get(role, FALLBACK)


def ansi_24bit(*, color: str) -> str:
    """Convert a hexadecimal color to an ANSI foreground sequence"""
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        try:
            r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
            return f"38;2;{r};{g};{b}"
        except ValueError:
            return "38;5;75"
    return "38;5;75"


def set_theme(*, name: str, settings: SettingsPort) -> None:
    """Persist a built-in theme and clear custom colors"""
    settings.set_value(key="theme", value=name)
    settings.set_value(key="theme_custom", value={})


def set_custom_color(*, role: str, color: str, settings: SettingsPort) -> None:
    """Persist one custom color over the active built-in theme"""
    custom = settings.get(key="theme_custom", default={})

    if not isinstance(custom, dict):
        custom = {}

    custom[role] = color
    settings.set_value(key="theme_custom", value=custom)


def reset_custom(*, settings: SettingsPort) -> None:
    """Clear all custom colors from the active theme"""
    settings.set_value(key="theme_custom", value={})


def get_active_theme_name(*, settings: SettingsPort) -> str:
    """Return the valid configured built-in theme name"""
    name = settings.get(key="theme", default=DEFAULT_THEME)
    if isinstance(name, str) and name in BUILTIN_THEMES:
        return name
    return DEFAULT_THEME


def has_custom_overrides(*, settings: SettingsPort) -> bool:
    """Report whether custom role colors are configured"""
    custom = settings.get(key="theme_custom", default={})
    return isinstance(custom, dict) and len(custom) > 0


def list_themes() -> list[str]:
    """Return built-in theme names in display order"""
    return list(BUILTIN_THEMES.keys())
