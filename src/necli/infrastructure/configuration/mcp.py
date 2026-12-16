from __future__ import annotations

import copy
import json
import threading
from urllib.parse import urlsplit

from necli.infrastructure.configuration._sync import set_enabled as _set_enabled
from necli.infrastructure.configuration._sync import synchronized
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import BASE_DIR
from necli.infrastructure.persistence.atomic import atomic_write_json, lock_file
from necli.infrastructure.plugins import FilesystemPluginManager

MCP_FILE = BASE_DIR / "mcp_servers.json"
_load_failed = False
_LOCK = threading.RLock()


@synchronized(_LOCK)
def _load() -> dict:
    """Load and validate server configuration"""
    global _load_failed
    if not MCP_FILE.exists():
        _load_failed = False
        return {"servers": []}
    try:
        data = json.loads(MCP_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            _load_failed = True
            raise ValueError("root must be a JSON object")

        servers = data.get("servers", [])

        if not isinstance(servers, list):
            _load_failed = True
            raise ValueError("servers must be a JSON array")

        if not all(isinstance(server, dict) for server in servers):
            _load_failed = True
            raise ValueError("each server must be a JSON object")

        _load_failed = False
        return data
    except (json.JSONDecodeError, OSError, ValueError) as error:
        _load_failed = True
        logger.warning(
            f"MCP config load failed for {MCP_FILE}: {error}. Saving is disabled until the file is fixed"
        )
        return {"servers": []}


@synchronized(_LOCK)
def _save(data: dict) -> None:
    """Persist server configuration unless loading failed"""

    if _load_failed:
        logger.warning(f"Refusing to save MCP config after failed load: {MCP_FILE}")
        return
    atomic_write_json(path=MCP_FILE, data=data)


@synchronized(_LOCK)
def list_servers() -> list[dict]:
    """Return isolated server configurations"""
    return copy.deepcopy(_load().get("servers", [])) + FilesystemPluginManager().mcp_servers()


@synchronized(_LOCK)
def get_server(server_id: str) -> dict | None:
    """Return one server configuration by identifier"""

    for s in list_servers():
        if s.get("id") == server_id:
            return s
    return None


def validate_server(*, cfg: dict) -> None:
    """Check the connection fields required by the selected transport"""
    transport = cfg.get("transport", "stdio")

    if transport == "stdio":
        if not cfg.get("command"):
            raise ValueError("MCP server config missing 'command'")
    elif transport == "http":
        url = cfg.get("url")

        if not isinstance(url, str):
            raise ValueError("MCP server needs an HTTP(S) URL")

        endpoint = urlsplit(url=url)
        _ = endpoint.port

        if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username is not None or endpoint.fragment:
            raise ValueError("MCP server needs an HTTP(S) URL without credentials or a fragment")

        headers = cfg.get("headers", {})

        if not isinstance(headers, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in headers.items()):
            raise ValueError("MCP HTTP headers must be an object with string values")
    else:
        raise ValueError(f"Unsupported MCP transport: {transport}")


@synchronized(_LOCK)
def add_server(cfg: dict) -> None:
    """Add or replace one supported server configuration"""
    sid = cfg.get("id")

    if not sid:
        raise ValueError("server config must have 'id'")

    validate_server(cfg=cfg)

    with lock_file(path=MCP_FILE.with_suffix(suffix=".lock")):
        data = _load()
        servers = data.setdefault("servers", [])
        servers[:] = [s for s in servers if s.get("id") != sid]
        servers.append(copy.deepcopy(cfg))
        _save(data=data)


@synchronized(_LOCK)
def remove_server(server_id: str) -> bool:
    """Remove one server configuration"""
    with lock_file(path=MCP_FILE.with_suffix(suffix=".lock")):
        data = _load()
        servers = data.get("servers", [])
        new = [s for s in servers if s.get("id") != server_id]

        if len(new) == len(servers):
            return False

        data["servers"] = new
        _save(data=data)
        return True


@synchronized(_LOCK)
def set_enabled(server_id: str, enabled: bool) -> bool:
    """Change whether one server may connect"""
    with lock_file(path=MCP_FILE.with_suffix(suffix=".lock")):
        data = _load()

        if not _set_enabled(items=data.get("servers", []), item_id=server_id, enabled=enabled):
            return False

        _save(data=data)
        return True
