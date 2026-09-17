"""Request approval before tools execute operations that require user consent

Constants:
    _GROUP_BREAK: Marks the first deny option in the permission menu

Classes:
    PermissionOverlay: Renders and handles the interactive permission chooser
        __init__: Initializes permission display state for one tool call
        _head: Renders the compact tool and target heading
        _option_rows: Renders the visible permission choices
        render: Renders the complete permission overlay body
        hint: Returns the overlay footer hint
        handle_key: Applies navigation and selection keys

Functions:
    _is_headless: Returns whether permission prompts cannot use an interactive terminal
    _hex_to_ansi_fg: Converts a theme hex color into a terminal foreground sequence
    _color: Applies one theme role to fallback menu text
    _tool_display: Returns display metadata for one tool call
    _count_lines: Counts logical lines in arbitrary tool content
    _clip: Normalizes and clips arbitrary values for compact previews
    _smart_preview: Builds a compact description of one requested tool operation
    _menu_title: Builds the fallback menu title for one requested tool operation
    _is_destructive: Returns whether one tool call should default to denial
    _options: Builds the ordered permission choices
    _reach_meter: Renders the persistence reach indicator for one choice
    _ask_telegram: Requests approval through the active Telegram bridge when configured
    _ask_menu: Requests approval through the terminal permission menu
    confirm_tool_call_sync: Resolves a permission request for the synchronous executor
"""

from __future__ import annotations

import html
import os
import re
import sys
from typing import Any

import config
import tools
from agent.workspace import get_working_dir, resolve_path
from config.i18n import plural
from config.i18n import t as tr
from config.logger import logger
from config.permissions import set_decision
from config.themes import t as theme_color
from config.ui import ui
from telegram.bridge import get_bridge
from ui import overlays
from ui.menu import run_ui_sync
from ui.overlay import Overlay
from ui.overlays import DIM, RESET, cell_width, clip, more_note, paint, row, scroll_window, spacer
from ui.shell import get_shell, print_static

_GROUP_BREAK = 4


def _is_headless() -> bool:
    """Return whether permission prompts cannot use an interactive terminal"""

    if os.environ.get("AGENT_HEADLESS") == "1":
        return True

    try:
        return not sys.stdin.isatty() or not sys.stdout.isatty()
    except (OSError, ValueError):
        return True


def _hex_to_ansi_fg(value: str) -> str:
    """Convert a theme hex color into a terminal foreground sequence"""
    value = value.lstrip("#")

    try:
        red = int(value[0:2], 16)
        green = int(value[2:4], 16)
        blue = int(value[4:6], 16)
    except (IndexError, ValueError):
        return ""

    return f"\x1b[38;2;{red};{green};{blue}m"


def _color(text: str, role: str, *, bold: bool = False) -> str:
    """Apply one theme role to fallback menu text"""
    foreground = _hex_to_ansi_fg(value=theme_color(role=role))

    if not foreground:
        return text

    prefix = foreground

    if bold:
        prefix = f"\x1b[1m{foreground}"

    return f"{prefix}{text}{RESET}"


def _tool_display(call: tools.ToolCall) -> tuple[str, str, str]:
    """Return emoji, label, and color role for one tool call"""
    metadata = ui.tool(name=call.tool_name)
    emoji = metadata.get("emoji", "").strip()
    label = metadata.get("label", "").strip()

    if not label:
        label = call.tool_name

    color_role = metadata.get("color_role", "accent")
    return emoji, label, color_role


def _count_lines(value: Any) -> int:
    """Count logical lines in arbitrary tool content"""

    if not isinstance(value, str):
        value = str(value or "")

    if not value:
        return 0

    return value.count("\n") + 1


def _clip(value: Any, limit: int = 56) -> str:
    """Normalize and clip an arbitrary value for a compact preview"""
    normalized = " ".join(str(value or "").split())

    if len(normalized) > limit:
        return f"{normalized[: limit - 1]}…"

    return normalized


