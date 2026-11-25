from __future__ import annotations

import asyncio
import base64
import json
import time

import pytest

from necli.infrastructure.providers.chatgpt import auth


def _write_jwt(claims: dict) -> str:
    """Build one unsigned JWT carrying the supplied claims"""
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode("ascii")
    payload = (
        base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    )
    return f"{header}.{payload}.sig"


def _fake_token_request(monkeypatch: pytest.MonkeyPatch, payload: dict) -> dict:
    """Build a fake token issuer returning the configured payloads"""
    calls: list[dict] = []

    async def _request(data: dict) -> dict:
        """Record one token request and return the configured payload"""
        calls.append(dict(data))
        return payload

    monkeypatch.setattr(auth, "_token_request", _request)
    return calls


def test_save_and_load_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts saved credentials read back unchanged"""
    stored = {"access_token": "a", "refresh_token": "r"}
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")

    auth.save_chatgpt_auth(stored)

    loaded = auth.load_chatgpt_auth()

    assert loaded == stored
    assert (tmp_path / "auth.json").exists()


def test_load_missing_file_returns_none(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a missing credentials file loads as None"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    assert auth.load_chatgpt_auth() is None


def test_load_invalid_json_raises(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a malformed credentials file raises ChatGPTAuthError"""
    path = tmp_path / "auth.json"
    path.write_text("{ broken", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    with pytest.raises(auth.ChatGPTAuthError, match="Cannot read"):
        auth.load_chatgpt_auth()


def test_load_non_object_raises(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a non-object credentials file raises ChatGPTAuthError"""
    path = tmp_path / "auth.json"
    path.write_text("[1]", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    with pytest.raises(auth.ChatGPTAuthError, match="invalid"):
        auth.load_chatgpt_auth()


def test_clear_chatgpt_auth(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts clearing removes the file once and reports False after"""
    path = tmp_path / "auth.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    assert auth.clear_chatgpt_auth() is True
    assert auth.clear_chatgpt_auth() is False
    assert not path.exists()


def test_status_not_authenticated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts status reports unauthenticated without stored tokens"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    status = auth.chatgpt_auth_status()

    assert status == {"authenticated": False}


def test_status_authenticated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts status reports account, email, and expiry from stored tokens"""
    stored = {
        "access_token": "a",
        "refresh_token": "r",
        "account_id": "acc-1",
        "email": "user@example.invalid",
        "expires_at": 123.5,
    }
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    auth.save_chatgpt_auth(stored)

    status = auth.chatgpt_auth_status()

    assert status["authenticated"] is True
    assert status["account_id"] == "acc-1"
    assert status["email"] == "user@example.invalid"
    assert status["expires_at"] == 123.5


def test_status_invalid_file(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts status reports an error string for an unreadable file"""
    path = tmp_path / "auth.json"
    path.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    status = auth.chatgpt_auth_status()

    assert status["authenticated"] is False
    assert "error" in status


def test_stored_tokens_uses_jwt_expiry() -> None:
    """Asserts expiry comes from the access token exp claim"""
    access = _write_jwt({"exp": int(time.time()) + 7200, "email": "u@example.invalid"})
    payload = {"access_token": access, "refresh_token": "r", "expires_in": 60}

    tokens = auth._stored_tokens(payload)

    assert tokens["expires_at"] > time.time() + 3600
    assert tokens["refresh_token"] == "r"


def test_stored_tokens_falls_back_to_previous() -> None:
    """Asserts missing payload fields fall back to previous values"""
    access = _write_jwt({"exp": int(time.time()) + 60})
    previous = {
        "access_token": "old",
        "refresh_token": "keep",
        "id_token": "id-1",
        "account_id": "acc-9",
        "email": "old@example.invalid",
    }

    tokens = auth._stored_tokens({"access_token": access}, previous)

    assert tokens["refresh_token"] == "keep"
    assert tokens["id_token"] == "id-1"
    assert tokens["account_id"] == "acc-9"
    assert tokens["email"] == "old@example.invalid"


def test_get_chatgpt_access_requires_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts access without stored tokens raises ChatGPTAuthError"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    with pytest.raises(auth.ChatGPTAuthError, match="not connected"):
        asyncio.run(auth.get_chatgpt_access())


def test_get_chatgpt_access_fresh_token(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts an unexpired token is returned without any token request"""
    access = _write_jwt({"exp": int(time.time()) + 3600})
    stored = {
        "access_token": access,
        "refresh_token": "r",
        "expires_at": time.time() + 3600,
        "account_id": "acc-1",
    }
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    auth.save_chatgpt_auth(stored)
    calls = _fake_token_request(monkeypatch, {"access_token": "new"})

    token, account_id = asyncio.run(auth.get_chatgpt_access())

    assert token == access
    assert account_id == "acc-1"
    assert calls == []


def test_get_chatgpt_access_refresh(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts an expired token triggers exactly one fake token request"""
    access = _write_jwt({"exp": int(time.time()) + 3600})
    refreshed = _write_jwt({"exp": int(time.time()) + 7200})
    stored = {
        "access_token": access,
        "refresh_token": "stale-r",
        "expires_at": time.time() - 10,
    }
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    auth.save_chatgpt_auth(stored)
    calls = _fake_token_request(
        monkeypatch,
        {"access_token": refreshed, "refresh_token": "new-r", "expires_in": 3600},
    )

    token, _account_id = asyncio.run(auth.get_chatgpt_access())

    assert token == refreshed
    assert len(calls) == 1
    assert calls[0]["grant_type"] == "refresh_token"
    assert calls[0]["refresh_token"] == "stale-r"

    loaded = auth.load_chatgpt_auth()

    assert loaded["refresh_token"] == "new-r"


def test_get_chatgpt_access_force_refresh(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts forced refresh reuses the previous refresh token"""
    access = _write_jwt({"exp": int(time.time()) + 3600})
    refreshed = _write_jwt({"exp": int(time.time()) + 7200})
    stored = {
        "access_token": access,
        "refresh_token": "current-r",
        "expires_at": time.time() + 3600,
    }
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")
    auth.save_chatgpt_auth(stored)
    calls = _fake_token_request(
        monkeypatch,
        {"access_token": refreshed, "refresh_token": "next-r", "expires_in": 3600},
    )

    token, _account_id = asyncio.run(auth.get_chatgpt_access(force_refresh=True))

    assert token == refreshed
    assert calls[0]["refresh_token"] == "current-r"
