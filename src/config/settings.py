"""Persist and type-check general application settings

Objects:
    _DEFAULT_CONFIG: Stores built-in values for settings read throughout the application
    _config_cache: Holds the current immutable-by-contract configuration snapshot
    _config_load_failed: Prevents writes after an unreadable file was replaced with defaults in memory
    _CONFIG_LOCK: Serializes configuration reads and writes

Functions:
    _load_config: Loads and caches the merged configuration
    _save_config: Persists and publishes a configuration snapshot
    get: Returns an isolated setting value compatible with the supplied default
    _type_ok: Checks stored-value compatibility with a supplied default
    memory_enabled: Reports whether persistent memory and its tool are enabled
    set_value: Persists one setting through copy-on-write
"""

from __future__ import annotations

import copy
import json
import numbers
import threading
from typing import TypeVar, overload

from config.atomic import atomic_write_json
from config.logger import logger
from config.paths import CONFIG_FILE

T = TypeVar("T")

_DEFAULT_CONFIG: dict[str, object] = {
    "model": "Claude Opus 5",
    "stream_idle_timeout": 180,
    "active_api": "",
    "active_api_model": "",
    "goal_provider": "",
    "goal_model": "",
    "helper_provider": "",
    "helper_model": "",
    "image_provider": "",
    "image_model": "",
    "image_model_mode": "fallback",
    "helper_compress": True,
    "helper_autoprune": True,
    "helper_recap": True,
    "helper_poke": False,
    "helper_commit": False,
    "helper_reflect": False,
    "helper_insights": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_enabled": False,
    "telegram_silent_mode": False,
    # Desktop notifications report long completed turns while the terminal is unfocused
    "notifications_enabled": True,
    # Background update check against the default remote branch and startup offer
    "update_check_enabled": True,
    "disabled_tools": [],
    "user_prompt_enabled": True,
    "active_user_prompt": "",
    "memory_enabled": True,
    "display_full_blocks_compact": [],
    "display_full_blocks_full": ["*"],
    # Background completion resumes an idle agent without interrupting typed input
    "background_autoresume": True,
    "temperature": None,
    "max_tokens": 0,
    "reasoning_effort": "",
    "thinking": False,
    "language": "en",
    # Global HTTP or SOCKS proxy used when a provider has no specific proxy
    "proxy": "",
    # Shared autoprune values and mode remain migration sources for feature profiles
    "autoprune_enabled": True,
    "autoprune_mode": "all",
    "autoprune_file_dedup": True,
    "autoprune_tool_folding": True,
    "autoprune_context_compaction": True,
    "autoprune_safety_compress": True,
    "autoprune_compress_every_rounds": 10,
    "autoprune_compress_at_tokens": 200_000,
    "autoprune_tool_fold_rounds": 5,
    "autoprune_keep_recent_rounds": 10,
    "autoprune_min_context_tokens": 100_000,
    "autoprune_safety_percent": 90,
}

_config_cache: dict | None = None
_config_load_failed = False
_CONFIG_LOCK = threading.RLock()


def _load_config() -> dict:
    """Load and cache defaults overlaid by the persisted configuration"""
    global _config_cache, _config_load_failed
    with _CONFIG_LOCK:
        if _config_cache is not None:
            return _config_cache

        data: dict = {}
        _config_load_failed = False
        if CONFIG_FILE.exists():
            try:
                loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    logger.warning(
                        f"Config load failed for {CONFIG_FILE}: root must be a JSON object"
                    )
                    _config_load_failed = True
                    data = {}
                else:
                    data = loaded
            except (json.JSONDecodeError, OSError) as error:
                logger.warning(f"Config load failed for {CONFIG_FILE}: {error}")
                _config_load_failed = True
                data = {}

        merged = copy.deepcopy(_DEFAULT_CONFIG)
        merged.update(data)
        _config_cache = merged
        return merged


def _save_config(data: dict) -> bool:
    """Persist a configuration snapshot and publish it to readers"""
    global _config_cache
    with _CONFIG_LOCK:
        if _config_load_failed:
            logger.warning(f"Refusing to overwrite unreadable config file: {CONFIG_FILE}")
            return False
        try:
            atomic_write_json(CONFIG_FILE, data)
            # Publish an isolated snapshot only after persistence succeeds
            _config_cache = copy.deepcopy(data)
            return True
        except OSError as error:
            logger.error(f"Config save failed for {CONFIG_FILE}: {error}")
            raise


@overload
def get(key: str) -> object:
    """Describe a setting read without a typed default"""
    ...


@overload
def get(key: str, default: T) -> T:
    """Describe a setting read with a typed default"""
    ...


def get(key: str, default: object = None) -> object:
    """Return an isolated setting compatible with the supplied default"""

    with _CONFIG_LOCK:
        value = _load_config().get(key, default)

        if default is not None and value is not None and not _type_ok(
            value=value, default=default
        ):
            value = default

        if isinstance(value, (dict, list, set)):
            return copy.deepcopy(value)

        return value


def _type_ok(value: object, default: object) -> bool:
    """Check stored-value compatibility while treating booleans as non-numeric"""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, numbers.Number):
        return isinstance(value, numbers.Number) and not isinstance(value, bool)
    return isinstance(value, type(default))


def memory_enabled() -> bool:
    """Return whether persistent memory and its tool are enabled"""
    return bool(get(key="memory_enabled", default=True))


def set_value(key: str, value: object) -> None:
    """Persist one setting without exposing mutable cached state"""

    with _CONFIG_LOCK:
        # Preserve the published snapshot until persistence succeeds
        cfg = copy.deepcopy(_load_config())
        cfg[key] = copy.deepcopy(value)
        saved = _save_config(data=cfg)

    if saved:
        logger.debug(f"Config set: {key}")
