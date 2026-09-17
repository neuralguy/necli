"""Provide the unified settings overlay and action dispatcher

Objects:
    _SECTIONS: Defines settings sections and their menu entries

Classes:
    SettingsOverlay: Navigates settings sections and entries in the active shell
        __init__: Initializes the selected section and item
        _items: Returns entries for the selected section
        _clamp_item: Restricts the selected item to the current section
        render: Renders settings sections and entries
        hint: Returns key hints for the current focus
        version: Returns state used to detect overlay changes
        handle_key: Applies one navigation or selection key

Functions:
    _item_text: Normalizes a settings label and hint pair
    _open_action: Opens one selected settings action
    settings_interactive: Runs the settings overlay until the user exits
"""

from __future__ import annotations

from commands.menus.display import full_blocks_interactive, patch_diff_interactive
from commands.menus.helpers import helpers_interactive
from commands.menus.insights import insights_reports_interactive
from commands.menus.lang import lang_interactive
from commands.menus.lsp import lsp_interactive
from commands.menus.mcp import mcp_interactive
from commands.menus.memory import memory_interactive
from commands.menus.notifications import notifications_interactive
from commands.menus.params import params_interactive
from commands.menus.prompt import prompt_interactive
from commands.menus.ui_customization import ui_customization_interactive
from config.i18n import t as tr
from ui.overlay import Overlay
from ui.overlays import clip, key_hints, paint, row, spacer
from ui.shell import get_shell


def _item_text(label_key: str, hint_key: str) -> tuple[str, str]:
    """Normalize settings rows and avoid label/hint duplication"""
    label = tr(key=label_key).strip()
    hint = tr(key=hint_key).strip().rstrip(".。!;").strip()
    folded_label = label.casefold().rstrip(":：")
    folded_hint = hint.casefold()

    if folded_hint == folded_label:
        hint = ""
    elif folded_hint.startswith(folded_label):
        prefix_end = 0
        folded_prefix = ""

        for character in hint:
            folded_prefix += character.casefold()
            prefix_end += 1

            if folded_prefix == folded_label:
                break

        rest = hint[prefix_end:].lstrip(" :：-—–·")

        if rest:
            hint = rest

    if hint:
        return label, f"- {hint}"

    return label, ""


_SECTIONS = (
    (
        "model",
        "◈",
        (
            ("helpers", "helpers.title", "help.helpers"),
            ("params", "params.title", "help.params"),
            ("prompt", "prompt.title", "prompt.hint"),
        ),
    ),
    (
        "tools",
        "⌘",
        (
            ("lsp", "lsp.title", "help.lsp"),
            ("mcp", "mcp.title", "help.mcp"),
        ),
    ),
    (
        "interface",
        "◫",
        (
            ("lang", "lang.subtitle", "help.lang"),
            ("notifications", "notifications.title", "help.notifications"),
            ("display_blocks", "display.title", "display.hint"),
            ("patch_diff", "display.patch_diff", "display.patch_diff_hint"),
            (
                "ui_customization",
                "display.ui_customization",
                "display.ui_customization_hint",
            ),
        ),
    ),
    (
        "other",
        "⋯",
        (
            ("mascot", "display.ui_group.mascot", "display.ui_group.mascot_hint"),
            ("memory", "memory.title", "memory.hint"),
            ("insights_reports", "insights.reports.title", "insights.reports.hint"),
        ),
    ),
)


