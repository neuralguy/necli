from __future__ import annotations

import asyncio
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from collections.abc import Callable

from rich.console import Console

from necli.core.ports.frontend_settings import PinnedSessions
from necli.interfaces.cli.ui.configuration.themes import ansi_style, t
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.time import format_relative
from necli.interfaces.cli.ui._keyreader import drain_keys as _drain_keys
from necli.interfaces.cli.ui._keyreader import drain_text_keys as _drain_text_keys
from necli.interfaces.cli.ui._keyreader import raw_mode
from necli.interfaces.cli.ui.overlays import (
    RESET,
    PanelOverlay,
    ask_text,
    catalog_frame,
    cell_width,
    clip,
    input_line,
    key_hints,
    more_note,
    pad,
    paint,
    panel_menu,
    role_fg,
    row,
    scroll_window,
    section,
    two_column,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _shell_loop(*, shell: Shell | None):
    """Return the event loop owned by the supplied shell application"""

    if shell is None:
        return None

    app = shell.app

    if app is None:
        return None

    loop = getattr(app, "loop", None)

    if loop is None or loop.is_closed():
        return None

    return loop


def _drive_without_loop(coro):
    """Complete a coroutine that cannot suspend without an event loop"""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value

    coro.close()
    raise RuntimeError("widget suspended without an available event loop")


def _run_detached(coro, *, shell: Shell | None):
    """Run a non-suspending widget coroutine synchronously"""
    app = shell.app if shell is not None else None

    if app is not None:
        app.renderer.erase()

    out, err = sys.stdout, sys.stderr

    sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__

    try:
        return _drive_without_loop(coro=coro)
    finally:
        sys.stdout, sys.stderr = out, err

        if shell is not None:
            shell.invalidate()


def run_ui_sync(coro, *, shell: Shell | None):
    """Run a widget coroutine from synchronous code and return its result"""
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None

    if running is not None:
        return _run_detached(coro=coro, shell=shell)

    loop = _shell_loop(shell=shell)

    if loop is not None and loop.is_running():
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    return asyncio.run(coro)


def _format_context_limit(limit: int) -> str:
    """Format a model context limit compactly"""
    if limit >= 1_000_000:
        return f"{limit // 1_000_000}M"

    if limit >= 1000:
        return f"{limit // 1000}K"

    return str(limit)


def cell(value: str, width: int, align: str = "left") -> str:
    """Clip and pad one table cell to a requested width"""
    return pad(s=clip(s=str(value), width=width), width=width, align=align)


def row_avail(width: int, mark: str = "") -> int:
    """Return row width available after the cursor and optional mark"""
    mark_width = 0

    if mark:
        mark_width = cell_width(s=mark) + 1

    return max(4, width - 1 - ui_for_render().get(path="spacing.menu_row_indent") - mark_width)


def columns(cells, *, plain: bool = False) -> str:
    """Join styled column fragments into row content"""
    if plain:
        return "".join(text for text, _style in cells)

    parts: list[str] = []

    for text, style in cells:
        if style:
            parts.append(f"{style}{text}{RESET}")
        else:
            parts.append(text)

    return "".join(parts)


class Palette:
    """Capture theme-derived ANSI styles for one render pass"""

    __slots__ = ("accent", "bold", "dim", "muted", "reset", "success", "warning")

    def __init__(self, *, ui: UiDependencies) -> None:
        """Read the supplied theme settings into the palette"""
        self.reset = RESET
        self.dim = ansi_style(name="secondary", settings=ui.settings)
        self.bold = ansi_style(name="strong", settings=ui.settings)
        self.accent = role_fg(role="accent", settings=ui.settings)
        self.success = role_fg(role="success", settings=ui.settings)
        self.warning = role_fg(role="warning", settings=ui.settings)
        self.muted = role_fg(role="muted", settings=ui.settings)


def row_line(
    cells,
    width: int,
    *,
    selected: bool = False,
    selected_bg_color: str = "",
    ui: UiDependencies,
) -> str:
    """Render aligned columns through the shared row primitive"""
    return row(
        label=columns(cells=cells, plain=selected),
        selected=selected,
        selected_bg_color=selected_bg_color,
        width=width,
        settings=ui.settings,
    )


def section_line(
    text: str,
    width: int,
    *,
    right: str = "",
    bold: bool = False,
    ui: UiDependencies,
) -> str:
    """Render a section heading with optional right-aligned text"""
    room = width - ui.settings.get(key="spacing.menu_row_indent") - 1

    if right and cell_width(s=right) > room - 8:
        right = ""

    right_width = 0

    if right:
        right_width = cell_width(s=right) + 2

    left = clip(s=text, width=max(4, room - right_width))

    if not bold:
        return section(title=left, right=right, width=width)

    rendered_right = ""

    if right:
        rendered_right = f"{ansi_style(name='secondary', settings=ui.settings)}{right}{RESET}"

    return two_column(
        left=paint(text=left, role="accent", settings=ui.settings, bold=True),
        right=rendered_right,
        width=width,
    )


def search_line(
    query: str,
    width: int,
    placeholder: str = "",
    *,
    focused: bool = True,
    ui: UiDependencies,
) -> str:
    """Render a menu search input line"""
    return input_line(
        value=query,
        width=width,
        placeholder=placeholder or "type to search",
        focused=focused,
        settings=ui.settings,
    )


def overlay_rows(reserve: int = 0, *, shell: Shell | None) -> int:
    """Return rows available to overlay content"""

    if shell is not None:
        return max(1, shell.overlay_budget() - reserve)

    return max(1, shutil.get_terminal_size((80, 24)).lines - 8 - reserve)


def render_width(default: int = 100, *, shell: Shell | None) -> int:
    """Return the current terminal render width"""

    if shell is not None and shell.app is not None:
        return max(24, shell.app.output.get_size().columns)

    return max(24, shutil.get_terminal_size((default, 24)).columns)


def clear_lines(n: int):
    """Clear terminal lines above the cursor on standard output"""
    sys.stdout.write("\r\x1b[2K")

    for _ in range(n - 1):
        sys.stdout.write("\x1b[A")
        sys.stdout.write("\x1b[2K")

    sys.stdout.flush()


def _physical_rows(line: str, term_width: int) -> int:
    """Return terminal rows occupied by one logical line"""
    if term_width <= 0:
        return 1

    visible_w = cell_width(s=line)

    if visible_w == 0:
        return 1

    return (visible_w + term_width - 1) // term_width


def _move_up_and_overwrite(stream, new_content: str, prev_lines: int) -> int:
    """Replace previously rendered terminal rows in place"""
    term_width = Console().size.width
    stream.write("\x1b[?25l")
    stream.write("\r")

    for _ in range(max(0, prev_lines - 1)):
        stream.write("\x1b[A")

    lines = new_content.split("\n")

    if lines[-1]:
        logical = lines
    else:
        logical = lines[:-1]

    new_lines = sum(_physical_rows(line=ln, term_width=term_width) for ln in logical) or 1

    for i, line in enumerate(logical):
        stream.write("\r")
        stream.write(line)
        stream.write("\x1b[K")

        if i < len(logical) - 1:
            rows = _physical_rows(line=line, term_width=term_width)
            stream.write("\x1b[B")

            for _ in range(rows - 1):
                stream.write("\x1b[B")

    extra = max(0, prev_lines - new_lines)

    for _ in range(extra):
        stream.write("\x1b[B\r\x1b[2K")

    for _ in range(extra):
        stream.write("\x1b[A")

    stream.write("\x1b[?25h")
    stream.flush()
    return new_lines


def _clear_stream_lines(stream, n: int):
    """Clear terminal lines above the cursor on a supplied stream"""
    stream.write("\r\x1b[2K")

    for _ in range(n - 1):
        stream.write("\x1b[A")
        stream.write("\x1b[2K")

    stream.flush()


def _normalize_panel_key(key: str) -> str:
    """Normalize panel key names across input backends"""
    if key == "c-p":
        return "ctrl-p"

    if key == "space":
        return " "

    return key


async def _run_panel(
    render_fn,
    hint_text: str,
    total: int,
    initial_selected: int,
    on_key=None,
    *,
    shell: Shell,
    ui: UiDependencies,
    catalog_title: str = "",
    catalog_heading: Callable[[int], str] | None = None,
    full_width: bool = False,
    on_navigation: Callable[[], None] | None = None,
) -> int | None:
    """Run a searchable panel through the supplied shell"""
    if catalog_title:
        def render_catalog(selected: int) -> str:
            """Frame the searchable panel at the available terminal height"""
            lines = render_fn(selected).split("\n")
            heading = catalog_title

            if catalog_heading is not None:
                heading = catalog_heading(selected)

            width = render_width(shell=shell)

            if not full_width:
                width = min(width, max(cell_width(s=heading) + 4, max(cell_width(s=line) for line in lines) + 4))
            return catalog_frame(title=heading, lines=lines, width=width, height=overlay_rows(shell=shell), ui=ui)

        overlay = PanelOverlay(render_fn=render_catalog, hint_text=hint_text, total=total, initial_selected=initial_selected, on_key=on_key, on_navigation=on_navigation, ui=ui)
        overlay.expand_height = True
        overlay.restore_input_to_bottom = True
        return await shell.run_overlay(overlay=overlay)

    return await panel_menu(
        render_fn=render_fn,
        hint_text=hint_text,
        total=total,
        initial_selected=initial_selected,
        on_key=on_key,
        shell=shell,
        ui=ui,
    )


def select_menu(
    items: list[dict],
    current: int = 0,
    title: str = "",
    allow_back: bool = False,
    allow_forward: bool = False,
) -> int | None:
    """Run a synchronous list-selection menu"""
    if not items:
        return None

    selected = current
    total = len(items)

    dim = ansi_style(name="secondary")

    def _hex_to_ansi_fg(h: str) -> str:
        """Convert a hex color to an ANSI foreground sequence"""
        h = h.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"\x1b[38;2;{r};{g};{b}m"

    def _hex_to_ansi_bg(h: str) -> str:
        """Convert a hex color to an ANSI background sequence"""
        h = h.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"\x1b[48;2;{r};{g};{b}m"

    BOLD_BLUE = ansi_style(name="strong") + _hex_to_ansi_fg(t(role="accent"))
    GREEN = _hex_to_ansi_fg(t(role="success"))
    bold = ansi_style(name="strong")
    WHITE = _hex_to_ansi_fg(t(role="fg_primary"))
    BG_SELECT = _hex_to_ansi_bg(t(role="bg_select"))

    def _render():
        """Render the current synchronous menu rows"""
        lines = []

        for i, item in enumerate(items):
            label = item["label"]
            hint = item.get("hint", "")
            is_active = item.get("active", False)

            if i == selected:
                marker = f"{BOLD_BLUE}{ui_for_render().get(path='symbols.prompt')}{RESET}"
                text = f"{BG_SELECT}{bold}{WHITE} {label}{RESET}"

                if hint:
                    text += f"  {BG_SELECT}{bold}{WHITE}{hint}{RESET}"
            else:
                marker = " "
                text = f"  {label}"

                if hint:
                    text += f"  {dim}{hint}{RESET}"

            if is_active:
                text += f"  {GREEN}{ui_for_render().get(path='menu_icons.back')}{RESET}"

            lines.append(f"  {marker}{text}")

        return lines

    separator = ui_for_render().get(path="symbols.separator")

    if allow_back and allow_forward:
        nav_hint = f"{separator}{tr(key='menu.hint_steps')}"
    elif allow_back:
        nav_hint = f"{separator}{tr(key='menu.hint_prev_step')}"
    elif allow_forward:
        nav_hint = f"{separator}{tr(key='menu.hint_next_step')}"
    else:
        nav_hint = ""

    hint_line = f"  {dim}{tr(key='menu.card_select')}{separator}{tr(key='menu.card_confirm')}{nav_hint}{separator}{tr(key='menu.card_cancel')}{RESET}"

    def _build_content():
        """Build the full synchronous menu frame"""
        parts = []

        if title:
            if "\x1b" in title:
                parts.append(f"  {title}")
            else:
                parts.append(f"  {dim}{title}{RESET}")

        parts.extend(_render())
        parts.append(hint_line)
        return "\n".join(parts)

    content = _build_content()
    sys.stdout.write(content)
    sys.stdout.flush()
    rendered_count = content.count("\n") + 1

    try:
        with raw_mode():
            while True:
                key = _drain_keys()

                if key == "up":
                    selected = (selected - 1) % total
                elif key == "down":
                    selected = (selected + 1) % total
                elif key == "enter":
                    return selected
                elif key in ("ctrl-c", "escape"):
                    return None
                elif key == "left" and allow_back:
                    return -(selected + 2)
                elif key == "right" and allow_forward:
                    return selected
                elif key == "home":
                    selected = 0
                elif key == "end":
                    selected = total - 1
                elif key == "pageup":
                    selected = max(0, selected - 5)
                elif key == "pagedown":
                    selected = min(total - 1, selected + 5)
                else:
                    if key.isdigit():
                        num = int(key)

                        if 1 <= num <= total:
                            return num - 1

                    continue

                content = _build_content()
                rendered_count = _move_up_and_overwrite(stream=sys.stdout, new_content=content, prev_lines=rendered_count)
    finally:
        clear_lines(n=rendered_count)


def _tokens_short(n: int) -> str:
    """Format token counts compactly"""
    if n < 1000:
        return str(n)

    if n < 1_000_000:
        return f"{n // 1000}K"

    return f"{n / 1_000_000:.1f}M"


def _short_ago(ts: float) -> str:
    """Format a timestamp for the sessions menu"""
    if not ts:
        return "—"

    diff = max(0.0, time.time() - ts)

    if diff < 60:
        return "now"

    if diff < 3600:
        return f"{int(diff // 60)} min"

    if diff < 86400:
        return f"{int(diff // 3600)} h"

    # One week in seconds
    if diff < 86400 * 7:
        return f"{int(diff // 86400)} d"

    return format_relative(ts=ts)


async def select_session_menu(
    sessions: list[dict],
    current_id: str = "",
    *,
    shell: Shell,
    ui: UiDependencies,
    pinned: PinnedSessions | None,
    working_dir: str,
    service=None,
    current_session=None,
) -> int | None:
    """Run the searchable session-selection menu"""
    if not sessions:
        return None

    pinned_ids = pinned.get_pinned() if pinned is not None else set()
    query = ""
    show_all = False
    current_dir = Path(working_dir).resolve()
    local_sessions = [
        bool(s.get("working_dir")) and Path(s["working_dir"]).resolve() == current_dir
        for s in sessions
    ]
    deleted_ids = set()

    static: list[tuple[str, str, str, str]] = []

    for s in sessions:
        folder = str(s.get("working_dir", "")).rstrip("/").rsplit("/", 1)[-1]
        static.append(
            (
                str(s.get("title", "") or ui.localization.t(key="menu.untitled_session")),
                _short_ago(ts=s.get("updated_at", 0)),
                _tokens_short(n=int(s.get("cumulative_tokens", s.get("tokens", 0)) or 0)),
                folder,
            )
        )

    haystacks = [str(s.get("title", "")).casefold() for s in sessions]

    def _group(index: int) -> int:
        """Classify a session by pin state and local calendar date"""
        if sessions[index].get("id") in pinned_ids:
            return 0

        timestamp = sessions[index].get("updated_at", 0)

        if not timestamp:
            return 4

        day = datetime.fromtimestamp(timestamp).date()
        today = datetime.now().date()

        if day >= today:
            return 1

        if day == today - timedelta(days=1):
            return 2

        if day >= today - timedelta(days=today.weekday()):
            return 3

        return 4

    def _filtered_order() -> list[int]:
        """Return fuzzy matches ordered by session section and activity"""
        tokens = query.casefold().replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " ").split()
        visible = []

        for i in range(len(sessions)):
            if sessions[i].get("id") in deleted_ids:
                continue

            if not show_all and not local_sessions[i]:
                continue

            if tokens:
                matches = True

                for token in tokens:
                    token_matches = False

                    for word in haystacks[i].replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " ").split():
                        characters = iter(word)

                        if all(character in characters for character in token):
                            token_matches = True
                            break

                    if not token_matches:
                        matches = False
                        break

                if not matches:
                    continue

            visible.append(i)

        return sorted(
            visible,
            key=lambda i: (_group(index=i), -float(sessions[i].get("updated_at", 0) or 0)),
        )

    order = _filtered_order()
    total = len(order)

    initial_selected = 0

    for pos, orig_idx in enumerate(order):
        if sessions[orig_idx].get("id") == current_id:
            initial_selected = pos
            break

    version = 0
    action = None
    pending_delete = None
    layout_cache: dict = {}

    def _layout(width: int) -> tuple[int, int, int, int]:
        """Return visible session column widths for the current terminal width"""
        key = (width, version)
        cached = layout_cache.get(key)

        if cached is not None:
            return cached

        title_w = 8
        when_w = cell_width(s=ui.localization.t(key="menu.sessions_column_time"))
        tok_w = cell_width(s=ui.localization.t(key="menu.sessions_column_tokens"))
        dir_w = 0

        if show_all:
            dir_w = cell_width(s=ui.localization.t(key="menu.sessions_column_project"))

        for i in order:
            title, when, tok, folder = static[i]
            title_w = max(title_w, cell_width(s=title))
            when_w = max(when_w, cell_width(s=when))
            tok_w = max(tok_w, cell_width(s=tok))

            if show_all:
                dir_w = max(dir_w, cell_width(s=folder))

        dir_w = min(dir_w, 16)
        # Remaining session-title width in terminal cells
        free = width - ui.settings.get(key="spacing.menu_row_indent") - 1 - 3

        for drop in range(3):
            widths = [when_w, tok_w, dir_w]

            for d in range(drop):
                widths[d] = 0

            used = sum(w + 2 for w in widths if w)

            if free - used >= 18 or drop == 2:
                res = (max(8, min(title_w, free - used)), *widths)
                layout_cache[key] = res
                return res

        return (18, when_w, tok_w, dir_w)  # pragma: no cover

    def render_fn(sel: int) -> str:
        """Render the current session-selection frame"""
        pal = Palette(ui=ui)
        width = render_width(shell=shell) - 4
        title_w, when_w, tok_w, dir_w = _layout(width)
        budget = max(1, overlay_rows(reserve=6, shell=shell))
        entries = []
        selected_row = 0
        previous_group = None
        labels = ("menu.sessions_pinned", "menu.sessions_today", "menu.sessions_yesterday", "menu.sessions_week", "menu.sessions_earlier")

        for pos, index in enumerate(order):
            group = _group(index=index)

            if group != previous_group:
                entries.append((None, group))
                previous_group = group

            if pos == sel:
                selected_row = len(entries)

            entries.append((pos, index))

        start = max(0, min(selected_row - budget // 2, len(entries) - budget))
        end = min(len(entries), start + budget)

        if start and start != selected_row and entries[start][0] is not None and budget > 1:
            group = _group(index=entries[start][1])
            entries[start] = (None, group)

        lines = [
            search_line(
                query=query,
                width=width,
                placeholder=ui.localization.t(key="menu.sessions_search_placeholder"),
                ui=ui,
            ),
            "",
        ]

        if total == 0:
            lines.append(f"  {pal.dim}{ui.localization.t(key='common.no_data')}{pal.reset}")
            return "\n".join(lines)

        headers = " " * (ui.settings.get(key="spacing.menu_indent") + 4 + title_w)

        if when_w:
            headers += "  " + cell(value=ui.localization.t(key="menu.sessions_column_time"), width=when_w, align="right")

        if tok_w:
            headers += "  " + cell(value=ui.localization.t(key="menu.sessions_column_tokens"), width=tok_w, align="right")

        if dir_w:
            headers += "  " + cell(value=ui.localization.t(key="menu.sessions_column_project"), width=dir_w)

        lines.append(paint(text=headers, role="dim_text", settings=ui.settings))

        for pos, orig in entries[start:end]:
            if pos is None:
                lines.append(paint(text=f"  {ui.localization.t(key=labels[orig])}", role="accent", bold=True, settings=ui.settings))
                continue

            title, when, tok, folder = static[orig]
            sid = sessions[orig].get("id", "")
            is_current = sid == current_id

            if is_current:
                active_marker = ui_for_render().get(path="symbols.active") + " "
                title_style = pal.success
            else:
                active_marker = "  "
                title_style = ""

            if pos == sel and pending_delete == orig:
                prefix = ui.localization.t(key="menu.sessions_delete_confirm") + " "
                title = prefix + title

            cells = [
                (active_marker, pal.success),
                (cell(value=title, width=title_w), title_style),
            ]

            if when_w:
                cells.append(("  " + cell(value=when, width=when_w, align="right"), pal.dim))

            if tok_w:
                cells.append(("  " + cell(value=tok, width=tok_w, align="right"), pal.dim))

            if dir_w:
                cells.append(("  " + cell(value=folder, width=dir_w), pal.muted))

            if pos == sel and pending_delete == orig:
                lines.append(row_line(cells=cells, width=width, selected=True, selected_bg_color="#5c2020", ui=ui))
            else:
                lines.append(row_line(cells=cells, width=width, selected=pos == sel, ui=ui))

        return "\n".join(lines)

    def on_key(key: str, sel: int):
        """Handle search, scope, pinning, and session actions"""
        nonlocal order, query, total, version, pinned_ids, show_all, action, pending_delete
        key = _normalize_panel_key(key=key)

        if key not in ("c-d", "ctrl-d"):
            pending_delete = None

        def _refilter(keep: int):
            """Rebuild filtered session order while preserving cursor intent"""
            nonlocal order, total, version
            order = _filtered_order()
            total = len(order)
            version += 1
            return (True, min(keep, max(0, total - 1)), total)

        if key == "backspace":
            if query:
                query = query[:-1]

            return _refilter(sel)

        if key == "escape":
            if query:
                query = ""
                return _refilter(sel)

            return (False, sel, total)

        if key in ("c-a", "ctrl-a"):
            show_all = not show_all
            return _refilter(0)

        if key in ("c-d", "ctrl-d", "c-r", "ctrl-r") and service is not None and 0 <= sel < len(order):
            if key in ("c-d", "ctrl-d") and pending_delete != order[sel]:
                pending_delete = order[sel]
                return (True, sel, total)

            pending_delete = None
            sid = sessions[order[sel]]["id"]

            if key in ("c-d", "ctrl-d") and sid != current_id:
                service.delete(session_id=sid)
                deleted_ids.add(sid)

                if pinned is not None and sid in pinned_ids:
                    pinned.toggle(sid=sid)
                    pinned_ids = pinned.get_pinned()

                return _refilter(sel)

            action = (key, order[sel], sel)
            return (False, sel, total)

        if key == "ctrl-p" and pinned is not None and 0 <= sel < len(order):
            sid = sessions[order[sel]].get("id", "")

            if sid:
                pinned.toggle(sid=sid)
                pinned_ids = pinned.get_pinned() if pinned is not None else set()
                return _refilter(0)

            return None

        if len(key) == 1 and key.isprintable():
            query += key
            return _refilter(0)

        return None

    def cancel_delete() -> None:
        """Cancel pending deletion when navigating the catalog"""
        nonlocal pending_delete
        pending_delete = None

    def heading(selected: int) -> str:
        """Format the session catalog title and selected position"""
        return f"{ui.localization.t(key='menu.sessions_title')} · {min(selected + 1, total)}/{total}"

    while True:
        result_pos = await _run_panel(
            render_fn=render_fn,
            shell=shell,
            ui=ui,
            catalog_title=ui.localization.t(key="menu.sessions_title"),
            catalog_heading=heading,
            full_width=True,
            on_navigation=cancel_delete,
            hint_text=key_hints(
                ("type", ui.localization.t(key="menu.action_search")),
                ("↑↓", ui.localization.t(key="menu.action_move")),
                ("pgup/pgdn", ui.localization.t(key="menu.action_page")),
                ("enter", ui.localization.t(key="menu.action_open")),
                ("^p", ui.localization.t(key="menu.action_pin")),
                ("^a", ui.localization.t(key="menu.action_other_projects")),
                ("^d", ui.localization.t(key="menu.sessions_delete")),
                ("^r", ui.localization.t(key="menu.sessions_rename")),
                ("esc", ui.localization.t(key="menu.action_close")),
            ),
            total=total,
            initial_selected=initial_selected,
            on_key=on_key,
        )

        if action is None:
            if result_pos is None or not order:
                return None

            return order[min(result_pos, len(order) - 1)]

        key, index, initial_selected = action
        action = None
        item = sessions[index]
        sid = item["id"]

        if key in ("c-d", "ctrl-d"):
            return -1
        else:
            title = await ask_text(label=ui.localization.t(key="menu.sessions_rename_prompt"), default=item.get("title", ""), shell=shell, ui=ui)

            if title is not None:
                if sid == current_id:
                    session = current_session
                else:
                    session = await asyncio.to_thread(service.load, session_id=sid)

                if session is None:
                    raise ValueError(f"Session not found: {sid}")

                session.title = title
                await asyncio.to_thread(service.save, session=session)
                item["title"] = title
                _, when, tokens, folder = static[index]
                static[index] = (title, when, tokens, folder)
                haystacks[index] = title.casefold()

        order = _filtered_order()
        total = len(order)
        version += 1
        initial_selected = min(initial_selected, max(0, total - 1))


async def select_api_model_menu(
    api_models: list,
    current_id: str = "",
    provider_name: str = "",
    group_labels: list[str] | None = None,
    title: str = "",
    action_indices: tuple[int, ...] = (),
    *,
    shell: Shell,
    ui: UiDependencies,
    model_group: Callable[[str], str] | None = None,
    model_group_order: Callable[[str], int] | None = None,
    catalog: bool = False,
    current_provider_id: str = "",
) -> int | None:
    """Run the searchable model-selection menu"""
    if not api_models:
        return None

    if group_labels is not None:
        if len(group_labels) != len(api_models):
            raise ValueError("group_labels must match the model count")
        groups = group_labels
    else:
        if model_group is None or model_group_order is None:
            raise ValueError("model grouping callbacks are required without group_labels")
        groups = [model_group(name=m.display_name or m.model_id) for m in api_models]

    static = [
        (
            m.display_name,
            f"${m.input_price:.2f}",
            f"${m.output_price:.2f}",
            _format_context_limit(limit=m.context_window),
            m.model_id,
        )
        for m in api_models
    ]

    if group_labels is not None:
        haystacks = [
            f"{m.display_name} {m.model_id} {group_labels[i]}".casefold()
            for i, m in enumerate(api_models)
        ]
    else:
        haystacks = [f"{m.display_name} {m.model_id}".casefold() for m in api_models]

    if group_labels is not None:
        base_order = list(range(len(api_models)))
    else:
        base_order = sorted(
            range(len(api_models)),
            key=lambda i: (model_group_order(group=groups[i]), api_models[i].display_name),
        )

    pinned_models = set()

    if catalog:
        pinned_models = {
            tuple(identity)
            for identity in ui.settings.get(key="pinned_models", default=[])
        }

    def model_identity(index: int) -> tuple[str, str]:
        """Identify a model independently of its display label and usage"""
        return (api_models[index].provider_id, api_models[index].model_id)

    query = ""
    order: list[int] = []
    flat: list[int] = []
    flat_group: list[str] = []
    row_of_pos: list[int] = []
    total = 0
    version = 0
    pinned_count = 0

    def _rebuild() -> None:
        """Rebuild filtered model order and grouped render rows"""
        nonlocal order, flat, flat_group, row_of_pos, total, version, pinned_count
        q = query.casefold()
        tokens = q.split()
        order = [i for i in base_order if not tokens or all(t in haystacks[i] for t in tokens)]

        if catalog:
            provider_order = list(dict.fromkeys(api_models[index].provider_id for index in order))
            order.sort(key=lambda i: (
                i in action_indices,
                provider_order.index(api_models[i].provider_id),
            ))
            pinned = [i for i in order if i not in action_indices and model_identity(index=i) in pinned_models]
            pinned_count = len(pinned)
            order = pinned + order

        flat, flat_group, row_of_pos = [], [], []
        prev = None

        for i in order:
            if groups[i] != prev:
                flat.append(-1)
                flat_group.append(groups[i])
                prev = groups[i]

            row_of_pos.append(len(flat))
            flat.append(i)
            flat_group.append("")

        total = len(order)
        version += 1

    _rebuild()

    initial_selected = 0

    for pos, orig in enumerate(order):
        if api_models[orig].model_id == current_id and (
            not catalog or api_models[orig].provider_id == current_provider_id
        ):
            initial_selected = pos
            break

    layout_cache: dict = {}

    def _layout(width: int) -> tuple[int, int, int, int, int]:
        """Return visible model column widths for the current terminal width"""
        key = (width, version)
        cached = layout_cache.get(key)

        if cached is not None:
            return cached

        name_w = cell_width(s=ui.localization.t(key="menu.col_model")) + 2
        in_w = cell_width(s=ui.localization.t(key="menu.col_input"))
        out_w = cell_width(s=ui.localization.t(key="menu.col_output"))
        ctx_w = cell_width(s=ui.localization.t(key="menu.col_context"))
        id_w = cell_width(s=ui.localization.t(key="menu.col_id"))

        for i in order:
            name, price_in, price_out, ctx, mid = static[i]
            name_w = max(name_w, cell_width(s=name) + 2)
            in_w = max(in_w, cell_width(s=price_in))
            out_w = max(out_w, cell_width(s=price_out))
            ctx_w = max(ctx_w, cell_width(s=ctx))
            id_w = max(id_w, cell_width(s=mid))

        free = width - ui.settings.get(key="spacing.menu_row_indent") - 1

        for drop in range(5):
            widths = [in_w, out_w, ctx_w, min(id_w, 34)]

            for d in range(drop):
                widths[3 - d] = 0

            used = sum(w + 2 for w in widths if w)

            if free - used >= 16 or drop == 4:
                res = (max(10, min(name_w, free - used)), *widths)
                layout_cache[key] = res
                return res

        raise RuntimeError("model column layout did not produce a result")

    def render_catalog(sel: int) -> str:
        """Fill the model screen with compact provider and model rows"""
        width = max(12, render_width(shell=shell))
        inner = width - 4
        settings = ui.settings
        translate = ui.localization.t
        body_rows = overlay_rows(reserve=2, shell=shell)
        visible = max(1, body_rows - 3)
        entries = []
        selected_row = 0
        previous_group = None
        actions_started = False

        for pos, orig in enumerate(order):
            if orig in action_indices:
                if not actions_started:
                    entries.append(("", -1))
                    actions_started = True
            else:
                group = (pos < pinned_count, api_models[orig].provider_id)

                if group[0]:
                    group = (True, "")

                if group != previous_group:
                    if group[0]:
                        entries.append(("Pinned", -1))
                    else:
                        entries.append((groups[orig], -1))

                    previous_group = group

            if pos == sel:
                selected_row = len(entries)

            entries.append((orig, pos))

        start = max(0, min(selected_row - visible // 2, len(entries) - visible))
        end = min(len(entries), start + visible)

        values = {
            index: (
                f"{model.input_price:.{max(2, 4 - len(str(int(model.input_price))))}f}$",
                f"{model.output_price:.{max(2, 4 - len(str(int(model.output_price))))}f}$",
                static[index][3],
            )
            for index, model in enumerate(api_models)
            if index not in action_indices
        }
        headers = ("Input", "Output", "Context")
        widths = [
            max(cell_width(s=header), max((cell_width(s=value[column]) for value in values.values()), default=0))
            for column, header in enumerate(headers)
        ]
        metadata = {
            index: "   ".join(pad(s=value, width=widths[column]) for column, value in enumerate(parts))
            for index, parts in values.items()
        }
        metadata_width = sum(widths) + len("   ") * (len(headers) - 1)
        columns_visible = inner - metadata_width - 2 >= 24
        labels = {}

        for pos, orig in enumerate(order):
            label = api_models[orig].display_name or api_models[orig].model_id

            if pos < pinned_count:
                label = f"{label} ({api_models[orig].provider_id})"

            labels[pos] = label

        name_width = max((cell_width(s=label) for label in labels.values()), default=0)
        table_width = name_width + 2 + 5 + metadata_width + 8
        provider_width = max((cell_width(s=group) + 2 for group in groups), default=0)
        width = min(width, max(table_width, provider_width) + 4)
        inner = width - 4
        content = [search_line(query=query, width=inner, placeholder=translate(key="menu.models_search_placeholder"), ui=ui), ""]

        if columns_visible:
            header = "   ".join(pad(s=value, width=widths[column]) for column, value in enumerate(headers))
            content.append(paint(text=" " * (inner - metadata_width - 6) + header, role="dim_text", settings=settings))
        else:
            content.append("")

        if not order:
            content.append(paint(text=translate(key="common.no_data"), role="muted", settings=settings))

        for orig, pos in entries[start:end]:
            if pos < 0:
                if orig:
                    content.append(paint(text=f"  {orig}", role="accent", bold=True, settings=settings))
                else:
                    content.append("")

                continue

            name, price_in, price_out, context, mid = static[orig]
            active = " "

            if orig not in action_indices and mid == current_id and api_models[orig].provider_id == current_provider_id:
                active = "✓"

            details = ""

            if orig not in action_indices:
                details = pad(s=metadata[orig], width=metadata_width) + "  "

            gap = 5

            if not columns_visible:
                details = ""
                gap = 2

            right = f"{details}{active}  "

            label = labels[pos]

            if orig not in action_indices:
                label = "  " + label

            label = cell(value=label, width=max(1, inner - cell_width(s=right) - gap - 3))
            content.append(row(label=label, right=right, right_role="dim_text", selected=pos == sel, width=inner, indent=0, gap=gap, settings=settings))

        return catalog_frame(
            title=title or translate(key="menu.model_title"),
            lines=content,
            width=width,
            height=body_rows + 2,
            position=f" {min(sel + 1, total)}/{total} ",
            ui=ui,
        )

    def render_fn(sel: int) -> str:
        """Render the current model-selection frame"""
        if catalog:
            return render_catalog(sel=sel)

        pal = Palette(ui=ui)
        width = render_width(shell=shell)
        name_w, in_w, out_w, ctx_w, id_w = _layout(width)
        budget = max(3, overlay_rows(reserve=3, shell=shell))

        if 0 <= sel < len(row_of_pos):
            sel_row = row_of_pos[sel]
        else:
            sel_row = 0

        start, end, above, below = scroll_window(
            total=len(flat), selected=sel_row, budget=budget
        )

        if title:
            menu_title = title
        elif provider_name:
            menu_title = ui.localization.t(key="menu.models_for", name=provider_name)
        else:
            menu_title = ui.localization.t(key="menu.model_title")

        position_label = ""

        if total:
            position_label = f"{sel + 1}/{total}"

        head = [
            section_line(
                text=menu_title,
                width=width,
                bold=True,
                right=position_label,
                ui=ui,
            ),
            search_line(
                query=query,
                width=width,
                placeholder=ui.localization.t(key="menu.models_search_placeholder"),
                ui=ui,
            ),
        ]

        if not order:
            head.append(f"  {pal.dim}{ui.localization.t(key='common.no_data')}{pal.reset}")
            return "\n".join(head)

        cols = [("  " + cell(value=ui.localization.t(key="menu.col_model"), width=name_w - 2), pal.dim)]

        if in_w:
            cols.append(
                ("  " + cell(value=ui.localization.t(key="menu.col_input"), width=in_w, align="right"), pal.dim)
            )

        if out_w:
            cols.append(
                ("  " + cell(value=ui.localization.t(key="menu.col_output"), width=out_w, align="right"), pal.dim)
            )

        if ctx_w:
            cols.append(
                ("  " + cell(value=ui.localization.t(key="menu.col_context"), width=ctx_w, align="right"), pal.dim)
            )

        if id_w:
            cols.append(("  " + cell(value=ui.localization.t(key="menu.col_id"), width=id_w), pal.dim))

        head.append(row_line(cells=cols, width=width, ui=ui))

        lines = head

        if above:
            lines.append(more_note(n=above, up=True, localization=ui.localization))

        for ridx in range(start, end):
            orig = flat[ridx]

            if orig < 0:
                if ridx + 1 < len(flat):
                    next_orig = flat[ridx + 1]
                else:
                    next_orig = -1

                if next_orig >= 0:
                    group_title = groups[next_orig]
                else:
                    group_title = flat_group[ridx]

                if not group_title:
                    lines.append("")
                    continue

                lines.append(
                    row_line(
                        cells=[
                            (
                                clip(s=group_title.upper(), width=name_w),
                                pal.bold + pal.accent,
                            )
                        ],
                        width=width,
                        ui=ui,
                    )
                )
                continue

            name, price_in, price_out, ctx, mid = static[orig]

            if orig in action_indices:
                lines.append(
                    row_line(cells=[(f"  {name}", pal.accent)], width=width, selected=ridx == sel_row, ui=ui)
                )
                continue

            is_current = mid == current_id

            if is_current:
                active_marker = ui_for_render().get(path="symbols.active") + " "
                name_style = pal.success
            else:
                active_marker = "  "
                name_style = ""

            cells = [
                (active_marker, pal.success),
                (cell(value=name, width=name_w - 2), name_style),
            ]

            if in_w:
                cells.append(
                    ("  " + cell(value=price_in, width=in_w, align="right"), pal.dim)
                )

            if out_w:
                cells.append(
                    ("  " + cell(value=price_out, width=out_w, align="right"), pal.dim)
                )

            if ctx_w:
                cells.append(("  " + cell(value=ctx, width=ctx_w, align="right"), pal.dim))

            if id_w:
                cells.append(("  " + cell(value=mid, width=id_w), pal.muted))

            lines.append(row_line(cells=cells, width=width, selected=ridx == sel_row, ui=ui))

        if below:
            lines.append(more_note(n=below, up=False, localization=ui.localization))

        return "\n".join(lines)

    def on_key(key: str, sel: int):
        """Handle search keys for the model selector"""
        nonlocal query
        key = _normalize_panel_key(key=key)

        def _refilter(keep: int):
            """Rebuild filtered model order while preserving cursor intent"""
            _rebuild()
            layout_cache.clear()
            return (True, min(keep, max(0, total - 1)), total)

        if key == "backspace":
            if query:
                query = query[:-1]
                return _refilter(sel)

            return None

        if key == "escape":
            if query:
                query = ""
                return _refilter(sel)

            return (False, sel, total)

        if key == "ctrl-p" and catalog and order:
            orig = order[sel]

            if orig in action_indices:
                return None

            identity = model_identity(index=orig)

            if identity in pinned_models:
                pinned_models.remove(identity)
            else:
                pinned_models.add(identity)

            ui.settings.set_value(key="pinned_models", value=[list(identity) for identity in sorted(pinned_models)])
            _rebuild()
            return (True, order.index(orig), total)

        if len(key) == 1 and key.isprintable():
            query += key
            return _refilter(0)

        return None

    hints = [
        ("type", ui.localization.t(key="menu.action_search")),
        ("↑↓", ui.localization.t(key="menu.action_move")),
        ("pgup/pgdn", ui.localization.t(key="menu.action_page")),
        ("enter", ui.localization.t(key="menu.action_select")),
    ]

    if catalog:
        hints.append(("ctrl+p", ui.localization.t(key="menu.action_pin")))

    hints.append(("esc", ui.localization.t(key="menu.action_close")))

    if catalog:
        overlay = PanelOverlay(
            render_fn=render_fn,
            hint_text=key_hints(*hints),
            total=total,
            initial_selected=initial_selected,
            on_key=on_key,
            ui=ui,
        )
        overlay.expand_height = True
        overlay.restore_input_to_bottom = True
        result_pos = await shell.run_overlay(overlay=overlay)
    else:
        result_pos = await _run_panel(
            render_fn=render_fn,
            shell=shell,
            ui=ui,
            hint_text=key_hints(*hints),
            total=total,
            initial_selected=initial_selected,
            on_key=on_key,
        )

    if result_pos is None or not order:
        return None

    return order[min(result_pos, len(order) - 1)]


def _panel_menu_direct(
    render_fn,
    stream,
    hint_text: str,
    total: int,
    initial_selected: int,
    on_key=None,
    text_input: bool = False,
    allow_back: bool = False,
    allow_forward: bool = False,
) -> int | None:
    """Run a panel menu directly in a terminal stream"""
    if allow_back and allow_forward:
        nav_suffix = f"{ui_for_render().get(path='symbols.separator')}←→ steps"
    elif allow_back:
        nav_suffix = f"{ui_for_render().get(path='symbols.separator')}← step"
    elif allow_forward:
        nav_suffix = f"{ui_for_render().get(path='symbols.separator')}→ step"
    else:
        nav_suffix = ""

    hint_line = f"  {ansi_style(name='secondary')}{hint_text}{nav_suffix}{RESET}"

    selected = initial_selected
    panel_str = render_fn(selected)
    content = f"{panel_str}\n{hint_line}"
    term_width = Console().size.width
    rendered_count = sum(
        _physical_rows(line=line, term_width=term_width) for line in content.split("\n")
    )
    stream.write("\x1b[?25l")
    stream.write(content)
    stream.flush()

    try:
        with raw_mode():
            while True:
                if text_input:
                    key = _drain_text_keys()
                else:
                    key = _drain_keys()

                if key == "up":
                    if total > 0:
                        selected = (selected - 1) % total
                elif key == "down":
                    if total > 0:
                        selected = (selected + 1) % total
                elif key == "enter":
                    if total <= 0:
                        continue

                    return selected
                elif key == "ctrl-c":
                    return None
                elif key == "left" and allow_back:
                    return -(selected + 2)
                elif key == "right" and allow_forward:
                    return selected
                elif key == "home":
                    if total > 0:
                        selected = 0
                elif key == "end":
                    if total > 0:
                        selected = total - 1
                elif key == "pageup":
                    if total > 0:
                        selected = max(0, selected - 5)
                elif key == "pagedown":
                    if total > 0:
                        selected = min(total - 1, selected + 5)
                else:
                    if on_key is not None:
                        res = on_key(key, selected)

                        if res is not None:
                            _handled, selected, total = res
                            selected = min(selected, max(0, total - 1))

                            if not _handled:
                                return None
                        else:
                            continue
                    elif key == "escape":
                        return None
                    else:
                        continue

                panel_str = render_fn(selected)
                new_content = f"{panel_str}\n{hint_line}"
                rendered_count = _move_up_and_overwrite(
                    stream=stream,
                    new_content=new_content,
                    prev_lines=rendered_count,
                )
    finally:
        _clear_stream_lines(stream=stream, n=rendered_count)
        stream.write("\x1b[?25h")
        stream.flush()
