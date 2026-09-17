"""Render interactive lower-zone overlays and shared terminal widget primitives

Constants:
    INDENT - Sets the default horizontal inset for borderless overlay rows
    _ANSI_RE - Matches ANSI control sequences ignored when measuring visible text

Classes:
    SelectOverlay - Presents a navigable list of selectable items
        __init__ - Initializes selectable items and navigation state
        _is_skipped - Reports whether an item cannot receive selection focus
        _page_step - Moves selection by one bounded page step
        _jump_to_edge - Moves selection to the first or last selectable item
        _step - Moves selection cyclically while skipping nonselectable items
        _columns - Computes stable label and hint column widths
        render - Renders the visible selection rows
        hint - Returns navigation hints for the selection overlay
        version - Returns state used by the shell render cache
        handle_key - Handles selection navigation and confirmation keys
    PanelOverlay - Adapts callback-rendered panels to the overlay contract
        __init__ - Initializes panel callbacks and navigation state
        version - Returns state used by the shell render cache
        render - Renders the external panel callback
        hint - Returns the external panel hint text
        _dispatch_custom - Dispatches one key to the external panel handler
        handle_key - Handles panel navigation and custom input
        on_text_changed - Resets selection after panel text input changes
    TextOverlay - Presents single-line text input inside the lower zone
        __init__ - Initializes text input configuration and validation state
        render - Renders the text input and validation feedback
        hint - Returns localized text-input hints
        version - Returns state used by the shell render cache
        on_text_changed - Clears validation feedback after text changes
        handle_key - Handles text editing, submission, and cancellation

Functions:
    fg - Converts a hex color to an ANSI foreground sequence
    bg - Converts a hex color to an ANSI background sequence
    role_fg - Returns a foreground sequence for a semantic theme role
    role_bg - Returns a background sequence for a semantic theme role
    paint - Wraps text in semantic ANSI styling
    strip_ansi - Removes ANSI control sequences from text
    cell_width - Returns visible terminal cell width for text
    pad - Pads text to a requested visible width
    clip - Clips text to a requested visible width from the right
    _clip_left - Clips text to a requested visible width from the left
    _text_around_cursor - Returns visible text around a single-line cursor
    is_divider - Reports whether a label consists only of divider glyphs
    strip_rules - Removes standalone divider rows from rendered panel text
    spacer - Returns an empty row separator
    section - Renders a subdued section heading
    two_column - Renders left and right content on one row
    _join_lr - Joins left and right text within an optional width
    key_hints - Formats key and action hint pairs
    input_line - Renders a themed single-line input surface
    more_note - Renders a hidden-row count above or below a scroll window
    scroll_window - Computes visible list bounds under a row budget
    row - Renders one borderless selectable row
    _nav_hint - Formats optional backward and forward navigation hints
    _budget - Returns rows available to overlay content
    title_lines - Renders overlay title lines
    select_menu - Runs a selection overlay or direct terminal fallback
    refresh_active_panel - Invalidates an active callback-rendered panel
    panel_menu - Runs a callback-rendered panel or direct terminal fallback
    ask_text - Runs text input through an overlay or direct terminal fallback
    confirm - Runs a yes-or-no confirmation overlay
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable

from rich.console import Console
from wcwidth import clip as clip_cells
from wcwidth import width as terminal_width

from config.constants import BOLD, DIM, RESET
from config.i18n import t as tr
from config.themes import ansi_24bit, t
from ui.overlay import Overlay
from ui.shell import get_shell
from ui.text_layout import terminal_program

INDENT = 2

# Matches ANSI control sequences with numeric parameters and a final command letter
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def fg(hex_color: str) -> str:
    """Convert a hex color to an ANSI foreground sequence"""
    h = hex_color.lstrip("#")

    if len(h) != 6:
        raise ValueError(f"invalid RGB hex color: {hex_color}")

    return f"\x1b[38;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}m"


def bg(hex_color: str) -> str:
    """Convert a hex color to an ANSI background sequence"""
    h = hex_color.lstrip("#")

    if len(h) != 6:
        raise ValueError(f"invalid RGB hex color: {hex_color}")

    return f"\x1b[48;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}m"


def role_fg(role: str) -> str:
    """Return a foreground sequence for a semantic theme role"""
    return fg(hex_color=t(role=role))


def role_bg(role: str) -> str:
    """Return a background sequence for a semantic theme role"""
    return bg(hex_color=t(role=role))


def paint(text: str, role: str = "", *, bold: bool = False, dim: bool = False) -> str:
    """Wrap text in semantic ANSI styling"""
    if not text:
        return ""

    prefix = ""

    if bold:
        prefix += BOLD

    if dim:
        prefix += DIM

    if role:
        prefix += role_fg(role=role)

    if prefix:
        return f"{prefix}{text}{RESET}"

    return text


def strip_ansi(s: str) -> str:
    """Remove ANSI control sequences from text"""
    return _ANSI_RE.sub("", s)


def cell_width(s: str) -> int:
    """Return visible terminal cell width for text"""
    return terminal_width(s, term_program=terminal_program())


def pad(s: str, width: int, align: str = "left") -> str:
    """Pad text to a requested visible width"""
    gap = width - cell_width(s=s)

    if gap <= 0:
        return s

    if align == "right":
        return " " * gap + s

    if align == "center":
        left = gap // 2
        return " " * left + s + " " * (gap - left)

    return s + " " * gap


def clip(s: str, width: int, tail: str = "…") -> str:
    """Clip text to a requested visible width from the right"""
    if width <= 0:
        return ""

    if cell_width(s=s) <= width:
        return s

    tail_width = cell_width(s=tail)

    if tail_width > width:
        return ""

    return (
        clip_cells(
            s,
            0,
            width - tail_width,
            term_program=terminal_program(),
        )
        + tail
        + RESET
    )


def _clip_left(s: str, width: int, head: str = "…") -> str:
    """Clip text to a requested visible width from the left"""
    if width <= 0:
        return ""

    if cell_width(s=s) <= width:
        return s

    head_width = cell_width(s=head)

    if head_width > width:
        return ""

    start = cell_width(s=s) - (width - head_width)
    return head + clip_cells(
        s,
        start,
        cell_width(s=s),
        term_program=terminal_program(),
    )


def _text_around_cursor(text: str, cursor: int, width: int) -> tuple[str, str]:
    """Return visible text around a single-line cursor"""
    content_width = max(0, width - 1)
    before, after = text[:cursor], text[cursor:]

    if cell_width(s=before) + cell_width(s=after) <= content_width:
        return before, after

    after_width = min(cell_width(s=after), max(2, content_width // 3))
    before_width = content_width - after_width
    before_cells = cell_width(s=before)
    after_cells = cell_width(s=after)

    if before_cells < before_width:
        after_width += before_width - before_cells
        before_width = before_cells
    elif after_cells < after_width:
        before_width += after_width - after_cells
        after_width = after_cells

    return (
        _clip_left(s=before, width=before_width),
        clip(s=after, width=after_width),
    )


def is_divider(label: str) -> bool:
    """Report whether a label consists only of divider glyphs"""
    plain = strip_ansi(s=label).strip()
    return bool(plain) and all(
        ch in "─━═╌╍┄┅┈┉—–-_=│┃║╎╏┆┇┊┋┌┐└┘├┤┬┴┼╭╮╰╯╔╗╚╝╠╣╦╩╬▁▔" or ch.isspace()
        for ch in plain
    )


def strip_rules(text: str) -> str:
    """Remove standalone divider rows from rendered panel text"""
    return "\n".join(line for line in text.split("\n") if not is_divider(label=line))


def spacer() -> str:
    """Return an empty row separator"""
    return ""


def section(title: str, *, right: str = "", width: int = 0, indent: int = INDENT) -> str:
    """Render a subdued section heading"""
    left = " " * indent + DIM + title + RESET

    if not right:
        return left

    return _join_lr(left=left, right=DIM + right + RESET, width=width)


def two_column(left: str, right: str, *, width: int = 0, indent: int = INDENT) -> str:
    """Render left and right content on one row"""
    return _join_lr(left=" " * indent + left, right=right, width=width)


def _join_lr(left: str, right: str, width: int) -> str:
    """Join left and right text within an optional width"""
    if not right:
        return left

    if width <= 0:
        return f"{left}  {right}"

    gap = width - 1 - cell_width(s=left) - cell_width(s=right)

    if gap >= 2:
        return left + " " * gap + right

    return f"{left}  {right}"


def key_hints(*pairs: tuple[str, str]) -> str:
    """Format key and action hint pairs"""
    return " · ".join(f"{k} {v}".strip() for k, v in pairs if k or v)


def input_line(
    value: str,
    width: int,
    *,
    placeholder: str = "",
    cursor: int | None = None,
    icon: str = "⌕",
    indent: int = INDENT,
    password: bool = False,
    focused: bool = True,
) -> str:
    """Render a themed single-line input surface"""
    if password:
        shown = "•" * len(value)
    else:
        shown = value

    if cursor is None:
        cursor = len(shown)
    else:
        cursor = max(0, min(cursor, len(shown)))

    field_width = max(8, width - indent - 1)
    prefix = f"▎ {icon} "
    text_width = max(1, field_width - cell_width(s=prefix) - 1)
    surface = bg(hex_color=t(role="bg_code"))

    def styled(text: str, role: str = "", *, bold: bool = False, dim: bool = False) -> str:
        """Apply input-surface styling to one text fragment"""
        sgr = surface

        if bold:
            sgr += BOLD

        if dim:
            sgr += DIM

        if role:
            sgr += role_fg(role=role)

        return sgr + text + RESET + surface

    if shown and focused:
        before, after = _text_around_cursor(text=shown, cursor=cursor, width=text_width)
        body = styled(text=before, role="fg_primary") + styled(text="▌", role="accent")
        body += styled(text=after, role="fg_primary")
        visible_body = cell_width(s=before) + 1 + cell_width(s=after)
    elif shown:
        body = styled(text=clip(s=shown, width=text_width), role="fg_primary")
        visible_body = cell_width(s=strip_ansi(s=body))
    else:
        if placeholder:
            hint = clip(s=placeholder, width=max(0, text_width - 2))
        else:
            hint = ""

        if focused:
            prefix_cursor = "▌"
            cursor_role = "accent"
        else:
            prefix_cursor = " "
            cursor_role = "dim_alt"

        if hint:
            suffix = " " + hint
        else:
            suffix = ""

        body = styled(text=prefix_cursor, role=cursor_role)
        body += styled(text=suffix, role="dim_alt", dim=True)
        visible_body = 1 + cell_width(s=suffix)

    used = cell_width(s=prefix) + visible_body
    fill = " " * max(0, field_width - used)

    if focused:
        marker_role = "accent"
    else:
        marker_role = "dim_alt"

    return (
        " " * indent
        + surface
        + styled(text="▎", role=marker_role, bold=focused)
        + styled(text=f" {icon} ", role="dim_alt")
        + body
        + surface
        + fill
        + RESET
    )


def more_note(n: int, *, up: bool = True, indent: int = 4) -> str:
    """Render a hidden-row count above or below a scroll window"""
    if n <= 0:
        return ""

    if up:
        arrow = "↑"
    else:
        arrow = "↓"

    return f"{' ' * indent}{DIM}{arrow} {tr(key='shell.more_lines', n=n)}{RESET}"


def scroll_window(total: int, selected: int, budget: int) -> tuple[int, int, int, int]:
    """Compute visible list bounds under a row budget"""
    if total <= 0 or budget <= 0:
        return 0, 0, 0, 0

    if total <= budget:
        return 0, total, 0, 0

    span = max(1, budget - 1)
    start = max(0, min(selected - span // 2, total - span))

    if start > 0 and start + span < total and budget > 2:
        span = max(1, budget - 2)
        start = max(0, min(selected - span // 2, total - span))

    end = min(total, start + span)
    return start, end, start, total - end


def row(
    label: str,
    hint: str = "",
    *,
    selected: bool = False,
    width: int = 0,
    role: str = "",
    mark: str = "",
    mark_role: str = "",
    badge: str = "",
    right: str = "",
    right_role: str = "",
    label_width: int = 0,
    hint_width: int = 0,
    dim_label: bool = False,
    indent: int = INDENT,
    gap: int = 2,
) -> str:
    """Render one borderless selectable row"""
    if selected:
        sel_bg = bg(hex_color=t(role="bg_select"))
        lead = " " * indent + "❯ "
        lead_role = "accent"
    else:
        sel_bg = ""
        lead = " " * indent + "  "
        lead_role = ""

    parts: list[tuple[str, str, bool, bool]] = []
    parts.append((lead, lead_role, True, False))
    used = cell_width(s=lead)

    if mark:
        parts.append((mark + " ", mark_role, False, not mark_role))
        used += cell_width(s=mark) + 1

    if label_width:
        body = pad(s=label, width=label_width)
    else:
        body = label

    if width:
        room = width - 1 - used
    else:
        room = 0

    if width and cell_width(s=body) > room:
        body = clip(s=body, width=max(4, room))

    parts.append((body, role, False, dim_label))
    used += cell_width(s=body)

    if hint_width:
        hint_cell = pad(s=hint, width=hint_width)
    else:
        hint_cell = hint

    for extra, extra_role, extra_dim in ((badge, "", False), (hint_cell, "", True)):
        if not extra:
            continue

        text = " " * gap + extra

        if width:
            right_reserve = 0

            if right:
                right_reserve = cell_width(s=right) + gap

            free = width - 1 - used - right_reserve

            if free <= gap:
                continue

            text = clip(s=text, width=free)

        parts.append((text, extra_role, False, extra_dim))
        used += cell_width(s=text)

    if right and (not width or used + gap + cell_width(s=right) <= width - 1):
        parts.append((" " * gap + right, right_role, False, False))
        used += gap + cell_width(s=right)

    if selected and width and used < width - 1:
        parts.append((" " * (width - 1 - used), "", False, False))

    out: list[str] = []

    for text, part_role, bold, dim in parts:
        if not text:
            continue

        sgr = RESET + sel_bg

        if bold or (selected and not dim):
            sgr += BOLD

        if dim and not selected:
            sgr += DIM

        if part_role:
            sgr += role_fg(role=part_role)
        elif selected:
            sgr += f"\x1b[{ansi_24bit(color=t(role='fg_primary'))}m"

        if sel_bg and "\x1b[" in text:
            # Matches ANSI reset sequences embedded inside pre-styled row fragments
            text = re.sub(r"\x1b\[0?m", RESET + sel_bg, text)

        out.append(sgr + text)

    return "".join(out) + RESET


def _nav_hint(allow_back: bool, allow_forward: bool) -> str:
    """Format optional backward and forward navigation hints"""
    if allow_back and allow_forward:
        return " · ←→ steps"

    if allow_back:
        return " · ← step"

    if allow_forward:
        return " · → step"

    return ""


def _budget(shell, reserve: int = 0, fallback: int = 12) -> int:
    """Return rows available to overlay content"""
    if shell is None:
        total = fallback
    else:
        total = shell.overlay_budget()

    return max(1, total - reserve)


def title_lines(title: str, width: int = 0) -> list[str]:
    """Render overlay title lines"""
    if not title:
        return []

    out: list[str] = []

    for line in title.split("\n"):
        if not line.strip():
            out.append("")
        elif "\x1b" in line:
            out.append(f"  {line}")
        else:
            if width:
                shown = clip(s=line, width=width - 3)
            else:
                shown = line

            out.append("  " + paint(text=shown, role="accent", bold=True))

    return out


class SelectOverlay(Overlay):
    """Present a navigable list of selectable items"""

    def __init__(
        self,
        items: list[dict],
        current: int = 0,
        title: str = "",
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> None:
        """Initialize selectable items and navigation state"""
        super().__init__()
        self.items = items

        if items:
            self.selected = max(0, min(current, len(items) - 1))
        else:
            self.selected = 0

        self.title = title
        self.allow_back = allow_back
        self.allow_forward = allow_forward
        self._col_cache: tuple[tuple[int, int], tuple[int, int]] | None = None

        if self._is_skipped(idx=self.selected):
            self._step(delta=1)

    def _is_skipped(self, idx: int) -> bool:
        """Report whether an item cannot receive selection focus"""
        if not (0 <= idx < len(self.items)):
            return False

        item = self.items[idx]
        return (
            bool(item.get("separator"))
            or bool(item.get("skip"))
            or is_divider(label=str(item.get("label", "")))
        )

    def _page_step(self, pages: int) -> None:
        """Move selection by one bounded page step"""
        total = len(self.items)
        target = max(0, min(total - 1, self.selected + pages))

        if target != self.selected and not self._is_skipped(idx=target):
            self.selected = target
            return

        if pages > 0:
            direction = 1
        else:
            direction = -1

        for _ in range(total):
            nxt = target + direction

            if not 0 <= nxt < total:
                return

            if not self._is_skipped(idx=nxt):
                self.selected = nxt
                return

            target = nxt

    def _jump_to_edge(self, direction: int) -> None:
        """Move selection to the first or last selectable item"""
        total = len(self.items)

        if direction < 0:
            idx = 0
        else:
            idx = total - 1

        while 0 <= idx < total and self._is_skipped(idx=idx):
            idx += direction

        if 0 <= idx < total:
            self.selected = idx

    def _step(self, delta: int) -> None:
        """Move selection cyclically while skipping nonselectable items"""
        total = len(self.items)
        idx = self.selected

        for _ in range(total):
            idx = (idx + delta) % total

            if not self._is_skipped(idx=idx):
                self.selected = idx
                return

    def _columns(self, width: int) -> tuple[int, int]:
        """Compute stable label and hint column widths"""
        key = (width, len(self.items))

        if self._col_cache is not None and self._col_cache[0] == key:
            return self._col_cache[1]

        labels, hints = [0], [0]

        for i, item in enumerate(self.items):
            if self._is_skipped(idx=i):
                continue

            labels.append(cell_width(s=str(item.get("label", ""))))
            hints.append(cell_width(s=str(item.get("hint", ""))))

        label_w = min(max(labels), max(12, int(width * 0.45)))
        hint_w = 0

        if any(item.get("active") for item in self.items):
            hint_w = min(max(hints), max(0, width - label_w - 16))

        self._col_cache = (key, (label_w, hint_w))
        return label_w, hint_w

    def render(self, width: int) -> str:
        """Render the visible selection rows"""
        head = title_lines(title=self.title, width=width)

        if head:
            head.append(spacer())

        budget = _budget(shell=self.shell, reserve=len(head))
        start, end, above, below = scroll_window(
            total=len(self.items),
            selected=self.selected,
            budget=budget,
        )
        label_w, hint_w = self._columns(width=width)
        marked = any(item.get("mark") for item in self.items)
        lines = list(head)

        if above:
            lines.append(more_note(n=above, up=True))

        for i in range(start, end):
            item = self.items[i]

            if self._is_skipped(idx=i):
                lines.append(spacer())
                continue

            mark = str(item.get("mark", ""))

            if not mark and marked:
                mark = " "

            if item.get("active", False):
                right = "◄"
            else:
                right = ""

            lines.append(
                row(
                    label=str(item.get("label", "")),
                    hint=str(item.get("hint", "")),
                    selected=(i == self.selected),
                    width=width,
                    role=str(item.get("role", "")),
                    mark=mark,
                    mark_role=str(item.get("mark_role", "")),
                    badge=str(item.get("badge", "")),
                    right=right,
                    right_role="success",
                    label_width=label_w,
                    hint_width=hint_w,
                )
            )

        if below:
            lines.append(more_note(n=below, up=False))

        return "\n".join(lines)

    def hint(self) -> str:
        """Return navigation hints for the selection overlay"""
        return (
            f"↑↓ select · enter confirm{_nav_hint(allow_back=self.allow_back, allow_forward=self.allow_forward)}"
            " · pgup/pgdn page · home/end edges · esc cancel"
        )

    def version(self) -> tuple[int, int]:
        """Return state used by the shell render cache"""
        return (self.selected, len(self.items))

    def handle_key(self, key: str, event) -> bool:
        """Handle selection navigation and confirmation keys"""
        total = len(self.items)

        if total == 0:
            if key in ("escape", "c-c", "enter"):
                self.finish(None)

            return True

        if key in ("up", "k"):
            self._step(delta=-1)
        elif key in ("down", "j"):
            self._step(delta=1)
        elif key == "home":
            self._jump_to_edge(direction=-1)
        elif key == "end":
            self._jump_to_edge(direction=1)
        elif key == "pageup":
            self._page_step(pages=-5)
        elif key == "pagedown":
            self._page_step(pages=5)
        elif key == "enter":
            self.finish(self.selected)
        elif key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key == "left" and self.allow_back:
            self.finish(-(self.selected + 2))
        elif key == "right" and self.allow_forward:
            self.finish(self.selected)
        elif len(key) == 1 and key.isdigit():
            n = int(key)

            if 1 <= n <= total and not self._is_skipped(idx=n - 1):
                self.finish(n - 1)

        return True


class PanelOverlay(Overlay):
    """Adapt callback-rendered panels to the overlay contract"""

    def __init__(
        self,
        render_fn: Callable[[int], str],
        hint_text: str,
        total: int,
        initial_selected: int = 0,
        on_key: Callable[[str, int], tuple[bool, int, int] | None] | None = None,
        text_input: bool = False,
        allow_back: bool = False,
        allow_forward: bool = False,
    ) -> None:
        """Initialize panel callbacks and navigation state"""
        super().__init__()
        self.render_fn = render_fn
        self.hint_text = hint_text
        self.total = total
        self.selected = initial_selected
        self.on_key = on_key
        self.wants_text = text_input
        self.allow_back = allow_back
        self.allow_forward = allow_forward
        self._revision = 0

    def version(self) -> tuple[int, int, str, int]:
        """Return state used by the shell render cache"""
        return (self.selected, self.total, self.text, self._revision)

    def render(self, width: int) -> str:
        """Render the external panel callback"""
        return strip_rules(text=self.render_fn(self.selected))

    def hint(self) -> str:
        """Return the external panel hint text"""
        return self.hint_text + _nav_hint(
            allow_back=self.allow_back,
            allow_forward=self.allow_forward,
        )

    def _dispatch_custom(self, key: str) -> bool:
        """Dispatch one key to the external panel handler"""
        if self.on_key is None:
            return False

        res = self.on_key(key, self.selected)

        if res is None:
            return True

        handled, sel, total = res
        self._revision += 1

        if not handled:
            self.finish(None)
            return True

        self.selected, self.total = sel, total
        return True

    def handle_key(self, key: str, event) -> bool:
        """Handle panel navigation and custom input"""
        if key == "up":
            if self.total > 0:
                self.selected = (self.selected - 1) % self.total

            return True

        if key == "down":
            if self.total > 0:
                self.selected = (self.selected + 1) % self.total

            return True

        if key == "home" and self.total > 0:
            self.selected = 0
            return True

        if key == "end" and self.total > 0:
            self.selected = self.total - 1
            return True

        if key == "pageup" and self.total > 0:
            self.selected = max(0, self.selected - 5)
            return True

        if key == "pagedown" and self.total > 0:
            self.selected = min(self.total - 1, self.selected + 5)
            return True

        if key == "enter":
            if self.total > 0:
                self.finish(self.selected)

            return True

        if key == "c-c":
            self.finish(None)
            return True

        if key == "left" and self.allow_back:
            self.finish(-(self.selected + 2))
            return True

        if key == "right" and self.allow_forward:
            self.finish(self.selected)
            return True

        if self.on_key is not None:
            return self._dispatch_custom(key=key)

        if key == "escape":
            self.finish(None)
            return True

        if self.wants_text:
            if self.edit_text_key(key):
                return True

            if len(key) == 1 and key.isprintable():
                self.shell.overlay_buffer.insert_text(key)

            return True

        return True

    def on_text_changed(self, text: str) -> None:
        """Reset selection after panel text input changes"""
        self.selected = 0
        self._revision += 1


class TextOverlay(Overlay):
    """Present single-line text input inside the lower zone"""

    wants_text = True

    def __init__(
        self,
        label: str,
        default: str = "",
        password: bool = False,
        validate: Callable[[str], str | None] | None = None,
    ) -> None:
        """Initialize text input configuration and validation state"""
        super().__init__()
        self.label = label
        self.default = default
        self.password = password
        self.validate = validate
        self.error: str | None = None

    def render(self, width: int) -> str:
        """Render the text input and validation feedback"""
        if self.shell is None:
            raise RuntimeError("text overlay is not attached to a shell")

        cursor = self.shell.overlay_buffer.cursor_position
        out = [
            *title_lines(title=self.label, width=width),
            input_line(
                value=self.text,
                width=width,
                cursor=cursor,
                icon="❯",
                password=self.password,
            ),
        ]

        if self.default and not self.text:
            out.append(f"    {DIM}{tr(key='menu.default_hint', value=self.default)}{RESET}")

        if self.error:
            out.append("    " + paint(text=f"✗ {self.error}", role="error"))

        return "\n".join(out)

    def hint(self) -> str:
        """Return localized text-input hints"""
        return tr(key="menu.hint_input")

    def version(self) -> tuple[str, int, str | None, str, bool]:
        """Return state used by the shell render cache"""
        if self.shell is None:
            raise RuntimeError("text overlay is not attached to a shell")

        cursor = self.shell.overlay_buffer.cursor_position
        return (self.text, cursor, self.error, self.default, self.password)

    def on_text_changed(self, text: str) -> None:
        """Clear validation feedback after text changes"""
        self.error = None

    def handle_key(self, key: str, event) -> bool:
        """Handle text editing, submission, and cancellation"""
        if key == "enter":
            value = self.text.strip() or self.default

            if self.validate is not None:
                err = self.validate(value)

                if err:
                    self.error = err
                    return True

            self.finish(value)
            return True

        if key in ("escape", "c-c"):
            self.finish(None)
            return True

        if self.edit_text_key(key):
            self.error = None
            return True

        if len(key) == 1 and key.isprintable():
            self.shell.overlay_buffer.insert_text(key)
            self.error = None
            return True

        return True


async def select_menu(
    items: list[dict],
    current: int = 0,
    title: str = "",
    allow_back: bool = False,
    allow_forward: bool = False,
) -> int | None:
    """Run a selection overlay or direct terminal fallback"""
    if not items:
        return None

    shell = get_shell()

    if shell is None:
        from ui.menu import select_menu as legacy

        return legacy(
            items=items,
            current=current,
            title=title,
            allow_back=allow_back,
            allow_forward=allow_forward,
        )

    overlay = SelectOverlay(
        items=items,
        current=current,
        title=title,
        allow_back=allow_back,
        allow_forward=allow_forward,
    )
    return await shell.run_overlay(overlay=overlay)


def refresh_active_panel() -> None:
    """Invalidate an open rendered panel after its external data changes"""
    shell = get_shell()

    if shell is None or not isinstance(shell.overlay, PanelOverlay):
        return

    shell.overlay._revision += 1
    shell.invalidate()


async def panel_menu(
    render_fn,
    hint_text: str,
    total: int,
    initial_selected: int = 0,
    on_key=None,
    text_input: bool = False,
    allow_back: bool = False,
    allow_forward: bool = False,
) -> int | None:
    """Run a callback-rendered panel or direct terminal fallback"""
    shell = get_shell()

    if shell is None:
        from ui.menu import _panel_menu_direct as legacy

        return legacy(
            render_fn=render_fn,
            stream=sys.stdout,
            hint_text=hint_text,
            total=total,
            initial_selected=initial_selected,
            on_key=on_key,
            text_input=text_input,
            allow_back=allow_back,
            allow_forward=allow_forward,
        )

    overlay = PanelOverlay(
        render_fn=render_fn,
        hint_text=hint_text,
        total=total,
        initial_selected=initial_selected,
        on_key=on_key,
        text_input=text_input,
        allow_back=allow_back,
        allow_forward=allow_forward,
    )
    return await shell.run_overlay(overlay=overlay)


async def ask_text(
    label: str,
    default: str = "",
    password: bool = False,
    validate: Callable[[str], str | None] | None = None,
) -> str | None:
    """Run text input through an overlay or direct terminal fallback"""
    shell = get_shell()

    if shell is None:
        try:
            return Console().input(prompt=f"  {label} ").strip() or default
        except (EOFError, KeyboardInterrupt):
            return None

    overlay = TextOverlay(
        label=label,
        default=default,
        password=password,
        validate=validate,
    )
    return await shell.run_overlay(overlay=overlay)


async def confirm(
    question: str,
    yes_label: str | None = None,
    no_label: str | None = None,
    danger: bool = False,
) -> bool:
    """Run a yes-or-no confirmation overlay"""
    items = [
        {"label": yes_label or tr(key="common.yes")},
        {"label": no_label or tr(key="common.no")},
    ]

    if danger:
        items[0]["role"] = "error"
        items[1]["role"] = "success"

        current = 1
    else:
        current = 0

    res = await select_menu(items=items, current=current, title=question)
    return res == 0