def _smart_preview(call: tools.ToolCall) -> str:
    """Build a compact description of one requested tool operation"""
    name = call.tool_name
    args = call.args

    def path_of() -> str:
        """Return the compact absolute target path from the current tool arguments"""
        path = args.get("path")

        if isinstance(path, (list, tuple)):
            if len(path) != 1:
                return f"{len(path)} files"

            path = path[0]

        if not path:
            return ""

        expanded = os.path.expanduser(str(path))

        if os.path.isabs(expanded):
            absolute = expanded
        else:
            absolute = os.path.abspath(expanded)

        return _clip(value=absolute, limit=60)

    if name == "shell":
        command = str(args["command"])
        lines = command.splitlines()

        if not lines:
            return "empty command"

        return f"$ {_clip(value=lines[0], limit=60)}"

    if name == "create_file":
        path = path_of()
        line_count = _count_lines(value=args.get("content"))

        if "b64" in args:
            return f"{path}  (binary)"

        if line_count:
            return f"{path}  ({line_count} lines)"

        return path

    if name == "patch_file":
        path = path_of()
        patches = args.get("patches")

        if isinstance(patches, list):
            return f"{path}  ({len(patches)} {plural(len(patches), 'patch', 'patches')})"

        return f"{path}  (invalid patch)"

    if name in ("read", "grep"):
        pattern = args.get("pattern")

        if pattern:
            location = path_of()

            if not location:
                location = "."

            return f"{_clip(value=pattern, limit=32)}  in {location}"

        location = path_of()

        if location:
            return location

        return "."

    if name == "web_search":
        queries = args.get("queries", [])

        if isinstance(queries, str):
            queries = [queries]

        if not queries:
            return ""

        return _clip(
            value=" · ".join(str(query) for query in queries[:3]),
            limit=60,
        )

    if name == "web_fetch":
        urls = args.get("urls", [])

        if isinstance(urls, str):
            urls = [urls]

        if not urls:
            return ""

        return _clip(
            value=", ".join(str(url) for url in urls[:2]),
            limit=60,
        )

    parts: list[str] = []

    for key, value in list(args.items())[:3]:
        if key in ("content", "b64", "diff", "patches"):
            parts.append(f"{key}=…")
        else:
            parts.append(f"{key}={_clip(value=value, limit=28)}")

    if parts:
        return "  ".join(parts)

    return "no args"


def _menu_title(emoji: str, label: str, color_role: str, preview: str) -> str:
    """Build the fallback menu title for one requested tool operation"""
    heading = ""

    if emoji:
        heading = f"{_hex_to_ansi_fg(value=theme_color(role=color_role))}{emoji} {RESET}"

    heading += (
        f"\x1b[1m{_hex_to_ansi_fg(value=theme_color(role=color_role))}{label}{RESET}"
    )

    if preview:
        heading += f" {DIM}({preview}){RESET}"

    return heading


def _is_destructive(call: tools.ToolCall) -> bool:
    """Return whether one tool call should default to denial"""
    name = call.tool_name
    args = call.args

    if name == "shell":
        command = str(args["command"])
        # Match destructive shell operations including recursive deletion, disk writes, forceful Git changes, privilege escalation, destructive SQL, and destructive service or container commands
        danger_pattern = r"""(?xi)
        \brm\s+(-\w*\s+)*-\w*[rf] | \bshred\b | \bmkfs | \bdd\s+if= | \bfdisk\b
        | :\(\)\s*\{ | \bchmod\s+-?R?\s*777 | \bchown\s+-R\b
        | >\s*/dev/(sd|nvme|disk) | \bkill\s+-9\b | \bpkill\b | \bkillall\b
        | \bsudo\b | \bsu\s+-\b
        | \bgit\s+(push\s+.*--force|reset\s+--hard|clean\s+-\w*[fd])
        | \b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|)sh
        | \bshutdown\b | \breboot\b | \bsystemctl\s+(stop|disable|mask)\b
        | \bdocker\s+(rm|rmi|system\s+prune)\b | \bnpm\s+publish\b
        | \bDROP\s+(TABLE|DATABASE)\b | \bTRUNCATE\s+TABLE\b
        | \bhistory\s+-c\b | \bcrontab\s+-r\b
        """
        return bool(re.search(pattern=danger_pattern, string=command))

    file_write = name in ("create_file", "patch_file")

    if name in ("docx", "pptx"):
        action = str(args.get("action", "")).lower()

        if action in ("create", "edit", "render"):
            file_write = True

    if not file_write:
        return False

    working_dir = os.path.realpath(get_working_dir())
    path_value = args.get("path")

    if isinstance(path_value, (list, tuple)):
        paths = [str(path) for path in path_value]
    elif path_value:
        paths = [str(path_value)]
    else:
        paths = []

    for raw_path in paths:
        try:
            full_path = os.path.realpath(str(resolve_path(path=raw_path)))
        except (OSError, ValueError):
            return True

        if any(
            full_path == directory or full_path.startswith(f"{directory}{os.sep}")
            for directory in (
                "/etc",
                "/usr",
                "/bin",
                "/sbin",
                "/boot",
                "/lib",
                "/var/lib",
                "/System",
                "/Library",
                "/Windows",
            )
        ):
            return True

        if full_path != working_dir and not full_path.startswith(f"{working_dir}{os.sep}"):
            return True

        if f"{os.sep}.ssh{os.sep}" in full_path or full_path.endswith("/.env"):
            return True

    return False


