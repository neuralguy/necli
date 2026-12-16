from __future__ import annotations

import copy
import json
import math
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sys import float_info
from typing import Any

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.persistence.atomic import atomic_write_json, lock_file
from necli.infrastructure.providers.model_catalog import normalize_model_name

DEFAULT_ROUND_DELAY_SECONDS = 2.0


def _valid_round_delay(value: Any) -> bool:
    """Check that the pause is a finite non-negative number of seconds"""
    return type(value) in (int, float) and 0 <= value <= float_info.max


def normalize_base_url(base_url: str) -> str:
    """Normalize a pasted API base or chat-completions endpoint"""
    value = base_url.strip().rstrip("/")

    if value.lower().endswith("/chat/completions"):
        value = value[:-len("/chat/completions")].rstrip("/")

    return value


def _parse_balance(value: Any) -> float:
    """Convert a credential numeric value"""
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _parse_rpm(value: Any) -> float:
    """Normalize a positive credential rate limit"""
    return max(0.0, _parse_balance(value=value))


def _parse_api_key_entry(entry: Any) -> dict[str, Any] | None:
    """Normalize a pasted or structured credential"""
    if isinstance(entry, str):
        key, _, proxy = entry.strip().partition("|")
        entry = {"key": key.strip(), "proxy": proxy.strip()}

    if not isinstance(entry, dict):
        return None

    key = str(entry.get("key") or entry.get("api_key") or "").strip()

    if not key:
        return None

    return {"key": key, "proxy": str(entry.get("proxy") or "").strip(), "main": bool(entry.get("main")), "name": str(entry.get("name") or "").strip(), "balance": _parse_balance(value=entry.get("balance")), "rpm": _parse_rpm(value=entry.get("rpm"))}


def _parse_api_key_entries(value: str) -> list[dict[str, Any]]:
    """Parse comma-separated or newline-separated credentials"""
    entries = []

    for part in value.replace("\n", ",").split(","):
        entry = _parse_api_key_entry(entry=part)

        if entry is not None:
            entries.append(entry)

    return entries


