"""Expose the general configuration interface and initialize data directories

Functions:
    get_active_api: Returns the active provider identifier
    set_active_api: Persists the active provider identifier
    get_active_api_model: Returns the active provider model identifier
    set_active_api_model: Persists the active provider model identifier
    get_telegram_bot_token: Returns the Telegram bot token
    set_telegram_bot_token: Persists the Telegram bot token
    get_telegram_chat_id: Returns the Telegram chat identifier
    set_telegram_chat_id: Persists the Telegram chat identifier
    get_telegram_enabled: Reports whether the Telegram bridge is enabled
    set_telegram_enabled: Persists whether the Telegram bridge is enabled
    get_telegram_silent_mode: Reports whether turn messages wait for completion before delivery
    set_telegram_silent_mode: Persists whether turn messages wait for completion before delivery
    get_telegram_show_thinking: Reports whether reasoning is mirrored to Telegram
    set_telegram_show_thinking: Persists whether reasoning is mirrored to Telegram
    get_telegram_tool_io: Reports whether tool input and output are mirrored to Telegram
    set_telegram_tool_io: Persists whether tool input and output are mirrored to Telegram
    get_telegram_assistant_header: Reports whether mirrored replies include a header
    set_telegram_assistant_header: Persists whether mirrored replies include a header
    get_telegram_approve: Reports whether tool approval is available through Telegram
    set_telegram_approve: Persists whether tool approval is available through Telegram
"""

from typing import cast

from config.constants import IGNORE_DIRS as IGNORE_DIRS
from config.constants import READ_ONLY_TOOLS as READ_ONLY_TOOLS
from config.constants import TARGET_MODEL as TARGET_MODEL
from config.constants import is_ignored_dir as is_ignored_dir
from config.i18n import t as t
from config.paths import BASE_DIR as BASE_DIR
from config.paths import SESSIONS_DIR as SESSIONS_DIR
from config.paths import ensure_dirs
from config.settings import get as get
from config.settings import set_value as set_value
from config.ui import ui as ui

ensure_dirs()


def get_active_api() -> str:
    """Return the active provider identifier"""
    return cast(str, get(key="active_api", default=""))


def set_active_api(provider_id: str) -> None:
    """Persist the active provider identifier"""
    set_value(key="active_api", value=provider_id)


def get_active_api_model() -> str:
    """Return the active provider model identifier"""
    return cast(str, get(key="active_api_model", default=""))


def set_active_api_model(model_id: str) -> None:
    """Persist the active provider model identifier"""
    set_value(key="active_api_model", value=model_id)


def get_telegram_bot_token() -> str:
    """Return the Telegram bot token"""
    return cast(str, get(key="telegram_bot_token", default=""))


def set_telegram_bot_token(token: str) -> None:
    """Persist the Telegram bot token"""
    set_value(key="telegram_bot_token", value=token)


def get_telegram_chat_id() -> str:
    """Return the Telegram chat identifier"""
    return cast(str, get(key="telegram_chat_id", default=""))


def set_telegram_chat_id(chat_id: str) -> None:
    """Persist the Telegram chat identifier"""
    set_value(key="telegram_chat_id", value=chat_id)


def get_telegram_enabled() -> bool:
    """Report whether the Telegram bridge is enabled"""
    return bool(get(key="telegram_enabled", default=False))


def set_telegram_enabled(enabled: bool) -> None:
    """Persist whether the Telegram bridge is enabled"""
    set_value(key="telegram_enabled", value=enabled)


def get_telegram_silent_mode() -> bool:
    """Report whether turn messages wait for completion before delivery"""
    return bool(get(key="telegram_silent_mode", default=False))


def set_telegram_silent_mode(enabled: bool) -> None:
    """Persist whether turn messages wait for completion before delivery"""
    set_value(key="telegram_silent_mode", value=enabled)


def get_telegram_show_thinking() -> bool:
    """Report whether reasoning is mirrored to Telegram"""
    return bool(get(key="telegram_show_thinking", default=False))


def set_telegram_show_thinking(enabled: bool) -> None:
    """Persist whether reasoning is mirrored to Telegram"""
    set_value(key="telegram_show_thinking", value=enabled)


def get_telegram_tool_io() -> bool:
    """Report whether tool input and output are mirrored to Telegram"""
    return bool(get(key="telegram_tool_io", default=True))


def set_telegram_tool_io(enabled: bool) -> None:
    """Persist whether tool input and output are mirrored to Telegram"""
    set_value(key="telegram_tool_io", value=enabled)


def get_telegram_assistant_header() -> bool:
    """Report whether mirrored replies include an assistant header"""
    return bool(get(key="telegram_assistant_header", default=False))


def set_telegram_assistant_header(enabled: bool) -> None:
    """Persist whether mirrored replies include an assistant header"""
    set_value(key="telegram_assistant_header", value=enabled)


def get_telegram_approve() -> bool:
    """Report whether tool approval is available through Telegram"""
    return bool(get(key="telegram_approve", default=False))


def set_telegram_approve(enabled: bool) -> None:
    """Persist whether tool approval is available through Telegram"""
    set_value(key="telegram_approve", value=enabled)
