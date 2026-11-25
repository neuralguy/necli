from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from rich.console import Console
from rich.text import Text
from wcwidth import clip as clip_cells
from wcwidth import width as terminal_width

from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.ui.configuration.i18n import t as translate
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_24bit, ansi_style, t
from necli.interfaces.cli.ui.constants import RESET
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.shared.localization import Localization

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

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


def role_fg(role: str, *, settings: SettingsPort | None = None) -> str:
    """Return a foreground sequence for a semantic theme role"""
    if settings is None:
        settings = current_ui_settings()

    if role == "dim":
        role = "dim_text"

    return fg(hex_color=t(role=role, settings=settings))


def role_bg(role: str, *, settings: SettingsPort | None = None) -> str:
    """Return a background sequence for a semantic theme role"""
    if settings is None:
        settings = current_ui_settings()

    if role == "dim":
        role = "dim_text"

    return bg(hex_color=t(role=role, settings=settings))


def paint(text: str, role: str = "", *, settings: SettingsPort | None = None, bold: bool = False, dim: bool = False) -> str:
    """Wrap text in semantic ANSI styling"""
    if settings is None:
        settings = current_ui_settings()

    if not text:
        return ""

    prefix = ""

    if bold:
        prefix += ansi_style(name="strong", settings=settings)

    if dim:
        prefix += ansi_style(name="secondary", settings=settings)

    if role:
        prefix += role_fg(role=role, settings=settings)

    if prefix:
        return f"{prefix}{text}{RESET}"

    return text


def strip_ansi(s: str) -> str:
    """Remove ANSI control sequences from text"""
    return _ANSI_RE.sub("", s)


def cell_width(s: str) -> int:
    """Return visible terminal cell width for text"""
    return terminal_width(s)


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


def clip(s: str, width: int, tail: str | None = None) -> str:
    """Clip text to a requested visible width from the right"""
    if width <= 0:
        return ""

    if cell_width(s=s) <= width:
        return s

    if tail is None:
        tail = current_ui_settings().get(key="symbols.ellipsis")

    tail_width = cell_width(s=tail)

    if tail_width > width:
        return ""

    return (
        clip_cells(
            s,
            0,
            width - tail_width,
        )
        + tail
        + RESET
    )