def _options() -> list[dict[str, Any]]:
    """Build the ordered permission choices used by both terminal paths"""
    return [
        {
            "label": tr(key="perm.allow_once"),
            "hint": tr(key="perm.allow_once_hint"),
            "role": "success",
            "reach": 1,
        },
        {
            "label": tr(key="perm.allow_session"),
            "hint": tr(key="perm.allow_session_hint"),
            "role": "success",
            "reach": 2,
        },
        {
            "label": tr(key="perm.allow_process"),
            "hint": tr(key="perm.allow_process_hint"),
            "role": "success",
            "reach": 3,
        },
        {
            "label": tr(key="perm.allow_forever"),
            "hint": tr(key="perm.allow_forever_hint"),
            "role": "success",
            "reach": 4,
        },
        {
            "label": tr(key="perm.deny_once"),
            "hint": "",
            "role": "error",
            "reach": 0,
        },
    ]


def _reach_meter(level: int, role: str) -> str:
    """Render the persistence reach indicator for one permission choice"""
    steps = 4
    filled_role = role

    if level >= steps:
        filled_role = "warning"

    return paint(text="●" * level, role=filled_role) + paint(text="○" * (steps - level), role="muted")


class PermissionOverlay(Overlay):
    """Render and handle the interactive permission chooser"""

    top_margin_rows = 1

    def __init__(
        self,
        call: tools.ToolCall,
        emoji: str,
        label: str,
        color_role: str,
    ) -> None:
        """Initialize permission display state for one tool call"""
        super().__init__()
        self.call = call
        self.emoji = emoji
        self.label = label
        self.color_role = color_role
        self.danger = _is_destructive(call=call)
        self.options = _options()
        self.selected = 0

        if self.danger:
            self.selected = _GROUP_BREAK

        self._label_width = min(
            34,
            max(cell_width(s=option["label"]) for option in self.options),
        )

    def _head(self, width: int) -> str:
        """Render the compact tool and target heading"""
        left = ""

        if self.emoji:
            left += f"{paint(text=self.emoji, role=self.color_role)} "

        left += paint(text=self.label, role=self.color_role, bold=True)
        preview = _smart_preview(call=self.call)

        if preview:
            left += f" {DIM}({preview}){RESET}"

        return clip(s=left, width=max(10, width - 1))

    def _option_rows(self, width: int, budget: int) -> list[str]:
        """Render the visible permission choices within the row budget"""
        total = len(self.options)
        show_group_gap = budget >= total + 1

        if show_group_gap:
            start = 0
            end = total
            above = 0
            below = 0
        else:
            start, end, above, below = scroll_window(total=total, selected=self.selected, budget=budget)

        output: list[str] = []

        if above:
            output.append(more_note(n=above, up=True))

        for index in range(start, end):
            if show_group_gap and index == _GROUP_BREAK:
                output.append(spacer())

            option = self.options[index]
            reach = int(option["reach"])
            badge = ""

            if reach:
                badge = _reach_meter(level=reach, role=option["role"])

            output.append(
                row(
                    label=option["label"],
                    hint=option["hint"],
                    selected=index == self.selected,
                    width=width,
                    role=option["role"],
                    mark=str(index + 1),
                    badge=badge,
                    label_width=self._label_width,
                )
            )

        if below:
            output.append(more_note(n=below, up=False))

        return output

    def render(self, width: int) -> str:
        """Render the complete permission overlay body"""
        budget = 16

        if self.shell is not None:
            budget = self.shell.overlay_budget()

        lines = [self._head(width=width), spacer()]
        lines.extend(self._option_rows(width=width, budget=max(1, budget - 2)))
        return "\n".join(lines)

    def hint(self) -> str:
        """Return the overlay footer hint"""
        return ""

    def handle_key(self, key: str, event) -> bool:
        """Apply navigation and selection keys"""
        total = len(self.options)

        if key in ("up", "k"):
            self.selected = (self.selected - 1) % total
        elif key in ("down", "j"):
            self.selected = (self.selected + 1) % total
        elif key == "home":
            self.selected = 0
        elif key == "end":
            self.selected = total - 1
        elif key == "enter":
            self.finish(self.selected)
        elif key in ("escape", "c-c"):
            self.finish(None)
        elif len(key) == 1 and key.isdigit() and 1 <= int(key) <= total:
            self.selected = int(key) - 1

        return True


