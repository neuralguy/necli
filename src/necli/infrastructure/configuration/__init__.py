from typing import cast

from necli.infrastructure.persistence.settings_store import BASE_DIR as BASE_DIR
from necli.infrastructure.persistence.settings_store import get as get
from necli.infrastructure.persistence.settings_store import set_value as set_value

SESSIONS_DIR = BASE_DIR / "sessions"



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