def _normalize_api_credentials(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize credentials and select one primary key"""
    normalized = []
    main_seen = False

    for item in entries:
        entry = _parse_api_key_entry(entry=item)

        if entry is None:
            continue

        entry["main"] = entry["main"] and not main_seen
        main_seen = main_seen or entry["main"]
        normalized.append(entry)

    if normalized and not main_seen:
        normalized[0]["main"] = True

    return normalized


def _compact_credential(entry: dict[str, Any]) -> dict[str, Any]:
    """Remove empty persisted credential fields"""
    compact = {"key": entry["key"]}

    for name in ("proxy", "main", "name"):
        if entry.get(name):
            compact[name] = entry[name]

    for name, precision in (("balance", 6), ("rpm", 3)):
        value = _parse_balance(value=entry.get(name))

        if value:
            compact[name] = round(value, precision)

    return compact


def _normalize_router_route(route: Any) -> dict[str, str] | None:
    """Normalize a route pointing to a non-composite provider"""
    if not isinstance(route, dict):
        return None

    provider_id = str(route.get("provider_id") or "").strip()
    model_id = str(route.get("model_id") or "").strip()

    if not provider_id or not model_id or provider_id == "routers":
        return None

    return {"provider_id": provider_id, "model_id": model_id}


class ApiConfiguration:
    """Own synchronized persistence and cache state for one API file"""

    def __init__(self, *, file: Path) -> None:
        """Store the file without reading or creating resources"""
        self.file = file
        self._cache: dict | None = None
        self._load_failed = False
        self._file_state: tuple[int, int, int] | None = None
        self._lock = threading.RLock()
        self._writing = False

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        """Keep nested provider edits in the same cross-process transaction"""
        with self._lock:
            if self._writing:
                yield
                return

            with lock_file(path=self.file.with_suffix(suffix=".lock")):
                self._writing = True

                try:
                    yield
                finally:
                    self._writing = False

    def reset_apis_cache(self) -> None:
        """Invalidate the cached file snapshot"""
        with self._lock:
            self._cache = None
            self._file_state = None

    def _load_apis(self) -> dict:
        """Load the file and return an independent configuration snapshot"""
        with self._lock:
            try:
                stat = self.file.stat()
                state = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except FileNotFoundError:
                state = None

            if self._cache is not None and state == self._file_state:
                return copy.deepcopy(self._cache)

            data = {"providers": [], "keys": {}}
            self._load_failed = False

            if state is not None:
                try:
                    data = json.loads(self.file.read_text(encoding="utf-8"))

                    if not isinstance(data, dict):
                        raise ValueError("root must be a JSON object")
                except (json.JSONDecodeError, OSError, ValueError) as error:
                    self._load_failed = True
                    data = {"providers": [], "keys": {}}
                    logger.warning(f"Failed to load APIs config {self.file}: {error}. Saving is disabled until the file is fixed")

            for provider in data.get("providers", []):
                if not isinstance(provider, dict):
                    continue

                for model in provider.get("models", []):
                    if not isinstance(model, dict):
                        continue

                    model_id = str(model.get("id") or "").strip()
                    display_name = str(model.get("display_name") or "").strip()

                    if model_id and (not display_name or display_name == model_id) and model.get("context_window") in (128_000, "128000"):
                        model["context_window"] = DEFAULT_CONTEXT_LIMIT

            self._cache = copy.deepcopy(data)
            self._file_state = state
            return copy.deepcopy(data)

    def _save_apis(self, *, data: dict) -> None:
        """Persist before publishing the updated cache snapshot"""
        with self._lock:
            if self._load_failed:
                logger.warning(f"Refusing to save APIs config after a failed load of {self.file}")
                return

            atomic_write_json(path=self.file, data=data)
            stat = self.file.stat()
            self._cache = copy.deepcopy(data)
            self._file_state = (stat.st_ino, stat.st_mtime_ns, stat.st_size)

    def list_api_configs(self) -> list[dict]:
        """Return configured provider records"""
        store = self._load_apis().get("providers", [])

        if isinstance(store, list):
            return store

        return []

    def list_routers(self) -> list[dict]:
        """Return normalized configured router records"""
        raw = self._load_apis().get("routers", [])

        if not isinstance(raw, list):
            return []

        routers = []

        for item in raw:
            if not isinstance(item, dict):
                continue

            router_id = str(item.get("id") or "").strip()

            if not router_id:
                continue

            routes = []
            raw_routes = item.get("routes", [])

            if isinstance(raw_routes, list):
                for route in raw_routes:
                    normalized = _normalize_router_route(route=route)

                    if normalized is not None:
                        routes.append(normalized)

            mode = item.get("mode")

            if mode is None:
                mode = "sequential"

                if item.get("parallel", False):
                    mode = "parallel"

            rounds = item.get("rounds", 1)

            if type(rounds) is not int or rounds < 1:
                rounds = 1

            round_delay_seconds = item.get("round_delay_seconds", DEFAULT_ROUND_DELAY_SECONDS)

            if not _valid_round_delay(value=round_delay_seconds):
                round_delay_seconds = DEFAULT_ROUND_DELAY_SECONDS

            routers.append({"id": router_id, "name": str(item.get("name") or router_id).strip() or router_id, "routes": routes, "enabled": bool(item.get("enabled", True)), "timeout_seconds": item.get("timeout_seconds"), "rounds": rounds, "round_delay_seconds": round_delay_seconds, "mode": mode, "decision_route": _normalize_router_route(route=item.get("decision_route")), "routing_hint": str(item.get("routing_hint", ""))})

        return routers

    def get_router(self, *, router_id: str) -> dict | None:
        """Find a configured router"""
        return next((router for router in self.list_routers() if router["id"] == router_id), None)

    def save_router(self, *, router_id: str, name: str, routes: list[dict]) -> dict:
        """Persist normalized routes while preserving execution settings"""
        router_id = router_id.strip()
        normalized = []

        for route in routes:
            value = _normalize_router_route(route=route)

            if value is not None:
                normalized.append(value)

        if not router_id:
            raise ValueError("Router ID is required")

        if not normalized:
            raise ValueError("Router must contain at least one model")

        with self._write_transaction():
            data = self._load_apis()
            routers = data.get("routers")

            if not isinstance(routers, list):
                routers = []
                data["routers"] = routers

            entry = {"id": router_id, "name": name.strip() or router_id, "routes": normalized, "enabled": True, "timeout_seconds": None, "rounds": 1, "round_delay_seconds": DEFAULT_ROUND_DELAY_SECONDS, "mode": "sequential", "decision_route": None, "routing_hint": ""}
            existing = self.get_router(router_id=router_id)

            if existing is not None:
                entry.update({key: existing[key] for key in ("enabled", "timeout_seconds", "rounds", "round_delay_seconds", "mode", "decision_route", "routing_hint")})

            for index, router in enumerate(routers):
                if isinstance(router, dict) and router.get("id") == router_id:
                    routers[index] = entry
                    break
            else:
                routers.append(entry)

            self._save_apis(data=data)
            return copy.deepcopy(entry)

    def set_router_settings(self, *, router_id: str, **values: Any) -> bool:
        """Update supplied router execution settings without resetting other fields"""
        if values.keys() - {"timeout_seconds", "rounds", "round_delay_seconds", "mode", "decision_route", "routing_hint"}:
            raise ValueError("Unknown router setting")

        timeout_seconds = values.get("timeout_seconds")

        if timeout_seconds is not None and (not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
            raise ValueError("Timeout must be a positive finite number of seconds")

        rounds = values.get("rounds", 1)

        if type(rounds) is not int or rounds < 1:
            raise ValueError("Round count must be a positive integer")

        if "round_delay_seconds" in values and not _valid_round_delay(value=values["round_delay_seconds"]):
            raise ValueError("Round delay must be a finite non-negative number of seconds")

        if "mode" in values and values["mode"] not in {"sequential", "parallel", "automatic"}:
            raise ValueError("Unknown router mode")

        if values.get("decision_route") is not None:
            route = _normalize_router_route(route=values["decision_route"])

            if route is None:
                raise ValueError("Decision model must be a non-composite provider/model pair")

            values["decision_route"] = route

        if "routing_hint" in values:
            values["routing_hint"] = values["routing_hint"].strip()

        with self._write_transaction():
            data = self._load_apis()

            for router in data.get("routers", []):
                if isinstance(router, dict) and router.get("id") == router_id:
                    normalized = self.get_router(router_id=router_id)
                    router.pop("parallel", None)
                    router.update({key: normalized[key] for key in ("mode", "decision_route", "routing_hint")})
                    router.update(values)
                    self._save_apis(data=data)
                    return True

            return False

    def set_router_enabled(self, *, router_id: str, enabled: bool) -> bool:
        """Update router availability"""
        with self._write_transaction():
            data = self._load_apis()

            for router in data.get("routers", []):
                if isinstance(router, dict) and router.get("id") == router_id:
                    router["enabled"] = enabled
                    self._save_apis(data=data)
                    return True

            return False

    def remove_router(self, *, router_id: str) -> bool:
        """Remove a router record"""
        with self._write_transaction():
            data = self._load_apis()
            routers = data.get("routers", [])
            filtered = [item for item in routers if not isinstance(item, dict) or item.get("id") != router_id]

            if len(filtered) == len(routers):
                return False

            data["routers"] = filtered
            self._save_apis(data=data)
            return True

    def move_router_route(self, *, router_id: str, index: int, offset: int) -> bool:
        """Change route order without changing router execution settings"""
        with self._write_transaction():
            router = self.get_router(router_id=router_id)

            if router is None:
                return False

            target = index + offset

            if index < 0 or index >= len(router["routes"]) or target < 0 or target >= len(router["routes"]):
                return False

            router["routes"][index], router["routes"][target] = router["routes"][target], router["routes"][index]
            self.save_router(router_id=router_id, name=router["name"], routes=router["routes"])
            return True

    def get_router_balance(self, *, router_id: str) -> float:
        """Total distinct child provider balances"""
        router = self.get_router(router_id=router_id)

        if router is None:
            return 0.0

        return sum(self.get_provider_balance(provider_id=provider_id) for provider_id in {route["provider_id"] for route in router["routes"]})

    def add_api_config(self, *, provider_id: str, name: str, base_url: str, api_key: str = "", provider_type: str = "openai_compatible", api_format: str = "openai", models: list[dict] | None = None, default_model: str = "", streaming: bool | None = None, **extra: Any) -> dict:
        """Persist a provider and optional credentials atomically"""
        with self._write_transaction():
            data = self._load_apis()
            store = data.get("providers")

            if not isinstance(store, list):
                store = []
                data["providers"] = store

            existing = next((item for item in store if isinstance(item, dict) and item.get("id") == provider_id), {})

            if streaming is None:
                streaming = existing.get("streaming", True)

            if not isinstance(streaming, bool):
                streaming = True

            model_records = []

            if isinstance(models, list):
                model_records = copy.deepcopy(models)

            entry = {"id": provider_id, "name": name, "type": provider_type, "base_url": normalize_base_url(base_url=base_url), "api_format": api_format, "models": model_records, "default_model": default_model, "enabled": True, "streaming": streaming, **copy.deepcopy(extra)}

            for index, item in enumerate(store):
                if isinstance(item, dict) and item.get("id") == provider_id:
                    store[index] = entry
                    break
            else:
                store.append(entry)

            if api_key:
                keys = data.setdefault("keys", {})
                entries = _parse_api_key_entries(value=api_key)

                if any(item["proxy"] for item in entries):
                    keys[provider_id] = entries
                else:
                    keys[provider_id] = [item["key"] for item in entries]

            self._save_apis(data=data)
            return copy.deepcopy(entry)

    def remove_api_config(self, *, provider_id: str) -> bool:
        """Remove a provider and its credential records"""
        with self._write_transaction():
            data = self._load_apis()
            store = data.get("providers", [])
            filtered = [item for item in store if not isinstance(item, dict) or item.get("id") != provider_id]

            if len(filtered) == len(store):
                return False

            data["providers"] = filtered
            data.get("keys", {}).pop(provider_id, None)
            self._save_apis(data=data)
            return True

    def get_api_credentials(self, *, provider_id: str) -> list[dict[str, Any]]:
        """Return normalized credential records including the Anthropic environment override"""
        raw = self._load_apis().get("keys", {}).get(provider_id, [])

        if isinstance(raw, str):
            raw = [raw]

        if not isinstance(raw, list):
            raw = []

        entries = []

        for item in raw:
            entry = _parse_api_key_entry(entry=item)

            if entry is not None:
                entries.append(entry)

        if provider_id == "anthropic":
            token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()

            if token:
                return [{"key": token, "proxy": "", "main": True, "name": "ANTHROPIC_AUTH_TOKEN"}]

        return _normalize_api_credentials(entries=entries)

    def set_api_credentials(self, *, provider_id: str, credentials: list[dict[str, Any]]) -> None:
        """Replace credential records"""
        with self._write_transaction():
            data = self._load_apis()
            keys = data.setdefault("keys", {})
            entries = _normalize_api_credentials(entries=credentials)

            if entries:
                keys[provider_id] = [_compact_credential(entry=item) for item in entries]
            else:
                keys.pop(provider_id, None)

            self._save_apis(data=data)

    def add_api_credential(self, *, provider_id: str, api_key: str, proxy: str = "", name: str = "") -> None:
        """Append one credential record"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)
            entries.append({"key": api_key, "proxy": proxy, "name": name})
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def update_api_credential_proxy(self, *, provider_id: str, index: int, proxy: str) -> None:
        """Change a credential proxy"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            entries[index]["proxy"] = proxy.strip()
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def set_main_api_credential(self, *, provider_id: str, index: int) -> None:
        """Select the primary credential"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            for position, entry in enumerate(entries):
                entry["main"] = position == index

            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def set_api_credential_name(self, *, provider_id: str, index: int, name: str) -> None:
        """Change a credential label"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            entries[index]["name"] = name.strip()
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def set_api_credential_balance(self, *, provider_id: str, index: int, balance: float) -> None:
        """Change a credential balance"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            entries[index]["balance"] = balance
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def set_api_credential_rpm(self, *, provider_id: str, index: int, rpm: float) -> None:
        """Change a credential rate limit"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            entries[index]["rpm"] = rpm
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def spend_api_credential(self, *, provider_id: str, key: str, amount: float) -> float | None:
        """Debit a persisted credential balance"""
        if amount <= 0:
            return None

        with self._write_transaction():
            data = self._load_apis()
            raw = data.get("keys", {}).get(provider_id, [])

            if isinstance(raw, str):
                raw = [raw]
                data["keys"][provider_id] = raw

            if not isinstance(raw, list):
                return None

            for index, item in enumerate(raw):
                entry = _parse_api_key_entry(entry=item)

                if entry is None or entry["key"] != key:
                    continue

                balance = max(0.0, round(entry["balance"] - amount, 6))

                if not isinstance(item, dict):
                    item = {"key": entry["key"]}
                    raw[index] = item

                if balance:
                    item["balance"] = balance
                else:
                    item.pop("balance", None)

                self._save_apis(data=data)
                return balance

            return None

    def get_provider_balance(self, *, provider_id: str) -> float:
        """Total all credential balances or all distinct router children"""
        if provider_id == "routers":
            providers = {route["provider_id"] for router in self.list_routers() for route in router["routes"]}
            return sum(self.get_provider_balance(provider_id=item) for item in providers)

        return sum(_parse_balance(value=entry.get("balance")) for entry in self.get_api_credentials(provider_id=provider_id))

    def remove_api_credential(self, *, provider_id: str, index: int) -> None:
        """Remove one credential by index"""
        with self._write_transaction():
            entries = self.get_api_credentials(provider_id=provider_id)

            if index < 0 or index >= len(entries):
                raise IndexError("API key index out of range")

            del entries[index]
            self.set_api_credentials(provider_id=provider_id, credentials=entries)

    def set_api_key(self, *, provider_id: str, key: str) -> None:
        """Persist pasted credential records"""
        with self._write_transaction():
            data = self._load_apis()
            keys = data.setdefault("keys", {})
            entries = _parse_api_key_entries(value=key)

            if any(entry["proxy"] for entry in entries):
                keys[provider_id] = entries
            else:
                keys[provider_id] = [entry["key"] for entry in entries]

            self._save_apis(data=data)

    def set_provider_prompt_cache(self, *, provider_id: str, enabled: bool) -> bool:
        """Update provider prompt caching"""
        with self._write_transaction():
            data = self._load_apis()

            for provider in data.get("providers", []):
                if provider.get("id") == provider_id:
                    extra = provider.get("extra")

                    if not isinstance(extra, dict):
                        extra = {}

                    extra["prompt_cache"] = enabled
                    provider["extra"] = extra
                    self._save_apis(data=data)
                    return True

            return False

    def set_provider_streaming(self, *, provider_id: str, enabled: bool) -> bool:
        """Update provider streaming"""
        with self._write_transaction():
            data = self._load_apis()

            for provider in data.get("providers", []):
                if provider.get("id") == provider_id:
                    provider["streaming"] = enabled
                    self._save_apis(data=data)
                    return True

            return False

    def get_api_key(self, *, provider_id: str) -> str:
        """Return the first configured credential key"""
        entries = self.get_api_credentials(provider_id=provider_id)

        if entries:
            return entries[0]["key"]

        return ""

    def add_model_to_provider(self, *, provider_id: str, model_id: str, display_name: str = "", context_window: int = DEFAULT_CONTEXT_LIMIT, input_price: float = 0.0, output_price: float = 0.0) -> bool:
        """Add or replace a configured model"""
        with self._write_transaction():
            data = self._load_apis()
            entry = {"id": model_id, "display_name": display_name or normalize_model_name(model_id=model_id), "context_window": context_window, "input_price": input_price, "output_price": output_price}

            for provider in data.get("providers", []):
                if provider.get("id") != provider_id:
                    continue

                models = provider.setdefault("models", [])

                for index, model in enumerate(models):
                    if model.get("id") == model_id:
                        models[index] = entry
                        break
                else:
                    models.append(entry)

                self._save_apis(data=data)
                return True

            return False

    def remove_model_from_provider(self, *, provider_id: str, model_id: str) -> bool:
        """Remove a configured model"""
        with self._write_transaction():
            data = self._load_apis()

            for provider in data.get("providers", []):
                if provider.get("id") != provider_id:
                    continue

                models = provider.get("models", [])
                filtered = [model for model in models if model.get("id") != model_id]

                if len(filtered) == len(models):
                    return False

                provider["models"] = filtered
                self._save_apis(data=data)
                return True

            return False