def _ask_telegram(label: str, preview: str) -> bool | None:
    """Request approval through the active Telegram bridge when configured"""

    if not config.get_telegram_enabled() or not config.get_telegram_approve():
        return None

    bridge = get_bridge()

    if not bridge.is_running:
        return None

    question = (
        f"⚠ <b>{html.escape(label)}</b>\n"
        f"<code>{html.escape(preview)}</code>\n\n"
        f"{tr(key='perm.run_q', tool=label)}"
    )

    try:
        allowed = bool(bridge.request_approval(question))
    except Exception as exc:
        logger.opt(exception=True).debug(f"Telegram approval failed: {exc}")
        return None

    if not _is_headless():
        icon = "✗"
        role = "error"
        decision = "denied"

        if allowed:
            icon = "✓"
            role = "success"
            decision = "allowed"

        print_static(
            renderable=f"  [{theme_color(role=role)}]{icon} TG: {label} {decision}"
            f"[/{theme_color(role=role)}]"
        )

    return allowed


async def _ask_menu(
    call: tools.ToolCall,
    emoji: str,
    label: str,
    color_role: str,
    preview: str,
) -> bool:
    """Request approval through the terminal permission menu"""
    shell = get_shell()

    if shell is None:
        items: list[dict[str, str]] = []

        for option in _options():
            items.append(
                {
                    "label": _color(
                        text=option["label"],
                        role=option["role"],
                    ),
                    "hint": option["hint"],
                }
            )

        current = 0

        if _is_destructive(call=call):
            current = _GROUP_BREAK

        choice = await overlays.select_menu(
            items=items,
            current=current,
            title=_menu_title(
                emoji=emoji,
                label=label,
                color_role=color_role,
                preview=preview,
            ),
        )
    else:
        choice = await shell.run_overlay(
            PermissionOverlay(
                call=call,
                emoji=emoji,
                label=label,
                color_role=color_role,
            )
        )

    if choice is None or choice == _GROUP_BREAK:
        return False

    if choice == 0:
        return True

    if choice == 1:
        set_decision(tool=call.tool_name, decision="allow", scope="session")
        return True

    if choice == 2:
        set_decision(tool=call.tool_name, decision="allow", scope="process")
        return True

    if choice == 3:
        set_decision(tool=call.tool_name, decision="allow", scope="forever")
        return True

    return False


def confirm_tool_call_sync(call: tools.ToolCall) -> bool:
    """Resolve a permission request for the synchronous tool executor"""
    emoji, label, color_role = _tool_display(call=call)
    preview = _smart_preview(call=call)
    decision = _ask_telegram(label=label, preview=preview)

    if decision is not None:
        return decision

    if _is_headless():
        print_static(
            renderable=f"  [{theme_color(role='error')}]"
            f"{tr(key='perm.headless_denied', tool=call.tool_name)}"
            f"[/{theme_color(role='error')}]"
        )
        return False

    try:
        return bool(
            run_ui_sync(
                coro=_ask_menu(
                    call=call,
                    emoji=emoji,
                    label=label,
                    color_role=color_role,
                    preview=preview,
                )
            )
        )
    except Exception as exc:
        logger.opt(exception=True).warning(f"Permission menu failed and denied the call: {exc}")
        return False