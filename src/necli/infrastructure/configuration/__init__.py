from typing import cast

from necli.infrastructure.persistence.settings_store import BASE_DIR as BASE_DIR
from necli.infrastructure.persistence.settings_store import get as get
from necli.infrastructure.persistence.settings_store import set_value as set_value

SESSIONS_DIR = BASE_DIR / "sessions"



def get_active_api() -> str:
    """Return the active provider identifier"""
    return cast(str, get(key="active_api", default=""))


def get_active_api_model() -> str:
    """Return the active provider model identifier"""
    return cast(str, get(key="active_api_model", default=""))
