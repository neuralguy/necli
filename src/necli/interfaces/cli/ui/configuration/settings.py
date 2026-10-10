from __future__ import annotations

from copy import deepcopy
from typing import Any

from necli.core.ports.settings import SettingsPort

DEFAULTS: dict[str, Any] = {
    "display_full_blocks_compact": [],
    "display_full_blocks_full": ["*"],
    "mascot": {"enabled": True, "sleep_after_min": 5, "first_run_shown": False},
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
        ]
    },
    "diff": {"mode": "inline"},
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
        "lsp_references": {"label": "References", "emoji": "↗", "color_role": "warning"},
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

    for key, value in override.items():
        if key not in result:
            if key == "color" and {"label", "emoji", "color_role"}.issubset(base):
                result[key] = deepcopy(value)

            continue

        if isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(base=result[key], override=value)
        else:
            result[key] = deepcopy(value)

    return result


class UIConfig:
    """Read, update, and reset supported UI settings through the supplied settings port"""

    def __init__(self, *, settings: SettingsPort) -> None:
        """Store the settings port used for every UI read and write"""
        self._settings = settings

    def _stored(self, *, path: str) -> Any:
        """Return one persisted value by dotted path without defaults applied"""
        parts = path.split(".")
        value = self._settings.get(key=path, default=None)

        if value is not None:
            return value

        if len(parts) == 1:
            return None

        parent = self._settings.get(key=parts[0], default=None)

        if not isinstance(parent, dict):
            return None

        current: Any = parent

        for part in parts[1:]:
            if not isinstance(current, dict) or part not in current:
                return None

            current = current[part]

        return current

    def default(self, *, path: str, default: Any = None) -> Any:
        """Return an isolated built-in value by dotted path"""
        current: Any = DEFAULTS

        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                return default

            current = current[part]

        if isinstance(current, (dict, list, set)):
            return deepcopy(current)

        return current

    def get(self, *, path: str, default: Any = None) -> Any:
        """Return a UI value by dotted path with built-in defaults applied"""
        stored = self._stored(path=path)

        if stored is not None:
            if isinstance(stored, dict):
                base = self.default(path=path)

                if isinstance(base, dict):
                    return _deep_merge(base=base, override=stored)

                return deepcopy(stored)

            if isinstance(stored, (list, set)):
                return deepcopy(stored)

            return stored

        value = self.default(path=path)

        if value is not None:
            return value

        return default

    def set(self, *, path: str, value: Any) -> None:
        """Persist one supported UI value through the settings port"""
        marker = object()
        parts = path.split(".")
        tool_color_path = len(parts) == 3 and parts[0] == "tools" and parts[2] == "color"

        if (
            not path
            or any(part.startswith("_") for part in parts)
            or (self.default(path=path, default=marker) is marker and not tool_color_path)
        ):
            raise ValueError("invalid UI setting path")

        self._settings.set_value(key=path, value=value)

    def reset(self, *, path: str) -> None:
        """Reset one supported UI value to its built-in default"""
        marker = object()
        value = self.default(path=path, default=marker)

        if value is marker:
            raise KeyError(path)

        self.set(path=path, value=value)

    def _tool_settings(self, *, name: str) -> dict[str, str]:
        """Return validated display settings for a named tool entry"""
        value = self._stored(path=f"tools.{name}")

        if not isinstance(value, dict):
            value = DEFAULTS["tools"].get(name)

        if not isinstance(value, dict):
            value = {**DEFAULTS["tools"]["_default"], "label": name.replace("_", " ").title()}

        return deepcopy(value)

    def tool(self, *, name: str, category: str = "") -> dict[str, str]:
        """Return user overrides over the interface-supplied semantic category"""
        metadata = self._tool_settings(name=name)
        configured = self._stored(path=f"tools.{name}")

        if not isinstance(configured, dict):
            configured = {}

        categories = {
            "filesystem": {"emoji": "≡", "color_role": "info"},
            "files": {"emoji": "≡", "color_role": "info"},
            "network": {"emoji": "◎", "color_role": "accent"},
            "process": {"emoji": "●", "color_role": "warning"},
            "interaction": {"emoji": "?", "color_role": "accent"},
            "agent": {"emoji": "◉", "color_role": "magenta"},
            "context": {"emoji": "◇", "color_role": "info"},
            "planning": {"emoji": "☷", "color_role": "accent"},
            "mcp": {"emoji": "⌁", "color_role": "magenta"},
        }

        for key, value in categories.get(category, {}).items():
            if key not in configured and name not in DEFAULTS["tools"]:
                metadata[key] = value

        return metadata

    def mcp_display(self, *, server: str, tool: str) -> dict[str, str]:
        """Return MCP display metadata with supported label fields replaced"""
        template = self._tool_settings(name="_mcp")
        label = template.get("label", "{server}.{tool}")
        template["label"] = label.replace("{server}", server).replace("{tool}", tool)
        return template