def _clip_left(s: str, width: int, head: str | None = None) -> str:
    """Clip text to a requested visible width from the left"""
    if width <= 0:
        return ""

    if cell_width(s=s) <= width:
        return s

    if head is None:
        head = current_ui_settings().get(key="symbols.ellipsis")

    head_width = cell_width(s=head)

    if head_width > width:
        return ""

    start = cell_width(s=s) - (width - head_width)
    return head + clip_cells(
        s,
        start,
        cell_width(s=s),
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


def catalog_frame(*, title: str, lines: list[str], width: int, height: int, ui: UiDependencies, position: str = "") -> str:
    """Frame terminal catalog content and preserve empty rows to the available height"""
    width = max(4, width)
    inner = width - 4
    heading = clip(s=f" {title} ", width=width - 4)
    output = [paint(text=f"╭─{heading}{'─' * max(0, width - cell_width(s=heading) - 3)}╮", role="muted", settings=ui.settings)]
    border = paint(text="│", role="muted", settings=ui.settings)
    content = lines[:max(0, height - 2)]
    content.extend([""] * max(0, height - 2 - len(content)))

    for line in content:
        output.append(f"{border} {pad(s=clip(s=line, width=inner), width=inner)} {border}")

    output.append(paint(text=f"╰{'─' * max(0, width - cell_width(s=position) - 2)}{position}╯", role="muted", settings=ui.settings))
    return "\n".join(output)


def spacer() -> str:
    """Return an empty row separator"""
    return ""


def section(title: str, *, right: str = "", width: int = 0, indent: int | None = None) -> str:
    """Render a subdued section heading"""
    if indent is None:
        indent = current_ui_settings().get(key="spacing.menu_indent")

    left = " " * indent + ansi_style(name="secondary") + title + RESET

    if not right:
        return left

    return _join_lr(left=left, right=ansi_style(name="secondary") + right + RESET, width=width)


def two_column(left: str, right: str, *, width: int = 0, indent: int | None = None) -> str:
    """Render left and right content on one row"""
    if indent is None:
        indent = current_ui_settings().get(key="spacing.menu_indent")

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
    return current_ui_settings().get(key="symbols.separator").join(f"{k} {v}".strip() for k, v in pairs if k or v)


def input_line(
    value: str,
    width: int,
    *,
    placeholder: str = "",
    cursor: int | None = None,
    icon: str | None = None,
    indent: int | None = None,
    password: bool = False,
    focused: bool = True,
    settings: SettingsPort | None = None,
) -> str:
    """Render a themed single-line input surface"""
    if settings is None:
        settings = current_ui_settings()

    if indent is None:
        indent = settings.get(key="spacing.menu_indent")

    if icon is None:
        icon = settings.get(key="menu_icons.search")

    if password:
        shown = settings.get(key="symbols.password") * len(value)
    else:
        shown = value

    if cursor is None:
        cursor = len(shown)
    else:
        cursor = max(0, min(cursor, len(shown)))

    field_width = max(8, width - indent - 1)
    prefix = f"{settings.get(key='symbols.input_edge')} {icon} "
    text_width = max(1, field_width - cell_width(s=prefix) - 1)
    surface = bg(hex_color=t(role="bg_code", settings=settings))

    def styled(text: str, role: str = "", *, bold: bool = False, dim: bool = False) -> str:
        """Apply input-surface styling to one text fragment"""
        sgr = surface

        if bold:
            sgr += ansi_style(name="strong", settings=settings)

        if dim:
            sgr += ansi_style(name="secondary", settings=settings)

        if role:
            sgr += role_fg(role=role, settings=settings)

        return sgr + text + RESET + surface

    if shown and focused:
        before, after = _text_around_cursor(text=shown, cursor=cursor, width=text_width)
        body = styled(text=before, role="fg_primary") + styled(text=settings.get(key="symbols.input_cursor"), role="accent")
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
            prefix_cursor = settings.get(key="symbols.input_cursor")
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
        + styled(text=settings.get(key="symbols.input_edge"), role=marker_role, bold=focused)
        + styled(text=f" {icon} ", role="dim_alt")
        + body
        + surface
        + fill
        + RESET
    )


def more_note(n: int, *, localization: Localization | None = None, up: bool = True, indent: int | None = None) -> str:
    """Render a hidden-row count above or below a scroll window"""
    if n <= 0:
        return ""

    if indent is None:
        indent = current_ui_settings().get(key="spacing.menu_row_indent")

    if up:
        arrow = current_ui_settings().get(key="symbols.input_tokens")
    else:
        arrow = current_ui_settings().get(key="symbols.output_tokens")

    if localization is None:
        more = translate(key="shell.more_lines", n=n)
    else:
        more = localization.t(key="shell.more_lines", n=n)

    return f"{' ' * indent}{ansi_style(name='secondary')}{arrow} {more}{RESET}"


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
    selected_bg_color: str = "",
    indent: int | None = None,
    gap: int | None = None,
    settings: SettingsPort | None = None,
) -> str:
    """Render one borderless selectable row"""
    if settings is None:
        settings = current_ui_settings()

    if indent is None:
        indent = settings.get(key="spacing.menu_indent")

    if gap is None:
        gap = settings.get(key="spacing.menu_column_gap")

    if selected:
        if not selected_bg_color:
            selected_bg_color = t(role="bg_select", settings=settings)

        sel_bg = bg(hex_color=selected_bg_color)
        lead = " " * indent + settings.get(key="symbols.prompt") + " "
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
            sgr += ansi_style(name="strong", settings=settings)

        if dim and not selected:
            sgr += ansi_style(name="secondary", settings=settings)

        if part_role:
            sgr += role_fg(role=part_role, settings=settings)
        elif selected:
            sgr += f"\x1b[{ansi_24bit(color=t(role='fg_primary', settings=settings))}m"

        if sel_bg and "\x1b[" in text:
            # Matches ANSI reset sequences embedded inside pre-styled row fragments
            text = re.sub(r"\x1b\[0?m", RESET + sel_bg, text)

        out.append(sgr + text)

    return "".join(out) + RESET


