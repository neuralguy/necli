from __future__ import annotations

import os
import sys
from traceback import format_exception
from typing import Any

from necli.core.models.permission import PermissionDecision, PermissionRequest
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.frontend_settings import PermissionSettings
from necli.interfaces.cli.ui.agent.shell_scope import get_shell, print_static
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.menu import run_ui_sync
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import (
    RESET,
    cell_width,
    clip,
    more_note,
    paint,
    row,
    scroll_window,
    spacer,
)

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
        prefix = ansi_style(name="strong") + foreground

    return f"{prefix}{text}{RESET}"


def _tool_display(request: PermissionRequest) -> tuple[str, str, str]:
    """Return emoji, label, and color role for one permission request"""
    return "", request.operation, "accent"


def _preview(request: PermissionRequest) -> str:
    """Build a compact preview from permission facts and resources"""
    return "  ".join((*request.resources, *request.risk.facts))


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

    return paint(text=current_ui_settings().get(key="menu_icons.enabled") * level, role=filled_role) + paint(text=current_ui_settings().get(key="menu_icons.disabled") * (steps - level), role="muted")


class PermissionOverlay(Overlay):
    """Render and handle the interactive permission chooser"""

    top_margin_rows = 1

    def __init__(
        self,
        request: PermissionRequest,
        emoji: str,
        label: str,
        color_role: str,
    ) -> None:
        """Initialize permission display state for one request"""
        super().__init__()
        self.request = request
        self.emoji = emoji
        self.label = label
        self.color_role = color_role
        self.danger = request.risk.level == "destructive"
        self.options = _options()
        self.selected = 0

        if self.danger:
            self.selected = _GROUP_BREAK

        self._label_width = min(
            34,
            max(cell_width(s=option["label"]) for option in self.options),
        )

    def _head(self, width: int) -> str:
        """Render the compact operation and target heading"""
        left = ""

        if self.emoji:
            left += f"{paint(text=self.emoji, role=self.color_role)} "

        left += paint(text=self.label, role=self.color_role, bold=True)
        preview = _preview(request=self.request)

        if preview:
            left += f" {ansi_style(name='secondary')}({preview}){RESET}"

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

    def version(self) -> tuple[int]:
        """Keep the decision chooser stable between actual selection changes."""
        return (self.selected,)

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


async def _ask_menu(
    request: PermissionRequest,
    emoji: str,
    label: str,
    color_role: str,
    preview: str,
    permissions: PermissionSettings,
) -> bool:
    """Request approval through the terminal permission menu"""
    shell = get_shell()

    if shell is None:
        # Never approve a permission request without the owned interactive shell.
        return False
    else:
        choice = await shell.run_overlay(
            PermissionOverlay(
                request=request,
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
        permissions.set_decision(tool=request.operation, decision="allow", scope="session")
        return True

    if choice == 2:
        permissions.set_decision(tool=request.operation, decision="allow", scope="process")
        return True

    if choice == 3:
        permissions.set_decision(tool=request.operation, decision="allow", scope="forever")
        return True

    return False


def confirm_tool_call_sync(
    request: PermissionRequest, *, permissions: PermissionSettings, diagnostics: DiagnosticSink,
) -> bool:
    """Resolve a permission request for the synchronous tool executor"""
    emoji, label, color_role = _tool_display(request=request)
    preview = _preview(request=request)
    if _is_headless():
        print_static(
            renderable=f"  [{theme_color(role='error')}]"
            f"{tr(key='perm.headless_denied', tool=request.operation)}"
            f"[/{theme_color(role='error')}]"
        )
        return False

    try:
        return bool(
            run_ui_sync(
                coro=_ask_menu(
                    request=request,
                    emoji=emoji,
                    label=label,
                    color_role=color_role,
                    preview=preview,
                    permissions=permissions,
                ),
                shell=get_shell(),
            )
        )
    except Exception as exc:
        diagnostics.record(
            level="warning", event_name="cli.permission.menu_failed",
            message="Permission menu failed; tool execution denied",
            values={"operation": request.operation, "error": str(exc),
                    "error_type": type(exc).__name__, "traceback": "".join(format_exception(exc))},
        )
        return False

class TerminalPermissionConfirmation:
    """Request interactive approval through an owned, fail-closed permission port."""

    def __init__(self, *, permissions: PermissionSettings, diagnostics: DiagnosticSink):
        self._permissions = permissions
        self._diagnostics = diagnostics

    async def decide(self, *, request: PermissionRequest) -> PermissionDecision:
        if _is_headless():
            return PermissionDecision(allowed=False, reason="Terminal confirmation requires an interactive TTY")
        emoji, label, color_role = _tool_display(request=request)
        try:
            approved = await _ask_menu(
                request=request, emoji=emoji, label=label, color_role=color_role,
                preview=_preview(request=request), permissions=self._permissions,
            )
        except Exception as exc:
            self._diagnostics.record(
                level="warning", event_name="cli.permission.confirmation_failed",
                message="Permission confirmation failed; tool execution denied",
                values={"operation": request.operation, "error": str(exc),
                        "error_type": type(exc).__name__, "traceback": "".join(format_exception(exc))},
            )
            return PermissionDecision(allowed=False, reason="Permission confirmation failed")
        return PermissionDecision(allowed=approved, reason="" if approved else "User denied permission")
