"""Persist runtime UI customization and provide validated tool display metadata

Objects:
    DEFAULTS: Stores supported UI customization values
    ui: Provides the process-wide UI configuration instance

Classes:
    UIConfig: Loads, reads, updates, and resets supported UI settings
        __init__: Initializes lazy state and synchronization
        _ensure_loaded: Loads and merges persisted settings once
        _write_defaults: Persists built-in defaults when no UI file exists
        get: Returns an isolated value by dotted path
        default: Returns a built-in value by dotted path
        set: Persists one supported UI value
        reset: Restores one supported UI value to its built-in default
        _tool_settings: Returns validated metadata for one tool
        tool: Returns display metadata for one tool
        mcp_display: Returns interpolated display metadata for an MCP tool

Functions:
    _deep_merge: Recursively merges persisted overrides onto defaults
"""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from typing import Any

from config.atomic import atomic_write_json
from config.logger import logger
from config.paths import BASE_DIR, UI_FILE

DEFAULTS: dict[str, Any] = {
    "mascot": {
        "enabled": True,
        "sleep_after_min": 5,
        "first_run_shown": False,
    },
    "limits": {
        "max_width": 100,
        "compact_preview_lines": 8,
        "compact_preview_lines_shell": 5,
        "compact_head_lines": 10,
        "compact_tail_lines": 10,
        "partial_lang_bypass_threshold": 50000,
    },
    "paddings": {"subagent_panel": [0, 1]},
    "symbols": {
        "tree_branch": "├─ ",
        "tree_last": "└─ ",
        "summary_prefix": "⎿  ",
        "diff_separator": "  │  ",
        "patch_hunk_separator": "︙",
        "ellipsis": "…",
        "thinking_emoji": "⋯",
    },
    "spinner": {
        "frames": [
            "\u280b",
            "\u2819",
            "\u2839",
            "\u2838",
            "\u283c",
            "\u2834",
            "\u2826",
            "\u2827",
            "\u2807",
            "\u280f",
        ],
    },
    "diff": {
        "mode": "inline",
    },
    "diff_colors": {
        "bg_delete": None,
        "bg_add": None,
        "fg_delete": None,
        "fg_add": None,
        "prefix_delete": "- ",
        "prefix_add": "+ ",
    },
    "tools": {
        "poll": {"label": "Poll", "emoji": "?", "color_role": "accent"},
        "shell": {"label": "Shell", "emoji": "●", "color_role": "warning"},
        "read": {"label": "Read", "emoji": "≡", "color_role": "info"},
        "grep": {"label": "Grep", "emoji": "⌕", "color_role": "info"},
        "patch_file": {"label": "Patch", "emoji": "⚒︎", "color_role": "warning"},
        "create_file": {"label": "Create", "emoji": "✦", "color_role": "success"},
        "web_search": {"label": "Search", "emoji": "◎", "color_role": "accent"},
        "web_fetch": {"label": "Fetch", "emoji": "◎", "color_role": "accent"},
        "image_search": {"label": "Images", "emoji": "▧ ", "color_role": "accent"},
        "subagent": {"label": "Subagent", "emoji": "◉", "color_role": "magenta"},
        "plan": {"label": "Plan", "emoji": "☷", "color_role": "accent"},
        "skill": {"label": "Skill", "emoji": "◇", "color_role": "info"},
        "docx": {"label": "DOCX", "emoji": "▱", "color_role": "success"},
        "pptx": {"label": "PPTX", "emoji": "▥", "color_role": "success"},
        "lsp_references": {
            "label": "References",
            "emoji": "↗",
            "color_role": "warning",
        },
        "expand_tool_result": {"label": "Expand", "emoji": "⌕", "color_role": "info"},
        "memory": {"label": "Memory", "emoji": "◈", "color_role": "purple"},
        "_default": {"label": "Tool", "emoji": "●", "color_role": "warning"},
        "_mcp": {"label": "{server}.{tool}", "emoji": "⌁", "color_role": "magenta"},
    },
    "live_stream": {
        "refresh_per_second": 8,
        "reserved_lines": 14,
        "min_visible_lines": 10,
        "compact_active_live": False,
    },
    "subagent": {
        "max_width": 0,
        "header_emoji": "◉",
        "done_emoji": "✓",
        "error_emoji": "×",
        "max_concurrency": 12,
        "prompt_lines": 2,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge persisted overrides onto isolated defaults"""
    result = deepcopy(base)

    for k, v in override.items():
        if k not in result:
            if k == "color" and {"label", "emoji", "color_role"}.issubset(base):
                result[k] = deepcopy(v)

            continue

        if isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(base=result[k], override=v)
        else:
            result[k] = deepcopy(v)
    return result


class UIConfig:
    """Load, read, update, and reset supported UI settings"""

    def __init__(self) -> None:
        """Initialize lazy configuration state and synchronization"""
        self._data: dict[str, Any] | None = None
        self._load_failed = False
        self._lock = threading.RLock()

    def _ensure_loaded(self) -> dict[str, Any]:
        """Load and merge persisted settings once"""

        with self._lock:
            if self._data is not None:
                return self._data
            try:
                BASE_DIR.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                logger.warning(f"UI data directory creation failed for {BASE_DIR}: {error}")

            self._load_failed = False
            if not UI_FILE.exists():
                self._write_defaults()
                self._data = deepcopy(DEFAULTS)
                return self._data

            try:
                with UI_FILE.open("r", encoding="utf-8") as f:
                    user_data = json.load(f)
                if not isinstance(user_data, dict):
                    logger.warning(f"UI config {UI_FILE} is not a JSON object, using defaults")
                    self._load_failed = True
                    self._data = deepcopy(DEFAULTS)
                else:
                    self._data = _deep_merge(base=DEFAULTS, override=user_data)
            except (json.JSONDecodeError, OSError) as error:
                logger.warning(f"UI config load failed for {UI_FILE}: {error}. Using defaults")
                self._load_failed = True
                self._data = deepcopy(DEFAULTS)
            return self._data

    def _write_defaults(self) -> None:
        """Persist built-in defaults when no UI file exists"""

        try:
            atomic_write_json(path=UI_FILE, data=DEFAULTS)
        except OSError as error:
            logger.warning(f"UI defaults write failed for {UI_FILE}: {error}")

    def get(self, path: str, default: Any = None) -> Any:
        """Return an isolated UI value by dotted path"""
        data = self._ensure_loaded()
        cur: Any = data
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        if isinstance(cur, (dict, list, set)):
            return deepcopy(cur)

        return cur

    def default(self, path: str, default: Any = None) -> Any:
        """Return an isolated built-in value by dotted path"""
        cur: Any = DEFAULTS
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        if isinstance(cur, (dict, list, set)):
            return deepcopy(cur)

        return cur

    def set(self, path: str, value: Any) -> None:
        """Persist one supported UI value and make it effective immediately"""
        marker = object()
        tool_color_path = False
        parts = path.split(".")

        if len(parts) == 3 and parts[0] == "tools" and parts[2] == "color":
            tool_color_path = parts[1] in DEFAULTS["tools"]

        if (
            not path
            or path.startswith("_")
            or (
                self.default(path=path, default=marker) is marker
                and not tool_color_path
            )
        ):
            raise ValueError("invalid UI setting path")
        with self._lock:
            current = self._ensure_loaded()
            if self._load_failed:
                logger.warning(f"Refusing to overwrite unreadable UI config: {UI_FILE}")
                return
            data = deepcopy(current)
            parts = path.split(".")
            cur = data
            for part in parts[:-1]:
                child = cur.get(part)
                if not isinstance(child, dict):
                    child = {}
                    cur[part] = child
                cur = child
            cur[parts[-1]] = deepcopy(value)
            atomic_write_json(path=UI_FILE, data=data)
            self._data = data

    def reset(self, path: str) -> None:
        """Reset one UI value to the built-in default"""
        marker = object()
        value = self.default(path=path, default=marker)
        if value is marker:
            raise KeyError(path)
        self.set(path=path, value=value)

    def _tool_settings(self, name: str) -> dict[str, str]:
        """Return validated display settings for a named tool entry"""
        tools = self._ensure_loaded().get("tools", {})

        if not isinstance(tools, dict):
            tools = DEFAULTS["tools"]

        value = tools.get(name)

        if not isinstance(value, dict):
            value = DEFAULTS["tools"].get(name, DEFAULTS["tools"]["_default"])

        return deepcopy(value)

    def tool(self, name: str) -> dict[str, str]:
        """Return display metadata for a tool"""
        return self._tool_settings(name=name)

    def mcp_display(self, server: str, tool: str) -> dict[str, str]:
        """Return MCP tool display metadata with supported label fields replaced"""
        template = self._tool_settings(name="_mcp")
        label = template.get("label", "{server}.{tool}")
        template["label"] = label.replace("{server}", server).replace("{tool}", tool)
        return template


ui = UIConfig()