class SettingsOverlay(Overlay):
    """Navigate settings sections and entries in the active shell"""

    def __init__(self, section: int = 0, item: int = 0) -> None:
        """Initialize the selected section and item"""
        super().__init__()
        self.section = max(0, min(section, len(_SECTIONS) - 1))
        self.item = max(0, item)
        self.focus = "header"
        self._clamp_item()

    def _items(self):
        """Return entries for the selected section"""
        return _SECTIONS[self.section][2]

    def _clamp_item(self) -> None:
        """Restrict the selected item to the current section"""
        self.item = max(0, min(self.item, max(0, len(self._items()) - 1)))

    def render(self, width: int) -> str:
        """Render settings sections and entries"""
        lines = [paint(text=f"⚙︎ {tr(key='settings.title')}", role="accent", bold=True)]

        tabs: list[str] = []

        for i, (key, icon, _items) in enumerate(_SECTIONS):
            active = i == self.section
            focused = active and self.focus == "header"

            if focused:
                marker = "❯ "
            else:
                marker = "  "

            label = f"{marker}{icon} {tr(key=f'settings.section.{key}')}"

            if active:
                style = "accent"
            else:
                style = "dim_text"

            tabs.append(paint(text=label, role=style, bold=active))

        lines.append(clip(s="  ".join(tabs), width=max(8, width - 1)))
        lines.append(spacer())

        for i, (_action, label_key, hint_key) in enumerate(self._items()):
            label, hint = _item_text(label_key=label_key, hint_key=hint_key)
            lines.append(
                row(
                    label=label,
                    hint=hint,
                    selected=self.focus == "content" and i == self.item,
                    width=width,
                )
            )

        return "\n".join(lines)

    def hint(self) -> str:
        """Return key hints for the current focus"""

        if self.focus == "header":
            return key_hints(
                ("←→", tr(key="settings.switch_section")),
                ("↓/Enter", tr(key="settings.enter_section")),
                ("Esc", tr(key="common.cancel")),
            )

        return key_hints(
            ("↑↓", tr(key="settings.choose")),
            ("Enter", tr(key="settings.open")),
            ("Esc/Tab", tr(key="settings.header")),
        )

    def version(self):
        """Return state used to detect overlay changes"""
        return self.section, self.item, self.focus

    def handle_key(self, key: str, event) -> bool:
        """Apply one navigation or selection key"""
        del event

        if self.focus == "header":
            if key in ("left", "h"):
                self.section = (self.section - 1) % len(_SECTIONS)
                self.item = 0
            elif key in ("right", "l"):
                self.section = (self.section + 1) % len(_SECTIONS)
                self.item = 0
            elif key in ("down", "j", "enter", "tab"):
                self.focus = "content"
                self._clamp_item()
            elif key in ("escape", "c-c", "q", "Q"):
                self.finish(None)

            return True

        if key in ("up", "k"):
            if self.item == 0:
                self.focus = "header"
            else:
                self.item -= 1
        elif key in ("down", "j"):
            self.item = min(len(self._items()) - 1, self.item + 1)
        elif key == "enter":
            self.finish((self.section, self.item, self._items()[self.item][0]))
        elif key in ("escape", "tab"):
            self.focus = "header"
        elif key in ("c-c", "q", "Q"):
            self.finish(None)

        return True


async def _open_action(action: str) -> None:
    """Open the settings action selected by the user"""

    if action == "prompt":
        await prompt_interactive()
    elif action == "memory":
        await memory_interactive()
    elif action == "insights_reports":
        await insights_reports_interactive()
    elif action == "helpers":
        await helpers_interactive()
    elif action == "params":
        await params_interactive()
    elif action == "lsp":
        await lsp_interactive()
    elif action == "mcp":
        await mcp_interactive()
    elif action == "lang":
        await lang_interactive()
    elif action == "notifications":
        await notifications_interactive()
    elif action == "display_blocks":
        await full_blocks_interactive()
    elif action == "patch_diff":
        await patch_diff_interactive()
    elif action == "ui_customization":
        await ui_customization_interactive()
    elif action == "mascot":
        await ui_customization_interactive(initial_group="mascot")


async def settings_interactive() -> None:
    """Open the unified settings overlay and dispatch selected actions"""
    section = 0
    item = 0
    shell = get_shell()

    while True:
        result = await shell.run_overlay(SettingsOverlay(section=section, item=item))

        if result is None:
            return

        section, item, action = result
        await _open_action(action=action)
