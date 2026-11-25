from __future__ import annotations

import asyncio

import pytest

from necli.infrastructure.providers.chatgpt import usage


class FakeResponse:
    """Minimal stand-in for one usage HTTP reply"""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        """Return the configured payload"""
        return self.payload

    def raise_for_status(self) -> None:
        """Raise only for non-200 statuses"""
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeHTTPClient:
    """Fake httpx.AsyncClient serving one configured response"""

    payload: dict = {}
    requests: list[dict] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs

    async def __aenter__(self) -> FakeHTTPClient:
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def get(self, url: str, headers: dict | None = None) -> FakeResponse:
        """Record one usage request and return the configured reply"""
        FakeHTTPClient.requests.append({"url": url, "headers": headers or {}})
        return FakeResponse(payload=FakeHTTPClient.payload)


def _fake_http_client(monkeypatch: pytest.MonkeyPatch, payload: dict) -> list[dict]:
    """Build a fake HTTP client class replacing httpx.AsyncClient"""
    FakeHTTPClient.payload = payload
    FakeHTTPClient.requests = []
    monkeypatch.setattr(usage.httpx, "AsyncClient", FakeHTTPClient)
    return FakeHTTPClient.requests


def _fake_access(monkeypatch: pytest.MonkeyPatch, token: str = "t") -> None:
    """Patch get_chatgpt_access to return fixed credentials"""

    async def _access(*, provider_id: str, force_refresh: bool = False) -> tuple[str, str]:
        """Return fixed credentials for the selected account"""
        assert provider_id == "chatgpt"
        return token, "acc-1"

    monkeypatch.setattr(usage, "get_chatgpt_access", _access)


def test_parse_usage_with_weekly_and_five_hour_windows() -> None:
    """Weekly and five-hour windows land in one snapshot with both countdowns"""
    data = {
        "plan_type": "plus",
        "rate_limit": {
            "primary_window": {
                "limit_window_seconds": 604800,
                "used_percent": 25.0,
                "reset_after_seconds": 100,
            },
            "secondary_window": {
                "limit_window_seconds": 18000,
                "used_percent": 10.0,
                "reset_after_seconds": 50,
            },
        },
    }

    parsed = usage.parse_chatgpt_weekly_usage(data)

    assert parsed is not None
    assert parsed["used_percent"] == 25.0
    assert parsed["remaining_percent"] == 75.0
    assert parsed["reset_after_seconds"] == 100
    assert parsed["window_seconds"] == 604800
    assert parsed["plan_type"] == "plus"
    assert parsed["five_hour_remaining_percent"] == 90.0
    assert parsed["five_hour_reset_after_seconds"] == 50


def test_parse_weekly_usage_from_secondary_window() -> None:
    """A long secondary window is picked as the weekly limit"""
    data = {
        "rate_limit": {
            "secondary_window": {
                "limit_window_seconds": 1209600,
                "used_percent": 50.0,
                "reset_after_seconds": 200,
            }
        }
    }

    parsed = usage.parse_chatgpt_weekly_usage(data)

    assert parsed is not None
    assert parsed["used_percent"] == 50.0
    assert parsed["remaining_percent"] == 50.0
    assert parsed["reset_after_seconds"] == 200


def test_parse_usage_with_only_five_hour_window() -> None:
    """A lone five-hour window yields only the five-hour fields"""
    data = {
        "rate_limit": {
            "primary_window": {
                "limit_window_seconds": 18000,
                "used_percent": 40.0,
                "reset_after_seconds": 900,
            }
        }
    }

    parsed = usage.parse_chatgpt_weekly_usage(data)

    assert parsed is not None
    assert "used_percent" not in parsed
    assert parsed["five_hour_remaining_percent"] == 60.0
    assert parsed["five_hour_reset_after_seconds"] == 900


def test_parse_usage_without_rate_limit_returns_none() -> None:
    """A payload without rate_limit parses as None"""
    assert usage.parse_chatgpt_weekly_usage({"plan_type": "plus"}) is None


def test_parse_usage_rejects_non_dict_payload() -> None:
    """Non-dict payloads parse as None"""
    assert usage.parse_chatgpt_weekly_usage([1, 2]) is None
    assert usage.parse_chatgpt_weekly_usage("none") is None


