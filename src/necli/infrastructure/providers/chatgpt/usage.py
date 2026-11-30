from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.providers.base import normalize_proxy_url
from necli.infrastructure.providers.chatgpt.auth import chatgpt_auth_status, get_chatgpt_access

CHATGPT_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_CACHE_TTL = 30.0

_snapshots: dict[str, dict[str, Any]] = {}
_fetched_at: dict[str, float] = {}
_refresh_lock = asyncio.Lock()
_background_tasks: set[asyncio.Task] = set()
_listeners: dict[str, set[Callable[[dict[str, Any]], None]]] = {}


def parse_chatgpt_weekly_usage(data: Any) -> dict[str, Any] | None:
    """Extract subscription windows without assuming primary/secondary placement"""
    if not isinstance(data, dict):
        return None
    rate_limit = data.get("rate_limit")
    if not isinstance(rate_limit, dict):
        return None

    windows: list[dict[str, Any]] = []
    five_hour_remaining = None
    five_hour_reset_after_seconds = None

    for name in ("primary_window", "secondary_window"):
        window = rate_limit.get(name)
        if not isinstance(window, dict):
            continue
        try:
            seconds = int(window.get("limit_window_seconds") or 0)
            used = float(window["used_percent"])
        except (KeyError, TypeError, ValueError):
            continue

        if seconds == 18000:  # Five hours in seconds
            five_hour_remaining = 100.0 - min(100.0, max(0.0, used))
            five_hour_reset_after_seconds = _reset_after_seconds(window=window)

        if seconds >= 7 * 24 * 60 * 60 * 6 / 7:
            windows.append(
                {**window, "limit_window_seconds": seconds, "used_percent": used}
            )

    if not windows:
        secondary = rate_limit.get("secondary_window")
        if isinstance(secondary, dict) and not secondary.get("limit_window_seconds"):
            try:
                windows.append(
                    {**secondary, "used_percent": float(secondary["used_percent"])}
                )
            except (KeyError, TypeError, ValueError):
                pass
    if not windows:
        if five_hour_remaining is not None:
            return {
                "five_hour_remaining_percent": five_hour_remaining,
                "five_hour_reset_after_seconds": five_hour_reset_after_seconds,
            }

        return None

    weekly = max(windows, key=lambda item: int(item.get("limit_window_seconds") or 0))
    used = min(100.0, max(0.0, float(weekly["used_percent"])))
    return {
        "five_hour_remaining_percent": five_hour_remaining,
        "five_hour_reset_after_seconds": five_hour_reset_after_seconds,
        "used_percent": used,
        "remaining_percent": 100.0 - used,
        "reset_after_seconds": _reset_after_seconds(window=weekly),
        "reset_at": weekly.get("reset_at"),
        "window_seconds": int(weekly.get("limit_window_seconds") or 0),
        "plan_type": data.get("plan_type"),
    }


def _reset_after_seconds(*, window: dict[str, Any]) -> int | None:
    """Return the number of seconds until a usage window resets"""
    value = window.get("reset_after_seconds")

    if value is not None:
        try:
            return max(0, math.ceil(float(value)))
        except (TypeError, ValueError):
            pass

    reset_at = window.get("reset_at")

    if not isinstance(reset_at, str):
        return None

    try:
        reset_time = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
    except ValueError:
        return None

    if reset_time.tzinfo is None:
        reset_time = reset_time.replace(tzinfo=timezone.utc)

    return max(0, math.ceil((reset_time - datetime.now(timezone.utc)).total_seconds()))


def get_cached_chatgpt_usage(*, provider_id: str = "chatgpt") -> dict[str, Any] | None:
    """Read the cached subscription limits for one account"""
    snapshot = _snapshots.get(provider_id)

    if snapshot is None:
        return None

    elapsed = int(time.monotonic() - _fetched_at[provider_id])
    values = dict(snapshot)

    for field in ("five_hour_reset_after_seconds", "reset_after_seconds"):
        seconds = values.get(field)

        if seconds is not None:
            values[field] = max(0, seconds - elapsed)

    return values


def clear_chatgpt_usage_cache(*, provider_id: str = "chatgpt") -> None:
    """Discard cached limits for only the selected account"""
    _snapshots.pop(provider_id, None)
    _fetched_at.pop(provider_id, None)