def _nav_hint(*, allow_back: bool, allow_forward: bool, settings: SettingsPort, localization: Localization) -> str:
    """Format optional backward and forward navigation hints"""
    separator = settings.get(key="symbols.separator")

    if allow_back and allow_forward:
        return f"{separator}{localization.t(key='menu.hint_steps')}"

    if allow_back:
        return f"{separator}{localization.t(key='menu.hint_prev_step')}"

    if allow_forward:
        return f"{separator}{localization.t(key='menu.hint_next_step')}"

    return ""


def title_lines(title: str, width: int = 0, *, settings: SettingsPort | None = None) -> list[str]:
    """Render overlay title lines"""
    if settings is None:
        settings = current_ui_settings()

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

            out.append("  " + paint(text=shown, role="accent", settings=settings, bold=True))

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
        *,
        ui: UiDependencies,
    ) -> None:
        """Initialize selectable items and navigation state"""
        super().__init__()
        self.ui = ui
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
        head = title_lines(title=self.title, width=width, settings=self.ui.settings)

        if head:
            head.append(spacer())

        budget = self.shell.overlay_budget() - len(head)
        budget = max(1, budget)
        start, end, above, below = scroll_window(
            total=len(self.items),
            selected=self.selected,
            budget=budget,
        )
        label_w, hint_w = self._columns(width=width)
        marked = any(item.get("mark") for item in self.items)
        lines = list(head)

        if above:
            lines.append(more_note(n=above, localization=self.ui.localization, up=True))

        for i in range(start, end):
            item = self.items[i]

            if self._is_skipped(idx=i):
                lines.append(spacer())
                continue

            mark = str(item.get("mark", ""))

            if not mark and marked:
                mark = " "

            if item.get("active", False):
                right = self.ui.settings.get(key="menu_icons.back")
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
                    settings=self.ui.settings,
                    label_width=label_w,
                    hint_width=hint_w,
                )
            )

        if below:
            lines.append(more_note(n=below, localization=self.ui.localization, up=False))

        return "\n".join(lines)

    def hint(self) -> str:
        """Return navigation hints for the selection overlay"""
        separator = self.ui.settings.get(key="symbols.separator")
        return (
            f"{self.ui.localization.t(key='menu.card_select')}"
            f"{separator}{self.ui.localization.t(key='menu.card_confirm')}"
            f"{_nav_hint(allow_back=self.allow_back, allow_forward=self.allow_forward, settings=self.ui.settings, localization=self.ui.localization)}"
            f"{separator}{self.ui.localization.t(key='menu.hint_page')}"
            f"{separator}{self.ui.localization.t(key='menu.hint_edges')}"
            f"{separator}{self.ui.localization.t(key='menu.card_cancel')}"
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


def wrap_text(*, text: str, width: int) -> list[str]:
    """Wrap plain text by terminal cells without discarding long words or lines"""
    return [line.plain for line in Text(text=text).wrap(console=Console(width=max(1, width)), width=max(1, width), overflow="fold")]


def settings_frame(*, lines: list[str], width: int, ui: UiDependencies) -> str:
    """Enclose compact settings content in the shared themed frame"""
    panel_width = max(1, width - 2)
    content_width = max(1, panel_width - 2)
    border = paint(text="│", role="muted", settings=ui.settings)
    rendered = [paint(text=f"╭{'─' * panel_width}╮", role="muted", settings=ui.settings)]

    for line in lines:
        content = clip(s=line, width=content_width)
        rendered.append(f"{border} {content}{' ' * max(0, content_width - cell_width(s=content))} {border}{RESET}")

    rendered.append(paint(text=f"╰{'─' * panel_width}╯", role="muted", settings=ui.settings))
    return "\n".join(rendered)


class SettingsMenu(SelectOverlay):
    """Present compact settings with a shared frame and right-aligned values"""

    def __init__(self, *, items: list[dict], title: str, subtitle: str, ui: UiDependencies, current: int = 0) -> None:
        """Bind setting rows and panel headings to the current interface"""
        super().__init__(items=items, title=title, current=current, ui=ui)
        self.subtitle = subtitle

    def render(self, width: int) -> str:
        """Render settings and separated destructive actions inside one frame"""
        desired_width = max(
            cell_width(s=self.title), cell_width(s=self.subtitle),
            max((cell_width(s=item["label"]) + cell_width(s=str(item.get("value", item.get("badge", "")))) + 5 for item in self.items), default=0),
        ) + 4
        width = min(width, desired_width)
        panel_width = max(1, width - 2)
        content_width = max(1, panel_width - 2)
        settings = self.ui.settings
        lines = [paint(text=line, role="accent", bold=True, settings=settings) for line in wrap_text(text=self.title, width=content_width)]

        if self.subtitle:
            lines.extend(paint(text=line, role="muted", settings=settings) for line in wrap_text(text=self.subtitle, width=content_width))

        lines.append("")

        for index, item in enumerate(self.items):
            if item.get("divider_before"):
                lines.extend(["", paint(text="─" * content_width, role="muted", settings=settings)])

            right = str(item.get("value", item.get("badge", "")))

            right_role = "dim_text"

            if item.get("active"):
                right = self.ui.settings.get(key="menu_icons.back")
                right_role = "success"

            if cell_width(s=item["label"]) + cell_width(s=right) + 5 > content_width:
                for line in wrap_text(text=f"{item['label']}  {right}", width=max(1, content_width - 3)):
                    lines.append(row(label=line, selected=index == self.selected, width=content_width, indent=0, settings=settings))

                continue

            label_width = max(1, content_width - cell_width(s=right) - 5)
            lines.append(
                row(
                    label=pad(s=clip(s=item["label"], width=label_width), width=label_width),
                    selected=index == self.selected,
                    width=content_width,
                    role=item.get("role", ""),
                    right=right,
                    right_role=right_role,
                    indent=0,
                    gap=2,
                    settings=settings,
                )
            )

        return settings_frame(lines=lines, width=width, ui=self.ui)

    def hint(self) -> str:
        """Show shared selection, confirmation, and cancellation bindings"""
        translate = self.ui.localization.t
        return f"{translate(key='menu.card_select')}  {translate(key='menu.card_confirm')}  {translate(key='menu.card_cancel')}"


async def settings_menu(
    *, items: list[dict], title: str, subtitle: str = "", current: int = 0,
    shell: Shell, ui: UiDependencies,
) -> int | None:
    """Open a compact settings panel through the active shell"""
    return await shell.run_overlay(
        overlay=SettingsMenu(items=items, title=title, subtitle=subtitle, current=current, ui=ui)
    )


class PanelOverlay(Overlay):
    """Adapt callback-rendered panels to the overlay contract"""

    def __init__(
        self,
        render_fn: Callable[[int], str],
        hint_text: str,
        total: int,
        initial_selected: int = 0,
        on_key: Callable[[str, int], tuple[bool, int, int] | None] | None = None,
        on_navigation: Callable[[], None] | None = None,
        text_input: bool = False,
        allow_back: bool = False,
        allow_forward: bool = False,
        *,
        ui: UiDependencies,
    ) -> None:
        """Initialize panel callbacks and navigation state"""
        super().__init__()
        self.render_fn = render_fn
        self.hint_text = hint_text
        self.total = total
        self.selected = initial_selected
        self.on_key = on_key
        self.on_navigation = on_navigation
        self.wants_text = text_input
        self.allow_back = allow_back
        self.allow_forward = allow_forward
        self.ui = ui
        self._revision = 0

    def version(self) -> tuple[int, int, str, int]:
        """Return state used by the shell render cache"""
        return (self.selected, self.total, self.text, self._revision)

    def render(self, width: int) -> str:
        """Render the external panel callback"""
        text = self.render_fn(self.selected)

        if self.restore_input_to_bottom:
            return text

        return strip_rules(text=text)

    def hint(self) -> str:
        """Return the external panel hint text"""
        return self.hint_text + _nav_hint(
            allow_back=self.allow_back,
            allow_forward=self.allow_forward,
            settings=self.ui.settings,
            localization=self.ui.localization,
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
        if key in ("up", "down", "home", "end", "pageup", "pagedown") and self.on_navigation is not None:
            self.on_navigation()
            self._revision += 1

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
        *,
        ui: UiDependencies,
    ) -> None:
        """Initialize text input configuration and validation state"""
        super().__init__()
        self.ui = ui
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
            *title_lines(title=self.label, width=width, settings=self.ui.settings),
            input_line(
                value=self.text,
                width=width,
                cursor=cursor,
                icon=self.ui.settings.get(key="symbols.prompt"),
                password=self.password,
                settings=self.ui.settings,
            ),
        ]

        if self.default and not self.text:
            out.append(f"{' ' * self.ui.settings.get(key='spacing.menu_row_indent')}{ansi_style(name='secondary', settings=self.ui.settings)}{self.ui.localization.t(key='menu.default_hint', value=self.default)}{RESET}")

        if self.error:
            out.append("    " + paint(text=f"{self.ui.settings.get(key='symbols.error')} {self.error}", role="error", settings=self.ui.settings))

        return "\n".join(out)

    def hint(self) -> str:
        """Return localized text-input hints"""
        separator = self.ui.settings.get(key="symbols.separator")
        return f"{self.ui.localization.t(key='menu.card_confirm')}{separator}{self.ui.localization.t(key='menu.card_cancel')}"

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
    *,
    shell: Shell,
    ui: UiDependencies,
) -> int | None:
    """Run a selection overlay"""
    if not items:
        return None

    overlay = SelectOverlay(
        items=items,
        current=current,
        title=title,
        allow_back=allow_back,
        allow_forward=allow_forward,
        ui=ui,
    )
    return await shell.run_overlay(overlay=overlay)


