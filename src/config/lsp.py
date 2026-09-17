"""Persist language-server configuration and built-in defaults

Constants:
    LSP_FILE: Locates the language-server configuration file

Objects:
    _load_failed: Prevents writes after unreadable configuration was replaced in memory
    _LOCK: Serializes configuration operations
    DEFAULT_SERVERS: Defines built-in language-server configurations

Functions:
    _load: Loads and validates language-server configuration
    _save: Persists language-server configuration unless loading failed
    list_servers: Returns isolated language-server configurations
    remove_server: Removes one language-server configuration
    set_enabled: Changes whether one language server may start
    get_auto_diagnostics: Reports whether file changes trigger diagnostics
    set_auto_diagnostics: Persists whether file changes trigger diagnostics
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

LSP_FILE = BASE_DIR / "lsp_servers.json"
_load_failed = False
_LOCK = threading.RLock()


# Built-in servers start lazily only when their executable is available
DEFAULT_SERVERS: list[dict] = [
    {
        "id": "pyright",
        "command": "pyright-langserver",
        "args": ["--stdio"],
        "languages": ["python"],
        "extensions": [".py", ".pyi"],
        "root_markers": ["pyproject.toml", "setup.py", "setup.cfg", ".git"],
        "enabled": True,
        "settings": {
            "python": {
                "analysis": {
                    "diagnosticMode": "openFilesOnly",
                    "useLibraryCodeForTypes": True,
                    "typeCheckingMode": "basic",
                    "autoSearchPaths": True,
                },
            },
        },
    },
    {
        "id": "ts",
        "command": "typescript-language-server",
        "args": ["--stdio"],
        "languages": ["typescript", "javascript", "typescriptreact", "javascriptreact"],
        "extensions": [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"],
        "root_markers": ["package.json", "tsconfig.json", ".git"],
        "enabled": True,
    },
    {
        "id": "gopls",
        "command": "gopls",
        "args": [],
        "languages": ["go"],
        "extensions": [".go"],
        "root_markers": ["go.mod", ".git"],
        "enabled": True,
    },
    {
        "id": "rust-analyzer",
        "command": "rust-analyzer",
        "args": [],
        "languages": ["rust"],
        "extensions": [".rs"],
        "root_markers": ["Cargo.toml", ".git"],
        "enabled": True,
    },
]


@synchronized(_LOCK)
def _load() -> dict:
    """Load and validate language-server configuration"""
    global _load_failed
    if not LSP_FILE.exists():
        _load_failed = False
        return {"servers": copy.deepcopy(DEFAULT_SERVERS)}
    try:
        data = json.loads(LSP_FILE.read_text(encoding="utf-8"))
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
            f"LSP config load failed for {LSP_FILE}: {error}. Saving is disabled until the file is fixed"
        )
        return {"servers": copy.deepcopy(DEFAULT_SERVERS)}


@synchronized(_LOCK)
def _save(data: dict) -> None:
    """Persist language-server configuration unless loading failed"""

    if _load_failed:
        logger.warning(f"Refusing to save LSP config after failed load: {LSP_FILE}")
        return
    atomic_write_json(path=LSP_FILE, data=data)


@synchronized(_LOCK)
def list_servers() -> list[dict]:
    """Return isolated language-server configurations"""
    return copy.deepcopy(_load().get("servers", []))


@synchronized(_LOCK)
def remove_server(server_id: str) -> bool:
    """Remove one language-server configuration"""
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
    """Change whether one language server may start"""
    data = _load()
    if not _set_enabled(
        items=data.get("servers", []), item_id=server_id, enabled=enabled
    ):
        return False
    _save(data=data)
    return True


@synchronized(_LOCK)
def get_auto_diagnostics() -> bool:
    """Report whether file changes trigger automatic diagnostics"""
    data = _load()
    return bool(data.get("auto_diagnostics", True))


@synchronized(_LOCK)
def set_auto_diagnostics(enabled: bool) -> None:
    """Persist whether file changes trigger automatic diagnostics"""
    data = _load()
    data["auto_diagnostics"] = enabled
    _save(data=data)
