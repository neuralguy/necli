from __future__ import annotations

from necli.interfaces.shared.localization import SUPPORTED_LANGS, Localization, t

try:
    from aiogram.types import (
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        KeyboardButton,
        ReplyKeyboardMarkup,
    )
except ModuleNotFoundError as exc:
    if exc.name != "aiogram" and not (exc.name or "").startswith("aiogram."):
        raise
    InlineKeyboardButton = InlineKeyboardMarkup = KeyboardButton = ReplyKeyboardMarkup = None


def _require_aiogram() -> None:
    if InlineKeyboardMarkup is None:
        raise RuntimeError("Telegram keyboards require the optional aiogram package")


_SESSIONS_BUTTON_KEY = "tgm.btn_sessions"
_REPLY_BUTTONS = (
    (("tgm.btn_new", "/new"),),
    (("tgm.btn_settings", "/settings"), ("tgm.btn_status", "/status")),
    (("tgm.btn_mode", "/mode"), ("tgm.btn_compress", "/compress")),
)

_CONTROL_BUTTONS = (
    (("tgm.btn_screen", "/screen"),),
    (("tgm.btn_lclick", "/lclick"), ("tgm.btn_rclick", "/rclick")),
    (("tgm.btn_lclick2", "/lclick2"), ("tgm.btn_type", "/type")),
    (("tgm.back", "/control_back"),),
)


def _capitalize_label(*, text: str) -> str:
    """Uppercase the first letter without changing symbols or the rest of the label"""

    for index, character in enumerate(text):
        if character.isalpha():
            return f"{text[:index]}{character.upper()}{text[index + 1:]}"

    return text


def build_inline_keyboard(rows: list):
    """Build an inline keyboard from button rows"""
    _require_aiogram()
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=_capitalize_label(text=text), callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def topic_link(*, url: str, localization: Localization) -> InlineKeyboardMarkup:
    """Open a native private chat topic without switching the running task"""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=localization.t(key="tgm.topic_open"), url=url)]])


def build_settings_keyboard(*, silent_enabled: bool, localization: Localization) -> InlineKeyboardMarkup:
    """Build settings controls with the current silent delivery state"""
    status_key = "tgm.disabled"

    if silent_enabled:
        status_key = "tgm.enabled"

    return build_inline_keyboard(
        rows=[
            [
                (localization.t(key="tgm.btn_models"), "menu:models"),
                (localization.t(key="tgm.btn_providers"), "menu:providers"),
            ],
            [
                (localization.t(key="tgm.btn_params"), "menu:params"),
                (localization.t(key="tgm.btn_role"), "menu:role"),
            ],
            [
                (localization.t(key="tgm.btn_helpers"), "menu:helpers"),
                (localization.t(key="tgm.btn_autoprune"), "menu:autoprune"),
            ],
            [
                (f"🛠 {localization.t(key='tools.title')}", "menu:tools"),
                (localization.t(key="tgm.btn_permissions"), "menu:permissions"),
            ],
            [
                (localization.t(key="tgm.btn_skills"), "menu:skills"),
                (f"🧩 {localization.t(key='plugin.title')}", "menu:plugins"),
            ],
            [
                (f"🔌 {localization.t(key='mcp.title')}", "menu:mcp"),
                (f"📝 {localization.t(key='lsp.title')}", "menu:lsp"),
            ],
            [
                (localization.t(key="tgm.btn_agents"), "menu:agents"),
                (f"🌐 {localization.t(key='lang.title')}", "menu:language"),
            ],
            [(f"{localization.t(key='tgm.btn_silent')}: {localization.t(key=status_key)}", "settings:silent")],
        ]
    )


def bot_commands(*, localization: Localization, threaded: bool = False) -> list[tuple[str, str]]:
    """List the localized slash commands advertised by the bot"""
    commands = [
        ("start", localization.t(key="tgm.cmd_start")),
        ("help", localization.t(key="tgm.cmd_help")),
        ("export", localization.t(key="tgm.cmd_export")),
    ]

    if threaded:
        commands.insert(1, ("menu", localization.t(key="tgm.cmd_menu")))

    return commands


def back_row(target: str = "menu:settings", *, localization: Localization) -> list:
    """Build the standard back navigation row"""
    return [(localization.t(key="tgm.back"), target)]


def _labels(rows, *, localization: Localization) -> dict[str, str]:
    """Return localized labels for the buttons of one layout"""
    return {button[0]: _capitalize_label(text=localization.t(key=button[0])) for row in rows for button in row}


def _localized_labels(*, key: str) -> set[str]:
    """Return the rendered button label in every supported language"""
    return {_capitalize_label(text=t(key=key, language=language)) for language in SUPPORTED_LANGS}


def _aliases(rows) -> dict[str, str]:
    """Map button labels in every supported language to their bridge slash commands"""
    return {
        label: command
        for row in rows
        for key, command in row
        if command is not None
        for label in _localized_labels(key=key)
    }


def _markup(rows, *, localization: Localization) -> ReplyKeyboardMarkup:
    """Build one persistent reply keyboard layout"""
    labels = _labels(rows=rows, localization=localization)
    _require_aiogram()
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=labels[button[0]]) for button in row] for row in rows],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def _reply_rows(*, desktop_control: bool) -> tuple:
    """Include the desktop control button only when it is registered"""
    session_row = ((_SESSIONS_BUTTON_KEY, None),)

    if desktop_control:
        session_row += (("tgm.btn_control", "/control"),)

    return (*_REPLY_BUTTONS, session_row)


def reply_aliases(*, desktop_control: bool = True) -> dict[str, str]:
    """Map main-keyboard labels to their bridge slash commands in all languages"""
    return _aliases(rows=_reply_rows(desktop_control=desktop_control))


def control_aliases() -> dict[str, str]:
    """Map remote-control labels to their bridge slash commands in all languages"""
    return _aliases(rows=_CONTROL_BUTTONS)


def sessions_button_labels() -> set[str]:
    """Return case-insensitive session button labels in all languages"""
    return {label.lower() for label in _localized_labels(key=_SESSIONS_BUTTON_KEY)}


def build_reply_keyboard(*, localization: Localization, desktop_control: bool = True) -> ReplyKeyboardMarkup:
    """Build the persistent main Telegram reply keyboard"""
    return _markup(rows=_reply_rows(desktop_control=desktop_control), localization=localization)


def _inline_controls(*, rows: tuple, localization: Localization) -> InlineKeyboardMarkup:
    """Build buttons that dispatch commands from their own message thread"""
    buttons = []

    for row in rows:
        items = []

        for key, command in row:
            callback = "home:sessions"

            if command is not None:
                callback = f"cmd:{command}"

            items.append((localization.t(key=key), callback))

        buttons.append(items)

    return build_inline_keyboard(rows=buttons)


def build_main_keyboard(*, localization: Localization, desktop_control: bool, threaded: bool) -> InlineKeyboardMarkup | ReplyKeyboardMarkup:
    """Use message-bound main controls in threaded chats"""
    if threaded:
        return _inline_controls(rows=_reply_rows(desktop_control=desktop_control), localization=localization)

    return build_reply_keyboard(localization=localization, desktop_control=desktop_control)


def build_control_keyboard(*, localization: Localization, threaded: bool = False) -> InlineKeyboardMarkup | ReplyKeyboardMarkup:
    """Use message-bound remote controls in threaded chats"""
    if threaded:
        return _inline_controls(rows=_CONTROL_BUTTONS, localization=localization)

    return _markup(rows=_CONTROL_BUTTONS, localization=localization)
