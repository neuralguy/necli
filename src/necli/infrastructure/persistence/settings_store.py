from __future__ import annotations

import copy
import json
import numbers
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar, overload

from loguru import logger

from necli.core.ports.decisions import SUBQ_API_KEY_SETTING
from necli.infrastructure.persistence.atomic import atomic_write_json, lock_file

T = TypeVar("T")

def resolve_base_dir() -> Path:
    """Find the shared runtime home without importing a config package child."""
    env = os.environ.get("NECLI_HOME")
    if env:
        return Path(env).expanduser().resolve()
    checkout = Path(__file__).resolve().parents[4]
    if (checkout / "pyproject.toml").is_file() and (checkout / "src" / "necli").is_dir():
        return checkout / ".data"
    return Path.home() / ".necli"


BASE_DIR = resolve_base_dir()
CONFIG_FILE = BASE_DIR / "config.json"

_DEFAULT_CONFIG: dict[str, object] = {
    "model": "Claude Opus 5",
    "stream_idle_timeout": 180,
    "active_api": "",
    "active_api_model": "",
    "mentor_provider": "",
    "mentor_model": "",
    "mentor_enabled": False,
    "mentor_instructions": "",
    "mentor_max_rounds": 10,
    "helper_provider": "",
    "helper_model": "",
    "image_provider": "",
    "image_model": "",
    "image_model_mode": "fallback",
    "groq_transcription_api_key": "",
    SUBQ_API_KEY_SETTING: "",
    "helper_compress": True,
    "helper_autoprune": True,
    "helper_recap": True,
    "helper_poke": False,
    "helper_reflect": False,
    "helper_insights": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_enabled": False,
    "telegram_silent_mode": False,
    "telegram_silent_tool_dump": True,
    # Desktop notifications report long completed turns while the terminal is unfocused
    "notifications_enabled": True,
    # Background update check against the default remote branch and startup offer
    "update_check_enabled": True,
    "disabled_tools": [],
    "user_prompt_enabled": True,
    "active_user_prompt": "",
    # Background completion resumes an idle agent without interrupting typed input
    "background_autoresume": True,
    "temperature": None,
    "max_tokens": 0,
    "reasoning_effort": "",
    "pro": False,
    "fast": False,
    "thinking": False,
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
_config_revision: tuple[Path, tuple[int, int] | None] | None = None
_config_load_failed = False
_CONFIG_LOCK = threading.RLock()


def _load_config() -> dict:
    """Load and cache defaults overlaid by the persisted configuration"""
    global _config_cache, _config_revision, _config_load_failed
    with _CONFIG_LOCK:
        revision = (CONFIG_FILE, None)
        data: dict = {}

        try:
            try:
                info = CONFIG_FILE.stat()
            except FileNotFoundError:
                pass
            else:
                revision = (CONFIG_FILE, (info.st_ino, info.st_mtime_ns))

            if _config_cache is not None and revision == _config_revision:
                return _config_cache

            _config_load_failed = False

            if revision[1] is not None:
                loaded = json.loads(s=CONFIG_FILE.read_text(encoding="utf-8"))

                if not isinstance(loaded, dict):
                    raise ValueError("root must be a JSON object")

                data = loaded
        except (ValueError, OSError) as error:
            logger.warning(f"Config load failed for {CONFIG_FILE}: {error}")
            _config_load_failed = True

            if _config_cache is not None:
                _config_revision = revision
                return _config_cache

        merged = copy.deepcopy(_DEFAULT_CONFIG)
        merged.update(data)
        _config_cache = merged
        _config_revision = revision
        return merged


def _save_config(data: dict) -> bool:
    """Persist a configuration snapshot and publish it to readers"""
    global _config_cache
    with _CONFIG_LOCK:
        if _config_load_failed:
            logger.warning(f"Refusing to overwrite unreadable config file: {CONFIG_FILE}")
            return False
        try:
            atomic_write_json(path=CONFIG_FILE, data=data)
            _config_cache = None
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
    return read_value(data=_load_config(), key=key, default=default)


def snapshot() -> dict[str, object]:
    """Capture the saved defaults from a single configuration revision"""
    return copy.deepcopy(_load_config())


def read_value(*, data: dict[str, object], key: str, default: object = None) -> object:
    """Return a typed value without exposing mutable settings"""
    value = data.get(key, default)

    if default is not None and value is not None and not _type_ok(value=value, default=default):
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


@contextmanager
def edit_object(*, key: str) -> Iterator[dict]:
    """Merge edits to one shared settings object with concurrent writers"""
    with _CONFIG_LOCK, lock_file(path=CONFIG_FILE.with_suffix(suffix=".lock")):
        cfg = _load_config().copy()
        value = cfg.get(key)

        if isinstance(value, dict):
            value = copy.deepcopy(value)
        else:
            value = {}

        cfg[key] = value
        yield value
        _save_config(data=cfg)


def set_values(*, values: dict[str, object]) -> bool:
    """Commit related defaults together without overwriting independent writes"""
    with _CONFIG_LOCK, lock_file(path=CONFIG_FILE.with_suffix(suffix=".lock")):
        cfg = {**_load_config(), **copy.deepcopy(values)}
        saved = _save_config(data=cfg)

    if saved:
        logger.debug(f"Config set: {', '.join(values)}")

    return saved


def set_value(key: str, value: object) -> None:
    """Persist one setting"""
    set_values(values={key: value})