def test_parse_usage_converts_reset_at_iso_to_seconds() -> None:
    """A future reset_at timestamp converts into reset_after_seconds"""
    data = {
        "rate_limit": {
            "primary_window": {
                "limit_window_seconds": 604800,
                "used_percent": 0.0,
                "reset_at": "2100-01-01T00:00:00Z",
            }
        }
    }

    parsed = usage.parse_chatgpt_weekly_usage(data)

    assert parsed is not None
    assert parsed["reset_after_seconds"] > 0
    assert parsed["reset_at"] == "2100-01-01T00:00:00Z"


def test_parse_usage_prefers_reset_after_seconds_over_reset_at() -> None:
    """An explicit reset_after_seconds wins over reset_at"""
    data = {
        "rate_limit": {
            "primary_window": {
                "limit_window_seconds": 604800,
                "used_percent": 0.0,
                "reset_after_seconds": 7,
                "reset_at": "2100-01-01T00:00:00Z",
            }
        }
    }

    parsed = usage.parse_chatgpt_weekly_usage(data)

    assert parsed is not None
    assert parsed["reset_after_seconds"] == 7


def test_refresh_usage_stores_snapshot_in_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """refresh_chatgpt_usage stores the parsed snapshot for get_cached_chatgpt_usage"""
    usage.clear_chatgpt_usage_cache()
    _fake_http_client(
        monkeypatch,
        {
            "rate_limit": {
                "primary_window": {
                    "limit_window_seconds": 604800,
                    "used_percent": 25.0,
                    "reset_after_seconds": 100,
                }
            }
        },
    )
    _fake_access(monkeypatch)

    snapshot = asyncio.run(usage.refresh_chatgpt_usage(force=True))

    assert snapshot is not None
    assert snapshot["used_percent"] == 25.0
    assert usage.get_cached_chatgpt_usage() == snapshot


def test_refresh_within_cache_ttl_skips_http_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A snapshot cached inside the TTL is served without another HTTP call"""
    usage.clear_chatgpt_usage_cache()
    requests = _fake_http_client(
        monkeypatch,
        {
            "rate_limit": {
                "primary_window": {
                    "limit_window_seconds": 604800,
                    "used_percent": 10.0,
                    "reset_after_seconds": 100,
                }
            }
        },
    )
    _fake_access(monkeypatch)
    asyncio.run(usage.refresh_chatgpt_usage(force=True))
    assert len(requests) == 1

    again = asyncio.run(usage.refresh_chatgpt_usage())

    assert again is not None
    assert len(requests) == 1


def test_failed_refresh_keeps_previous_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed refresh keeps serving the previously cached snapshot"""
    usage.clear_chatgpt_usage_cache()
    requests = _fake_http_client(
        monkeypatch,
        {
            "rate_limit": {
                "primary_window": {
                    "limit_window_seconds": 604800,
                    "used_percent": 10.0,
                    "reset_after_seconds": 100,
                }
            }
        },
    )
    _fake_access(monkeypatch)
    asyncio.run(usage.refresh_chatgpt_usage(force=True))
    assert len(requests) == 1

    async def _failing_access(*, provider_id: str, force_refresh: bool = False) -> tuple[str, str]:
        """Simulate a failed OAuth lookup for the selected account"""
        assert provider_id == "chatgpt"
        raise RuntimeError("oauth down")

    monkeypatch.setattr(usage, "get_chatgpt_access", _failing_access)

    snapshot = asyncio.run(usage.refresh_chatgpt_usage(force=True))

    assert snapshot is not None
    assert snapshot["used_percent"] == 10.0


def test_clear_cache_discards_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clearing the cache drops the stored snapshot"""
    usage.clear_chatgpt_usage_cache()
    _fake_http_client(
        monkeypatch,
        {
            "rate_limit": {
                "primary_window": {
                    "limit_window_seconds": 604800,
                    "used_percent": 5.0,
                    "reset_after_seconds": 100,
                }
            }
        },
    )
    _fake_access(monkeypatch)
    asyncio.run(usage.refresh_chatgpt_usage(force=True))
    assert usage.get_cached_chatgpt_usage() is not None

    usage.clear_chatgpt_usage_cache()

    assert usage.get_cached_chatgpt_usage() is None