def refresh_active_panel(*, shell: Shell) -> None:
    """Invalidate an open rendered panel after its external data changes"""
    if not isinstance(shell.overlay, PanelOverlay):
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
    *,
    shell: Shell,
    ui: UiDependencies,
) -> int | None:
    """Run a callback-rendered panel"""
    overlay = PanelOverlay(
        render_fn=render_fn,
        hint_text=hint_text,
        total=total,
        initial_selected=initial_selected,
        on_key=on_key,
        text_input=text_input,
        allow_back=allow_back,
        allow_forward=allow_forward,
        ui=ui,
    )
    return await shell.run_overlay(overlay=overlay)


async def ask_text(
    label: str,
    default: str = "",
    password: bool = False,
    validate: Callable[[str], str | None] | None = None,
    *,
    shell: Shell,
    ui: UiDependencies,
) -> str | None:
    """Run text input through an overlay"""

    overlay = TextOverlay(
        label=label,
        default=default,
        password=password,
        validate=validate,
        ui=ui,
    )
    return await shell.run_overlay(overlay=overlay)


async def confirm(
    question: str,
    yes_label: str | None = None,
    no_label: str | None = None,
    danger: bool = False,
    *,
    shell: Shell,
    ui: UiDependencies,
) -> bool:
    """Run a yes-or-no confirmation overlay"""
    items = [
        {"label": yes_label or ui.localization.t(key="common.yes")},
        {"label": no_label or ui.localization.t(key="common.no")},
    ]

    if danger:
        items[0]["role"] = "error"
        items[1]["role"] = "success"

        current = 1
    else:
        current = 0

    res = await select_menu(items=items, current=current, title=question, shell=shell, ui=ui)
    return res == 0
