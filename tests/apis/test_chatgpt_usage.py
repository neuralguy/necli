from __future__ import annotations

import asyncio

import pytest

from necli.infrastructure.providers.chatgpt import usage


class FakeResponse:
    """Minimal response standing in for one usage HTTP reply"""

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


def test_parse_weekly_primary() -> None:
    """Asserts a primary weekly window parses with remaining percent"""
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


def test_parse_weekly_secondary_only() -> None:
    """Asserts a secondary weekly window parses alone"""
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


def test_parse_five_hour_only() -> None:
    """Asserts a five-hour window parses without a weekly window"""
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


def test_parse_no_rate_limit() -> None:
    """Asserts a payload without rate_limit parses as None"""
    assert usage.parse_chatgpt_weekly_usage({"plan_type": "plus"}) is None


def test_parse_non_dict() -> None:
    """Asserts a non-dict payload parses as None"""
    assert usage.parse_chatgpt_weekly_usage([1, 2]) is None
    assert usage.parse_chatgpt_weekly_usage("none") is None


def test_parse_reset_at_iso() -> None:
    """Asserts an ISO reset_at converts to reset_after_seconds"""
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


def test_parse_reset_after_precedence() -> None:
    """Asserts an explicit reset_after_seconds wins over reset_at"""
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


def test_format_usage() -> None:
    """Asserts percentages and countdowns format into compact labels"""
    formatted = usage.format_chatgpt_usage(
        usage={
            "five_hour_remaining_percent": 90.0,
            "five_hour_reset_after_seconds": 5400,
            "remaining_percent": 75.0,
            "reset_after_seconds": 24 * 60 * 60 + 7200,
        }
    )

    assert formatted == "90%-1:30h|75%-1:02:00d"


def test_format_usage_empty() -> None:
    """Asserts missing usage formats placeholder labels"""
    assert usage.format_chatgpt_usage(usage=None) == "—%-5h|—%-1w"


def test_cache_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asserts refresh stores and get_cached returns the parsed snapshot"""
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


def test_cache_ttl_skips_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asserts a fresh cached snapshot is served without an HTTP call"""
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


def test_refresh_failure_keeps_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asserts a failed refresh keeps serving the previous snapshot"""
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


def test_clear_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asserts clearing drops the cached snapshot"""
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
