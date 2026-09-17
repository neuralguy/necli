"""Persist Model Context Protocol server configuration

Constants:
    MCP_FILE: Locates the server configuration file

Objects:
    _load_failed: Prevents writes after unreadable configuration was replaced in memory
    _LOCK: Serializes configuration operations

Functions:
    _load: Loads and validates server configuration
    _save: Persists server configuration unless loading failed
    list_servers: Returns isolated server configurations
    get_server: Returns one server configuration by identifier
    add_server: Adds or replaces one supported server configuration
    remove_server: Removes one server configuration
    set_enabled: Changes whether one server may connect
"""

from __future__ import annotations

import copy
import json
import threading

from config._sync import set_enabled as _set_enabled
from config._sync import synchronized
from config.atomic import atomic_write_json
from config.logger import logger
from config.paths import BASE_DIR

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
    return copy.deepcopy(_load().get("servers", []))


@synchronized(_LOCK)
def get_server(server_id: str) -> dict | None:
    """Return one server configuration by identifier"""

    for s in list_servers():
        if s.get("id") == server_id:
            return s
    return None


@synchronized(_LOCK)
def add_server(cfg: dict) -> None:
    """Add or replace one supported server configuration"""
    data = _load()
    servers = data.setdefault("servers", [])
    sid = cfg.get("id")
    if not sid:
        raise ValueError("server config must have 'id'")
    transport = cfg.get("transport", "stdio")
    if transport != "stdio":
        raise ValueError(f"transport '{transport}' not supported yet (only 'stdio')")
    servers[:] = [s for s in servers if s.get("id") != sid]
    servers.append(copy.deepcopy(cfg))
    _save(data=data)


@synchronized(_LOCK)
def remove_server(server_id: str) -> bool:
    """Remove one server configuration"""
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
    data = _load()
    if not _set_enabled(
        items=data.get("servers", []), item_id=server_id, enabled=enabled
    ):
        return False
    _save(data=data)
    return True
