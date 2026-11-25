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


def _fake_token_request(monkeypatch: pytest.MonkeyPatch, payload: dict) -> list[dict]:
    """Build a fake token issuer returning the configured payload while recording calls"""
    calls: list[dict] = []

    async def _request(data: dict) -> dict:
        """Record one token request and return the configured payload"""
        calls.append(dict(data))
        return payload

    monkeypatch.setattr(auth, "_token_request", _request)
    return calls


def test_saved_credentials_reload_identically(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts saved credentials read back unchanged through the accounts file"""
    stored = {"access_token": "a", "refresh_token": "r"}
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "auth.json")

    auth.save_chatgpt_auth(stored)

    assert auth.load_chatgpt_auth() == stored
    assert (tmp_path / "auth.json").exists()


def test_missing_credentials_file_loads_none(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a missing credentials file loads as None"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    assert auth.load_chatgpt_auth() is None


def test_malformed_credentials_file_raises_on_load(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a malformed credentials file raises ChatGPTAuthError"""
    path = tmp_path / "auth.json"
    path.write_text("{ broken", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    with pytest.raises(auth.ChatGPTAuthError, match="Cannot read"):
        auth.load_chatgpt_auth()


def test_non_object_credentials_file_raises_on_load(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Asserts a non-object credentials file raises ChatGPTAuthError"""
    path = tmp_path / "auth.json"
    path.write_text("[1]", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    with pytest.raises(auth.ChatGPTAuthError, match="invalid"):
        auth.load_chatgpt_auth()


def test_clearing_credentials_removes_file_then_reports_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts clearing removes the file once and reports False afterwards"""
    path = tmp_path / "auth.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    assert auth.clear_chatgpt_auth() is True
    assert auth.clear_chatgpt_auth() is False
    assert not path.exists()


def test_status_reports_unauthenticated_without_stored_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts status reports unauthenticated without stored tokens"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    assert auth.chatgpt_auth_status() == {"authenticated": False}


def test_status_reports_account_details_from_stored_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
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


def test_status_reports_error_for_unreadable_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts status reports an error string for an unreadable file"""
    path = tmp_path / "auth.json"
    path.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", path)

    status = auth.chatgpt_auth_status()

    assert status["authenticated"] is False
    assert "error" in status


def test_stored_token_expiry_comes_from_access_token_jwt() -> None:
    """Asserts expiry comes from the access token exp claim, not expires_in"""
    access = _write_jwt({"exp": int(time.time()) + 7200, "email": "u@example.invalid"})
    payload = {"access_token": access, "refresh_token": "r", "expires_in": 60}

    tokens = auth._stored_tokens(payload)

    assert tokens["expires_at"] > time.time() + 3600
    assert tokens["refresh_token"] == "r"


def test_stored_tokens_inherit_missing_fields_from_previous() -> None:
    """Asserts missing payload fields fall back to previous stored values"""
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


def test_access_without_stored_credentials_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts access without stored tokens raises ChatGPTAuthError"""
    monkeypatch.setattr(auth.paths, "CHATGPT_AUTH_FILE", tmp_path / "absent.json")

    with pytest.raises(auth.ChatGPTAuthError, match="not connected"):
        asyncio.run(auth.get_chatgpt_access())


def test_fresh_access_token_is_returned_without_refresh_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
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


def test_expired_access_token_refreshes_and_persists_new_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts an expired token triggers exactly one refresh_token grant and persists rotation"""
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


def test_forced_refresh_replaces_even_a_valid_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Asserts force_refresh reuses the current refresh token on a still-valid session"""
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