def subscribe_chatgpt_usage(
    listener: Callable[[dict[str, Any]], None],
    *, provider_id: str = "chatgpt",
) -> Callable[[], None]:
    """Notify UI consumers only about their selected account"""
    listeners = _listeners.setdefault(provider_id, set())
    listeners.add(listener)

    def unsubscribe() -> None:
        """Detach this account's usage listener"""
        listeners.discard(listener)

    return unsubscribe


def _notify_listeners(*, snapshot: dict[str, Any], provider_id: str) -> None:
    """Publish limits to listeners belonging to the refreshed account"""
    for listener in tuple(_listeners.get(provider_id, ())):
        try:
            listener(dict(snapshot))
        except Exception as exc:
            logger.debug("ChatGPT usage listener failed: {}", exc)


async def refresh_chatgpt_usage(
    *, provider_id: str = "chatgpt", force: bool = False, proxy: str = ""
) -> dict[str, Any] | None:
    """Refresh the selected account limits without blocking provider requests"""
    now = time.monotonic()
    snapshot = get_cached_chatgpt_usage(provider_id=provider_id)

    if snapshot is not None and not force and now - _fetched_at[provider_id] < _CACHE_TTL:
        return snapshot

    async with _refresh_lock:
        now = time.monotonic()
        snapshot = get_cached_chatgpt_usage(provider_id=provider_id)
        cache_ttl = _CACHE_TTL

        if force:
            cache_ttl = 2.0

        if snapshot is not None and now - _fetched_at[provider_id] < cache_ttl:
            return snapshot

        try:
            proxy = normalize_proxy_url(proxy=proxy)

            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0), trust_env=False, proxy=proxy or None
            ) as client:
                response: httpx.Response | None = None
                for refresh_token in (False, True):
                    token, account_id = await get_chatgpt_access(
                        provider_id=provider_id, force_refresh=refresh_token, proxy=proxy
                    )
                    headers = {
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        "Originator": "necli",
                        "User-Agent": "necli/1.0",
                    }
                    if account_id:
                        headers["ChatGPT-Account-Id"] = account_id
                    response = await client.get(CHATGPT_USAGE_URL, headers=headers)
                    if response.status_code != 401 or refresh_token:
                        break
                assert response is not None
                response.raise_for_status()
                parsed = parse_chatgpt_weekly_usage(response.json())
                if parsed is not None:
                    _fetched_at[provider_id] = time.monotonic()
                    _snapshots[provider_id] = parsed
                    _notify_listeners(snapshot=parsed, provider_id=provider_id)
        except Exception as exc:
            logger.debug("ChatGPT usage refresh failed: {}", exc)
        return get_cached_chatgpt_usage(provider_id=provider_id)


def schedule_chatgpt_usage_refresh(*, provider_id: str, proxy: str, force: bool = True) -> None:
    """Refresh the selected account without blocking the caller"""
    task = asyncio.create_task(coro=refresh_chatgpt_usage(provider_id=provider_id, force=force, proxy=proxy))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


class ChatGPTDefinitionSource(Protocol):
    """Read provider definitions without coupling usage refresh to registry construction."""

    def get_definitions(self) -> Mapping[str, ApiProviderDefinition]:
        """Return provider definitions for the owning run."""


async def refresh_connected_chatgpt_usage(
    *, registry: ChatGPTDefinitionSource, force: bool = False
) -> dict[str, Any] | None:
    """Refresh usage using the caller's provider registry and configured proxy."""
    result = None

    for definition in registry.get_definitions().values():
        if definition.type != "chatgpt":
            continue

        if not chatgpt_auth_status(provider_id=definition.id).get("authenticated"):
            continue

        result = await refresh_chatgpt_usage(provider_id=definition.id, force=force, proxy=definition.proxy)

    return result


def schedule_connected_chatgpt_usage_refresh(
    *, registry: ChatGPTDefinitionSource, force: bool = False
) -> None:
    """Schedule a refresh for the caller's registry, without a global provider locator."""
    task = asyncio.create_task(
        refresh_connected_chatgpt_usage(registry=registry, force=force),
        name="chatgpt-usage-refresh",
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
