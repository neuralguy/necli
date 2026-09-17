"""Edit terminal UI configuration with live previews

Objects
-------
_INFO
    Describes configurable UI settings for search and preview text

Classes
-------
UIGroup
    Describes one UI customization group
UISettingsOverlay
    Presents searchable settings and a live preview
    __init__
        Initializes group, search, selection, and preview state
    _haystack
        Builds searchable text for one setting path
    on_text_changed
        Updates filtered settings when the search query changes
    _list_lines
        Renders the visible settings list
    render
        Renders settings, search, and live preview panes
    hint
        Returns keyboard hints for UI customization
    version
        Returns the render-cache key for current UI customization state
    handle_key
        Handles search, navigation, editing, reset, and closing

Functions
---------
_groups
    Builds the configurable UI groups
_search_group
    Builds the synthetic search-all group
_resolve_group
    Resolves a group key or object to a UI group
_flatten
    Flattens nested UI defaults into dotted setting paths
_settings
    Returns settings belonging to one UI group
_short
    Formats a compact setting value
_visible
    Makes whitespace visible in preview text
_value_label
    Formats a human-readable setting value
_display_value
    Applies theme styling to a setting value
_tool_name
    Formats a configured tool target name
_effect_text
    Describes the visible effect of a setting
_setting_name
    Formats a human-readable setting name
_parse
    Parses edited text according to a setting template
_diff_preview
    Builds a diff-setting preview
_colored_role_lines
    Wraps available theme roles into colored lines
_effect_lines
    Wraps setting effect text for the preview pane
_tool_preview
    Builds a tool-setting preview
_tree_preview
    Builds a tree-symbol preview
_thinking_preview
    Builds a reasoning-symbol preview
_subagent_preview
    Builds a subagent-setting preview
_symbols_preview
    Builds a symbol-setting preview
_limit_preview
    Builds a limit-setting preview
_padding_preview
    Builds a padding-setting preview
_spinner_preview
    Builds a spinner-setting preview
_live_preview
    Builds a live-stream-setting preview
_preview_lines
    Dispatches to the preview builder for a setting
_edit
    Edits one UI setting
ui_customization_interactive
    Runs the UI customization workflow
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import Any

from commands.menus._style import card_menu
from config.i18n import t as _
from config.themes import ROLE_LABELS, ROLES
from config.ui import DEFAULTS, ui
from ui import overlays
from ui.overlays import (
    DIM,
    RESET,
    Overlay,
    clip,
    input_line,
    key_hints,
    more_note,
    pad,
    paint,
    row,
    scroll_window,
)
from ui.shell import get_shell


@dataclass(frozen=True)
class UIGroup:
    """Describe one UI customization group"""
    key: str
    label: str
    hint: str
    prefixes: tuple[str, ...]


def _groups() -> list[UIGroup]:
    """Build the configurable UI groups"""
    specs = (
        ("limits", ("limits.",)),
        ("paddings", ("paddings.",)),
        ("symbols", ("symbols.",)),
        ("activity", ("spinner.",)),
        ("diff", ("diff.", "diff_colors.")),
        ("tools", ("tools.",)),
        ("response", ("live_stream.",)),
        ("subagents", ("subagent.",)),
    )
    return [
        UIGroup(
            key=key,
            label=_(key=f"display.ui_group.{key}"),
            hint=_(key=f"display.ui_group.{key}_hint"),
            prefixes=prefixes,
        )
        for key, prefixes in specs
    ]


def _search_group() -> UIGroup:
    """Build the synthetic search-all group"""
    return UIGroup(
        key="search",
        label=_(key="display.ui_search_all"),
        hint=_(key="display.ui_search_all_hint"),
        prefixes=("",),
    )


def _resolve_group(group: UIGroup | str | None) -> UIGroup | None:
    """Resolve a group key or object to a UI group"""

    if group is None or isinstance(group, UIGroup):
        return group

    if group == "search":
        return _search_group()

    if group == "mascot":
        return UIGroup(
            key="mascot",
            label=_(key="display.ui_group.mascot"),
            hint=_(key="display.ui_group.mascot_hint"),
            prefixes=("mascot.",),
        )

    return next((item for item in _groups() if item.key == group), None)


def _flatten(value: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    """Flatten nested UI defaults into dotted setting paths"""
    rows: list[tuple[str, Any]] = []

    for key, child in value.items():
        path = key

        if prefix:
            path = f"{prefix}.{key}"

        if isinstance(child, dict):
            rows.extend(_flatten(value=child, prefix=path))
        else:
            rows.append((path, child))

    return rows


def _settings(group: UIGroup | str | None = None) -> list[tuple[str, Any]]:
    """Return settings belonging to one UI group"""
    rows: list[tuple[str, Any]] = []

    for root, defaults in DEFAULTS.items():
        if not isinstance(defaults, dict):
            continue

        rows.extend(
            (f"{root}.{path}", default)
            for path, default in _flatten(value=defaults)
        )

    selected = _resolve_group(group=group)

    if group is not None and selected is None:
        return []

    if selected is None:
        return rows

    return [
        (path, default)
        for path, default in rows
        if path.startswith(selected.prefixes)
    ]


def _short(value: Any, limit: int = 34) -> str:
    """Format a compact setting value"""

    if isinstance(value, list):
        text = ", ".join(str(item) for item in value)
    elif isinstance(value, bool):
        text = "disabled"

        if value:
            text = "enabled"
    else:
        text = str(value)

    text = text.replace("\n", "\\n")

    if len(text) <= limit:
        return text

    return text[: limit - 1] + "…"


_INFO: dict[str, tuple[str, str]] = {
    "limits.max_width": ("panel width", "Limits panels to the terminal width or the configured character count"),
    "limits.compact_preview_lines": ("compact tool preview lines", "Sets the tool-result lines visible before the full output is opened"),
    "limits.compact_preview_lines_shell": ("compact shell preview lines", "Sets the shell-output lines visible before the full output is opened"),
    "limits.compact_head_lines": ("compact block head", "Keeps the configured number of leading lines when a compact block is shortened"),
    "limits.compact_tail_lines": ("compact block tail", "Keeps the configured number of trailing lines when a compact block is shortened"),
    "limits.partial_lang_bypass_threshold": ("stream highlighting threshold", "Disables expensive syntax highlighting after the configured response length"),
    "paddings.subagent_panel": ("subagent panel padding", "Sets vertical and horizontal padding for the multiline subagent block"),
    "symbols.tree_branch": ("tree branch", "Changes the prefix for a tree item followed by siblings"),
    "symbols.tree_last": ("last tree branch", "Changes the prefix for the last item at a tree level"),
    "symbols.summary_prefix": ("summary prefix", "Changes the symbol before a compact tool-result summary"),
    "symbols.diff_separator": ("diff column separator", "Changes the separator between before and after columns in side-by-side diffs"),
    "symbols.patch_hunk_separator": ("patch hunk separator", "Changes the marker between independent patch hunks"),
    "symbols.ellipsis": ("ellipsis marker", "Changes the marker appended to shortened text"),
    "symbols.thinking_emoji": ("reasoning symbol", "Changes the symbol displayed beside reasoning blocks"),
    "spinner.frames": ("spinner frames", "Sets the animation frames displayed while waiting for a response"),
    "diff.mode": ("diff layout", "Chooses inline rows or side-by-side before and after columns"),
    "diff_colors.prefix_delete": ("deleted-line prefix", "Changes the text before each deleted diff row"),
    "diff_colors.prefix_add": ("added-line prefix", "Changes the text before each added diff row"),
    "live_stream.refresh_per_second": ("response refresh rate", "Sets active-response redraws per second"),
    "live_stream.reserved_lines": ("reserved terminal lines", "Reserves lines for input, status, and service areas"),
    "live_stream.min_visible_lines": ("minimum live height", "Prevents the active-response area from becoming shorter than this line count"),
    "live_stream.compact_active_live": ("compact active response", "Removes extra framing and padding while a response is streaming"),
    "subagent.max_width": ("subagent panel width", "Limits the subagent panel width, with zero using the full terminal width"),
    "subagent.header_emoji": ("subagent header symbol", "Changes the symbol before an active subagent or group name"),
    "subagent.done_emoji": ("subagent completion symbol", "Changes the symbol for successful subagent completion"),
    "subagent.error_emoji": ("subagent error symbol", "Changes the symbol for failed subagent completion"),
    "subagent.max_concurrency": ("subagent concurrency", "Limits the number of subagents running at the same time"),
    "subagent.prompt_lines": ("subagent prompt lines", "Limits source-task lines shown in the multiline subagent block"),
}

def _visible(value: Any) -> str:
    """Make whitespace visible in preview text"""
    return str(value).replace(" ", "·") or "∅"


def _value_label(path: str, value: Any) -> str:
    """Format a human-readable setting value"""

    if path in {
        "limits.compact_preview_lines",
        "limits.compact_preview_lines_shell",
        "limits.compact_head_lines",
        "limits.compact_tail_lines",
        "live_stream.reserved_lines",
        "live_stream.min_visible_lines",
        "subagent.prompt_lines",
    }:
        return f"{value} lines"

    if path in {
        "limits.max_width",
        "limits.partial_lang_bypass_threshold",
        "subagent.max_width",
    }:
        if path == "subagent.max_width" and value == 0:
            return "full terminal width"

        return f"{value} characters"

    if path.startswith("paddings.") and isinstance(value, list) and len(value) >= 2:
        return f"{value[0]} lines × {value[1]} characters"

    if path == "live_stream.refresh_per_second":
        return f"{value} frames/s"

    if path == "subagent.max_concurrency":
        return f"{value} subagents"

    if path == "spinner.frames" and isinstance(value, list):
        return f"{len(value)} frames: {' '.join(_visible(value=item) for item in value)}"

    if path == "diff.mode":
        if value == "inline":
            return "inline rows"

        return "before and after columns"

    if isinstance(value, bool):
        if value:
            return "enabled"

        return "disabled"

    if path.startswith("symbols.") or path.startswith("diff_colors."):
        return f"{_visible(value=value)}"

    if path.endswith(".color_role"):
        return f"theme role {value}"

    if isinstance(value, str):
        return _visible(value=value)

    return _short(value=value)


def _display_value(path: str, value: Any) -> str:
    """Apply theme styling to a setting value"""
    label = _value_label(path=path, value=value)

    if path.endswith(".color_role") and value in ROLES:
        return paint(text=label, role=str(value), bold=True)

    return label


def _tool_name(path: str) -> str:
    """Format a configured tool target name"""
    name = path.split(".")[1]

    if name == "_default":
        return "the default tool"

    if name == "_mcp":
        return "any MCP tool"

    return f"tool {name}"


def _effect_text(path: str) -> str:
    """Describe the visible effect of a setting"""

    if path.startswith("tools."):
        field = path.rsplit(".", 1)[-1]
        target = _tool_name(path=path)

        if field == "label":
            return f"Changes the label in the {target} block header"

        if field == "emoji":
            return f"Changes the symbol before the {target} block label"

        roles = ", ".join(ROLES)
        return (
            f"Uses the selected theme role for the {target} header and symbol "
            f"Available roles: {roles}"
        )

    return _INFO.get(
        path,
        ("UI setting", "Changes the corresponding terminal interface element"),
    )[1]


def _setting_name(path: str) -> str:
    """Format a human-readable setting name"""

    if path.startswith("tools."):
        field = path.rsplit(".", 1)[-1]
        names = {"label": "label", "emoji": "symbol", "color_role": "color"}
        return f"{names.get(field, field)} for {_tool_name(path=path)}"

    return _INFO.get(path, (path, ""))[0]


def _parse(raw: str, template: Any) -> Any:
    """Parse edited text according to a setting template"""

    if isinstance(template, bool):
        value = raw.strip().lower()

        if value in {"1", "true", "yes", "on"}:
            return True

        if value in {"0", "false", "no", "off"}:
            return False

        raise ValueError("boolean")

    if isinstance(template, int) and not isinstance(template, bool):
        return int(raw.strip())

    if isinstance(template, float):
        return float(raw.strip())

    if isinstance(template, list):
        parts = [part.strip() for part in raw.split(",")]

        if template and all(
            isinstance(item, int) and not isinstance(item, bool) for item in template
        ):
            return [int(part) for part in parts if part]

        if template and all(isinstance(item, float) for item in template):
            return [float(part) for part in parts if part]

        return [part for part in parts if part or len(parts) == 1]

    return raw


def _diff_preview(path: str = "diff.mode") -> list[str]:
    """Build a diff-setting preview"""
    mode = str(ui.get("diff.mode", "inline"))
    delete = str(ui.get("diff_colors.prefix_delete", "- ")) + "timeout = 30"
    add = str(ui.get("diff_colors.prefix_add", "+ ")) + "timeout = 60"
    separator = str(ui.get("symbols.diff_separator", "  │  "))
    hunk = str(ui.get("symbols.patch_hunk_separator", "︙"))

    if path == "symbols.patch_hunk_separator":
        return [
            paint(text="Patch with two changed hunks", role="warning", bold=True),
            delete,
            f"   {hunk}  ← between hunks",
            add,
        ]

    if path == "symbols.diff_separator":
        return [
            paint(text="Side-by-side columns", role="warning", bold=True),
            f"timeout = 30{separator}timeout = 60",
            "             ↑ column separator",
        ]

    if path == "diff_colors.prefix_delete":
        return [
            paint(text="Deleted row", role="error", bold=True),
            paint(text=delete, role="error"),
            f"{_visible(value=ui.get(path, '- '))} is placed on the left",
        ]

    if path == "diff_colors.prefix_add":
        return [
            paint(text="Added row", role="success", bold=True),
            paint(text=add, role="success"),
            f"{_visible(value=ui.get(path, '+ '))} is placed on the left",
        ]

    if mode == "side_by_side":
        return [
            paint(text="Selected: two columns", role="warning", bold=True),
            paint(text=delete, role="error") + separator + paint(text=add, role="success"),
        ]

    return [
        paint(text="Selected: inline rows", role="warning", bold=True),
        paint(text=delete, role="error"),
        paint(text=add, role="success"),
    ]


def _colored_role_lines(width: int) -> list[str]:
    """Wrap available theme roles into colored lines"""
    lines: list[str] = []
    current = ""
    current_width = 0

    for role in ROLES:
        separator = ""

        if current:
            separator = ", "

        extra_width = len(separator) + len(role)

        if current and current_width + extra_width > max(12, width):
            lines.append(current)
            current = ""
            current_width = 0
            separator = ""
            extra_width = len(role)

        current += separator + paint(text=role, role=role, bold=True)
        current_width += extra_width

    if current:
        lines.append(current)

    return lines


def _effect_lines(path: str, width: int) -> list[str]:
    """Wrap setting effect text for the preview pane"""
    effect = _effect_text(path=path)

    if not path.endswith(".color_role"):
        return textwrap.wrap(effect, width=width, break_long_words=False) or [""]

    description, _separator, _roles = effect.partition(" Available roles:")
    lines = textwrap.wrap(description, width=width, break_long_words=False) or [""]
    lines.append(paint(text="Available roles", role="dim_text", bold=True))
    lines.extend(_colored_role_lines(width=width))
    return lines


def _tool_preview(path: str) -> list[str]:
    """Build a tool-setting preview"""
    parts = path.split(".")
    name = "_default"

    if len(parts) > 1:
        name = parts[1]

    field = parts[-1]
    config = ui.get(f"tools.{name}", {})

    if not isinstance(config, dict):
        config = {}

    label = str(config.get("label", name))
    label = label.replace("{server}", "docs").replace("{tool}", "search")
    icon = str(config.get("emoji", "●"))
    role = str(config.get("color_role", "warning"))
    changed = {
        "label": "block label",
        "emoji": "left symbol",
        "color_role": "theme color",
    }.get(field, field)
    return [
        paint(text=f"{icon} {label}", role=role, bold=True) + f"  ← {changed}",
        f"   {ui.get('symbols.summary_prefix', '⎿  ')}sample result for {name}",
    ]


def _tree_preview(path: str) -> list[str]:
    """Build a tree-symbol preview"""
    branch = str(ui.get("symbols.tree_branch", "├─ "))
    last = str(ui.get("symbols.tree_last", "└─ "))

    if path == "symbols.tree_branch":
        return ["project", f"{branch}src  ← branch with siblings", f"{last}tests"]

    return ["project", f"{branch}src", f"{last}tests  ← last branch"]


def _thinking_preview() -> list[str]:
    """Build a reasoning-symbol preview"""
    symbol = str(ui.get("symbols.thinking_emoji", "⋯"))
    return [
        paint(text=f"{symbol} Reasoning", role="purple") + "  ← reasoning symbol",
        "  Checking affected code…",
    ]


def _subagent_preview(path: str) -> list[str]:
    """Build a subagent-setting preview"""
    header = str(ui.get("subagent.header_emoji", "◉"))
    done = str(ui.get("subagent.done_emoji", "✓"))
    error = str(ui.get("subagent.error_emoji", "×"))
    value = ui.get(path, DEFAULTS["subagent"].get(path.rsplit(".", 1)[-1]))

    if path == "subagent.max_width":
        width = f"{value} characters"

        if value == 0:
            width = "full terminal width"

        return [paint(text=f"{header} Subagent panel", role="magenta", bold=True), f"Width: {width}"]

    if path == "subagent.max_concurrency":
        total = max(20, int(value) + 8)
        return [
            paint(text=f"{header} Batch of {total} tasks", role="magenta", bold=True),
            f"Running: {value} · waiting: {total - int(value)}",
        ]

    if path == "subagent.prompt_lines":
        return [
            paint(text=f"{header} Task — {value} visible lines", role="magenta"),
            "1  Fix settings UI",
            "2  Add precise examples",
            f"… hidden after line {value}",
        ]

    labels = {
        "subagent.header_emoji": f"{header}  ← active subagent header",
        "subagent.done_emoji": f"{done}  ← successful completion",
        "subagent.error_emoji": f"{error}  ← failed completion",
    }
    return [paint(text=labels[path], role="magenta", bold=True), "  Settings UI"]


def _symbols_preview(path: str) -> list[str]:
    """Build a symbol-setting preview"""
    key = path.rsplit(".", 1)[-1]

    if key.startswith("tree_"):
        return _tree_preview(path=path)

    if key in {"diff_separator", "patch_hunk_separator"}:
        return _diff_preview(path=path)

    if key == "summary_prefix":
        return [
            paint(text="Read  src/main.py", role="info", bold=True),
            f"   {ui.get(path, '⎿  ')}42 lines  ← result prefix",
        ]

    if key == "ellipsis":
        return [
            "Full text: 120 characters",
            f"Visible: Full text{ui.get(path, '…')}  ← truncation",
        ]

    if key == "thinking_emoji":
        return _thinking_preview()

    return [
        f"Current value: {_visible(value=ui.get(path, DEFAULTS['symbols'].get(key, '')))}"
    ]


def _limit_preview(path: str) -> list[str]:
    """Build a limit-setting preview"""
    value = ui.get(path, DEFAULTS["limits"][path.rsplit(".", 1)[-1]])
    examples = {
        "limits.max_width": [
            "Terminal: 132 characters",
            f"Panel: min(132, {value}) = {min(132, int(value))} characters",
        ],
        "limits.compact_preview_lines": [
            "Read result: 23 lines",
            f"Compact visible: {value} lines · hidden: {max(0, 23 - int(value))}",
        ],
        "limits.compact_preview_lines_shell": [
            "Shell output: 48 lines",
            f"Compact visible: {value} lines · hidden: {max(0, 48 - int(value))}",
        ],
        "limits.compact_head_lines": [
            "Long compact block: 32 lines",
            f"Leading lines kept: 1–{value}",
        ],
        "limits.compact_tail_lines": [
            "Long compact block: 32 lines",
            f"Trailing lines kept: {max(1, 33 - int(value))}–32",
        ],
        "limits.partial_lang_bypass_threshold": [
            f"{int(value) - 1} characters → highlighting enabled",
            f"{value} characters → highlighting disabled",
        ],
    }
    return examples[path]


def _padding_preview(path: str) -> list[str]:
    """Build a padding-setting preview"""
    vertical, horizontal = ui.get(
        path, DEFAULTS["paddings"][path.rsplit(".", 1)[-1]]
    )
    element = _setting_name(path=path).removeprefix("padding ")
    side = "·" * int(horizontal)
    return [
        paint(text=element.title(), role="accent", bold=True),
        f"Horizontal: {horizontal} characters → |{side}Content{side}|",
        f"Vertical: {vertical} lines above and {vertical} below",
    ]


def _spinner_preview() -> list[str]:
    """Build a spinner-setting preview"""
    frames = ui.get("spinner.frames", DEFAULTS["spinner"]["frames"])
    return [
        "Response-waiting frames",
        " → ".join(_visible(value=frame) for frame in frames),
    ]


def _live_preview(path: str) -> list[str]:
    """Build a live-stream-setting preview"""
    value = ui.get(path, DEFAULTS["live_stream"][path.rsplit(".", 1)[-1]])

    if path == "live_stream.refresh_per_second":
        return [
            f"1 response second → {value} redraws",
            f"Frame interval: {1 / max(1, int(value)):.3f} seconds",
        ]

    if path == "live_stream.reserved_lines":
        return [
            "Terminal: 40 lines",
            f"Reserved areas: {value} lines",
            f"Active response: {max(0, 40 - int(value))} lines",
        ]

    if path == "live_stream.min_visible_lines":
        return [
            "Seven lines remain after reserved areas",
            f"Live receives at least {value} lines",
        ]

    state = "with standard framing and padding"

    if value:
        state = "without extra framing or padding"

    return [paint(text="Active response", role="accent", bold=True), f"Current: {state}"]


def _preview_lines(path: str) -> list[str]:
    """Dispatch to the preview builder for a setting"""
    group = path.split(".", 1)[0]

    if group == "limits":
        return _limit_preview(path=path)

    if group == "paddings":
        return _padding_preview(path=path)

    if group == "symbols":
        return _symbols_preview(path=path)

    if group == "spinner":
        return _spinner_preview()

    if group in {"diff", "diff_colors"}:
        return _diff_preview(path=path)

    if group == "tools":
        return _tool_preview(path=path)

    if group == "live_stream":
        return _live_preview(path=path)

    if group == "subagent":
        return _subagent_preview(path=path)

    return [f"Example for {path}"]


class UISettingsOverlay(Overlay):
    """Present searchable settings and a live preview"""

    wants_text = True

    def __init__(
        self, current: int = 0, *, group: UIGroup | str | None = None
    ) -> None:
        """Initialize the settings overlay for one UI group"""
        super().__init__()
        self.group = _resolve_group(group=group)
        self.all_settings = _settings(group=self.group)
        self.settings = list(self.all_settings)
        self.selected = max(0, min(current, len(self.settings) - 1))
        self.query = ""
        self.notice = ""

    def _haystack(self, path: str, default: Any) -> str:
        """Build searchable text for one setting"""
        current = ui.get(path, default)
        values = (
            path,
            path.replace("_", " ").replace(".", " "),
            _setting_name(path=path),
            _effect_text(path=path),
            _value_label(path=path, value=current),
            _short(value=current),
        )
        return " ".join(str(value) for value in values).casefold()

    def on_text_changed(self, text: str) -> None:
        """Filter visible settings using the current search text"""
        self.query = text
        tokens = text.casefold().split()
        self.settings = [
            (path, default)
            for path, default in self.all_settings
            if all(token in self._haystack(path=path, default=default) for token in tokens)
        ]
        self.selected = 0
        self.notice = ""

    def _value(self, index: int | None = None) -> Any:
        """Return the current value for one visible setting"""
        pos = self.selected

        if index is not None:
            pos = index

        if not (0 <= pos < len(self.settings)):
            return None

        path, default = self.settings[pos]
        return ui.get(path, default)

    def _list_lines(self, width: int, budget: int) -> list[str]:
        """Render the visible settings list"""
        start, end, above, below = scroll_window(
            total=len(self.settings), selected=self.selected, budget=max(1, budget)
        )
        lines: list[str] = []

        if above:
            lines.append(more_note(n=above, up=True, indent=2))

        for index in range(start, end):
            path, _default = self.settings[index]
            lines.append(
                row(
                    label=path,
                    hint=_display_value(path=path, value=self._value(index=index)),
                    selected=index == self.selected,
                    width=width,
                )
            )

        if below:
            lines.append(more_note(n=below, up=False, indent=2))

        return lines

    def _preview(self, width: int, *, compact: bool = False) -> list[str]:
        """Render the live preview for the selected setting"""

        if not self.settings:
            return [
                paint(text=_(key="common.no_data"), role="dim_text", bold=True),
                DIM + _(key="display.ui_no_results_hint") + RESET,
            ]

        path, _default = self.settings[self.selected]
        wrap_width = max(18, width - 1)
        effect = _effect_lines(path=path, width=wrap_width)
        example = [clip(s=line, width=width) for line in _preview_lines(path=path)]

        if compact:
            lines = [
                paint(text=_setting_name(path=path).capitalize(), role="accent", bold=True),
                *(DIM + line + RESET for line in effect[:2]),
                paint(text=_(key="display.ui_current") + ":", role="dim_text", bold=True)
                + " "
                + _display_value(path=path, value=self._value()),
                paint(text=_(key="display.ui_example"), role="dim_text", bold=True),
                *example[:2],
            ]
        else:
            lines = [
                paint(text=_setting_name(path=path).capitalize(), role="accent", bold=True),
                paint(text=_(key="display.ui_preview"), role="dim_text", bold=True),
                *(DIM + line + RESET for line in effect),
                "",
                paint(text=_(key="display.ui_current"), role="dim_text", bold=True),
                _display_value(path=path, value=self._value()),
                "",
                paint(text=_(key="display.ui_example"), role="dim_text", bold=True),
                *example,
            ]

        if self.notice:
            lines.append(paint(text=self.notice, role="success"))

        return lines

    def render(self, width: int) -> str:
        """Render the settings list and preview panes"""
        budget = 16

        if self.shell is not None:
            budget = max(6, self.shell.overlay_budget())

        title_text = _(key="display.ui_customization")

        if self.group is not None:
            title_text += f" · {self.group.label}"

        title = paint(text=title_text, role="accent", bold=True)
        search_width = max(38, min(62, int(width * 0.58)))

        if width < 78:
            search_width = width

        search = input_line(
            value=self.query,
            width=search_width,
            placeholder=_(key="display.ui_search_placeholder"),
            icon="⌕",
        )

        if width < 78:
            preview = self._preview(width=width, compact=True)
            list_budget = max(1, budget - len(preview) - 4)
            return "\n".join(
                [
                    title,
                    search,
                    *self._list_lines(width=width, budget=list_budget),
                    "",
                    *preview,
                ]
            )

        left_width = max(38, min(62, int(width * 0.58)))
        right_width = max(20, width - left_width - 4)
        left = [title, search, *self._list_lines(width=left_width, budget=budget - 2)]
        right = self._preview(width=right_width)
        rows = max(len(left), len(right))
        output: list[str] = []

        for index in range(rows):
            lhs = ""
            rhs = ""

            if index < len(left):
                lhs = left[index]

            if index < len(right):
                rhs = right[index]

            output.append(pad(s=lhs, width=left_width) + "   " + rhs)

        return "\n".join(output)

    def hint(self) -> str:
        """Render keyboard hints for the settings overlay"""
        return key_hints(
            (_(key="display.ui_type"), _(key="display.ui_search")),
            ("↑↓", _(key="settings.choose")),
            ("Enter", _(key="display.ui_edit")),
            ("F5", _(key="display.ui_reset_one")),
            ("Esc", _(key="common.cancel")),
        )

    def version(self):
        """Return state used to invalidate overlay rendering"""
        return self.selected, len(self.settings), self.query, repr(self._value()), self.notice

    def handle_key(self, key: str, event) -> bool:
        """Handle search, navigation, editing, and reset keys"""
        del event
        total = len(self.settings)
        self.notice = ""

        if key in ("up", "k") and total:
            self.selected = (self.selected - 1) % total
        elif key in ("down", "j") and total:
            self.selected = (self.selected + 1) % total
        elif key == "pageup":
            self.selected = max(0, self.selected - 8)
        elif key == "pagedown":
            self.selected = min(total - 1, self.selected + 8)
        elif key == "home":
            self.selected = 0
        elif key == "end" and total:
            self.selected = total - 1
        elif key == "enter" and total:
            self.finish(self.all_settings.index(self.settings[self.selected]))
        elif key in ("r", "R", "f5") and total:
            path, _default = self.settings[self.selected]
            ui.reset(path)
            self.notice = _(key="display.ui_reset_done")
        elif key == "escape" and self.query:
            if self.shell is not None and hasattr(self.shell, "overlay_buffer"):
                self.text = ""
            else:
                self.on_text_changed(text="")
        elif key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key in (
            "backspace",
            "delete",
            "c-delete",
            "c-w",
            "c-u",
            "c-k",
            "left",
            "right",
            "home",
            "end",
            "c-left",
            "c-right",
            "c-a",
            "c-e",
        ):
            return self.edit_text_key(key)

        return True


async def _edit(path: str, default: Any) -> None:
    """Edit one UI setting"""
    current = ui.get(path, default)

    if path.endswith(".color_role"):
        current_role = 0

        if current in ROLES:
            current_role = ROLES.index(current)

        raw_choice = await card_menu(
            items=[
                {
                    "label": f"{role} — {ROLE_LABELS.get(role, role)}",
                    "active": current == role,
                    "role": role,
                }
                for role in ROLES
            ],
            title=_(key="display.ui_color_role"),
            current=current_role,
        )

        if isinstance(raw_choice, int) and raw_choice < len(ROLES):
            ui.set(path, ROLES[raw_choice])

        return

    if path == "diff.mode":
        modes = ["inline", "side_by_side"]
        raw_choice = await card_menu(
            items=[
                {"label": _(key="display.diff_inline"), "active": current == "inline"},
                {
                    "label": _(key="display.diff_side_by_side"),
                    "active": current == "side_by_side",
                },
            ],
            title=_(key="display.patch_diff"),
        )

        if isinstance(raw_choice, int) and raw_choice < 2:
            ui.set(path, modes[raw_choice])

        return

    if isinstance(default, bool):
        ui.set(path, not bool(current))
        return

    shown = str(current)

    if isinstance(current, list):
        shown = ", ".join(str(item) for item in current)

    raw = await overlays.ask_text(f"{path}:", default=shown)

    if raw is None:
        return

    try:
        ui.set(path, _parse(raw=raw, template=default))
    except (TypeError, ValueError):
        return


async def ui_customization_interactive(initial_group: str | None = None) -> None:
    """Run the UI customization workflow"""
    groups = _groups()
    shell = get_shell()
    group_current = 0
    direct_group = None

    if initial_group:
        direct_group = _resolve_group(group=initial_group)

    while True:
        search_group = _search_group()

        if direct_group is not None:
            group = direct_group
            direct_group = None
        else:
            raw_group_choice = await card_menu(
                items=[
                    {
                        "label": search_group.label,
                        "hint": f"- {search_group.hint}",
                        "action": True,
                    }
                ]
                + [
                    {
                        "label": group.label,
                        "hint": f"- {len(_settings(group=group))} · {group.hint}",
                    }
                    for group in groups
                ],
                title=_(key="display.ui_customization"),
                current=group_current,
            )

            if not isinstance(raw_group_choice, int):
                return

            group_current = raw_group_choice
            group = groups[raw_group_choice - 1]

            if raw_group_choice == 0:
                group = search_group

        settings = _settings(group=group)
        current = 0

        while True:
            overlay_choice = await shell.run_overlay(
                overlay=UISettingsOverlay(current=current, group=group)
            )

            if not isinstance(overlay_choice, int):
                break

            choice = overlay_choice

            current = choice
            path, default = settings[choice]
            await _edit(path=path, default=default)
