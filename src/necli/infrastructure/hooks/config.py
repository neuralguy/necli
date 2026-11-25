from __future__ import annotations

import json
from typing import Any

from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import HOOKS_FILE
from necli.infrastructure.hooks.schema import HookMatcher, HookSpec
from necli.infrastructure.plugins import FilesystemPluginManager

_cache: dict[str, list[HookMatcher]] | None = None
_cache_mtime: float = -1.0


def _normalize_event_value(raw: Any) -> list[HookMatcher]:
    """Parse matcher groups or flat hook specifications for one event"""
    if not isinstance(raw, list):
        return []

    matchers: list[HookMatcher] = []
    flat: list[HookSpec] = []

    for item in raw:
        if not isinstance(item, dict):
            continue

        if "hooks" in item:
            try:
                matchers.append(HookMatcher.from_dict(d=item))
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                logger.warning(f"Skipping invalid hook matcher: {error}")
        elif "type" in item or "command" in item or "url" in item:
            try:
                flat.append(HookSpec.from_dict(d=item))
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                logger.warning(f"Skipping invalid hook: {error}")

    if flat:
        matchers.append(HookMatcher(matcher="*", hooks=flat))

    return matchers


def _load_user_hooks() -> dict[str, list[HookMatcher]]:
    """Return hook matchers grouped by event with an mtime-based cache"""
    global _cache, _cache_mtime

    try:
        mtime = HOOKS_FILE.stat().st_mtime
    except OSError:
        _cache, _cache_mtime = {}, -1.0

        return {}

    if _cache is not None and mtime == _cache_mtime:
        return _cache

    try:
        data = json.loads(HOOKS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
        logger.warning(f"Hook configuration load failed for {HOOKS_FILE}: {error}")
        _cache, _cache_mtime = {}, mtime

        return _cache

    result: dict[str, list[HookMatcher]] = {}

    if isinstance(data, dict):
        nested_events = data.get("hooks")

        if isinstance(nested_events, dict):
            events = nested_events
        else:
            events = data

        for event, raw in events.items():
            if event not in {"PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop"}:
                continue

            matchers = _normalize_event_value(raw=raw)

            if matchers:
                result[event] = matchers

    _cache, _cache_mtime = result, mtime

    return result


def load_hooks() -> dict[str, list[HookMatcher]]:
    """Merge user hooks with enabled plugin hooks without caching plugin state"""
    result = {event: list(groups) for event, groups in _load_user_hooks().items()}

    for event, raw in FilesystemPluginManager().hooks().items():
        result.setdefault(event, []).extend(_normalize_event_value(raw=raw))

    return result


def has_hooks(event: str | None = None) -> bool:
    """Report whether any hooks or hooks for one event are configured"""
    cfg = load_hooks()

    if event is None:
        return bool(cfg)

    return bool(cfg.get(event))
