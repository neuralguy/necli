"""Render interactive menus and reusable terminal menu primitives

Constants:
    ROW_INDENT - Reserves columns before row content in borderless menu rows

Classes:
    Palette - Captures theme-derived ANSI styles for one render pass
        __init__ - Reads the current theme styles into the palette

Functions:
    _shell_loop - Returns the event loop owned by the active shell application
    _drive_without_loop - Completes a coroutine that cannot suspend without an event loop
    _run_detached - Runs a widget synchronously while temporarily detaching the shell singleton
    run_ui_sync - Runs a widget coroutine from synchronous code
    _format_context_limit - Formats a model context limit compactly
    cell - Clips and pads one table cell to a requested width
    row_avail - Returns row width available after the cursor and optional mark
    columns - Joins styled column fragments into row content
    row_line - Renders aligned columns through the shared row primitive
    section_line - Renders a section heading with optional right-aligned text
    search_line - Renders a menu search input line
    overlay_rows - Returns rows available to overlay content
    render_width - Returns the current terminal render width
    clear_lines - Clears terminal lines above the cursor on standard output
    _physical_rows - Returns terminal rows occupied by one logical line
    _move_up_and_overwrite - Replaces previously rendered terminal rows in place
    _clear_stream_lines - Clears terminal lines above the cursor on a supplied stream
    _normalize_panel_key - Normalizes panel key names across input backends
    _run_panel - Runs a searchable panel through the active overlay or direct terminal fallback
    select_menu - Runs a synchronous list-selection menu
    _tokens_short - Formats token counts compactly
    _short_ago - Formats a timestamp for the sessions menu
    select_session_menu - Runs the searchable session-selection menu
    select_api_model_menu - Runs the searchable model-selection menu
    _panel_menu_direct - Runs a panel menu directly in a terminal stream
"""

import asyncio
import shutil
import sys
import time

from rich.console import Console

from apis.model_catalog import model_group, model_group_order
from config.i18n import t as tr
from config.pinned import get_pinned
from config.pinned import toggle as toggle_pin
from config.themes import t
from session.time import format_relative
from ui._keyreader import drain_keys as _drain_keys
from ui._keyreader import drain_text_keys as _drain_text_keys
from ui._keyreader import raw_mode
from ui.overlays import (
    BOLD,
    DIM,
    RESET,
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
from ui.shell import Shell, get_shell


def _shell_loop():
    """Return the event loop owned by the active shell application"""
    shell = get_shell()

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


def _run_detached(coro):
    """Run a widget synchronously while temporarily detaching the shell singleton"""
    shell = Shell.instance()

    if shell is None:
        app = None
    else:
        app = shell.app

    if app is not None:
        app.renderer.erase()

    out, err = sys.stdout, sys.stderr

    if shell is not None:
        Shell.set_instance(None)

    sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__

    try:
        return _drive_without_loop(coro=coro)
    finally:
        sys.stdout, sys.stderr = out, err

        if shell is not None:
            Shell.set_instance(shell)
            shell.invalidate()


def run_ui_sync(coro):
    """Run a widget coroutine from synchronous code and return its result"""
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None

    if running is not None:
        return _run_detached(coro=coro)

    loop = _shell_loop()

    if loop is not None and loop.is_running():
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    stale = Shell.instance()

    if stale is not None:
        Shell.set_instance(None)

    try:
        return asyncio.run(coro)
    finally:
        if stale is not None:
            Shell.set_instance(stale)


def _format_context_limit(limit: int) -> str:
    """Format a model context limit compactly"""
    if limit >= 1_000_000:
        return f"{limit // 1_000_000}M"

    if limit >= 1000:
        return f"{limit // 1000}K"

    return str(limit)


ROW_INDENT = 4


def cell(value: str, width: int, align: str = "left") -> str:
    """Clip and pad one table cell to a requested width"""
    return pad(s=clip(s=str(value), width=width), width=width, align=align)


def row_avail(width: int, mark: str = "") -> int:
    """Return row width available after the cursor and optional mark"""
    mark_width = 0

    if mark:
        mark_width = cell_width(s=mark) + 1

    return max(4, width - 1 - ROW_INDENT - mark_width)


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

    def __init__(self) -> None:
        """Read the current theme styles into the palette"""
        self.reset = RESET
        self.dim = DIM
        self.bold = BOLD
        self.accent = role_fg(role="accent")
        self.success = role_fg(role="success")
        self.warning = role_fg(role="warning")
        self.muted = role_fg(role="muted")


def row_line(
    cells,
    width: int,
    *,
    selected: bool = False,
) -> str:
    """Render aligned columns through the shared row primitive"""
    return row(
        label=columns(cells=cells, plain=selected),
        selected=selected,
        width=width,
    )


def section_line(
    text: str, width: int, *, right: str = "", bold: bool = False
) -> str:
    """Render a section heading with optional right-aligned text"""
    room = width - ROW_INDENT - 1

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
        rendered_right = f"{DIM}{right}{RESET}"

    return two_column(
        left=paint(text=left, role="accent", bold=True),
        right=rendered_right,
        width=width,
    )


def search_line(
    query: str,
    width: int,
    placeholder: str = "",
    *,
    focused: bool = True,
) -> str:
    """Render a menu search input line"""
    return input_line(
        value=query,
        width=width,
        placeholder=placeholder or "type to search",
        focused=focused,
    )


def overlay_rows(reserve: int = 0) -> int:
    """Return rows available to overlay content"""
    shell = get_shell()

    if shell is not None:
        return max(1, shell.overlay_budget() - reserve)

    return max(1, shutil.get_terminal_size((80, 24)).lines - 8 - reserve)


def render_width(default: int = 100) -> int:
    """Return the current terminal render width"""
    shell = get_shell()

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
    render_fn, hint_text: str, total: int, initial_selected: int, on_key=None
) -> int | None:
    """Run a searchable panel through the active overlay or direct terminal fallback"""
    if get_shell() is None:
        return _panel_menu_direct(
            render_fn=render_fn,
            stream=sys.stderr,
            hint_text=hint_text,
            total=total,
            initial_selected=initial_selected,
            on_key=on_key,
            text_input=True,
        )

    return await panel_menu(
        render_fn=render_fn,
        hint_text=hint_text,
        total=total,
        initial_selected=initial_selected,
        on_key=on_key,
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

    RESET = "\x1b[0m"
    DIM = "\x1b[2m"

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

    BOLD_BLUE = "\x1b[1m" + _hex_to_ansi_fg(t(role="accent"))
    GREEN = _hex_to_ansi_fg(t(role="success"))
    BOLD = "\x1b[1m"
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
                marker = f"{BOLD_BLUE}❯{RESET}"
                text = f"{BG_SELECT}{BOLD}{WHITE} {label}{RESET}"

                if hint:
                    text += f"  {BG_SELECT}{BOLD}{WHITE}{hint}{RESET}"
            else:
                marker = " "
                text = f"  {label}"

                if hint:
                    text += f"  {DIM}{hint}{RESET}"

            if is_active:
                text += f"  {GREEN}◄{RESET}"

            lines.append(f"  {marker}{text}")

        return lines

    if allow_back and allow_forward:
        nav_hint = " · ←→ steps"
    elif allow_back:
        nav_hint = " · ← step"
    elif allow_forward:
        nav_hint = " · → step"
    else:
        nav_hint = ""

    hint_line = f"  {DIM}↑↓ select · enter confirm{nav_hint} · esc cancel{RESET}"

    def _build_content():
        """Build the full synchronous menu frame"""
        parts = []

        if title:
            if "\x1b" in title:
                parts.append(f"  {title}")
            else:
                parts.append(f"  {DIM}{title}{RESET}")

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
) -> int | None:
    """Run the searchable session-selection menu"""
    if not sessions:
        return None

    pinned_ids = get_pinned()
    query = ""

    static: list[tuple[str, str, str, str, str]] = []

    for s in sessions:
        folder = str(s.get("working_dir", "")).rstrip("/").rsplit("/", 1)[-1]
        static.append(
            (
                str(s.get("title", "") or tr(key="menu.untitled_session")),
                _short_ago(ts=s.get("updated_at", 0)),
                f"{s.get('messages', 0)} msg",
                _tokens_short(n=int(s.get("tokens", 0) or 0)),
                folder,
            )
        )

    haystacks = [
        " ".join(str(s.get(k, "")) for k in ("title", "id", "last_model")).casefold()
        for s in sessions
    ]

    def _filtered_order() -> list[int]:
        """Return visible session indices with pinned sessions first"""
        q = query.casefold()
        pinned_pos, rest = [], []

        for i, s in enumerate(sessions):
            if q and q not in haystacks[i]:
                continue

            if s.get("id") in pinned_ids:
                pinned_pos.append(i)
            else:
                rest.append(i)

        return pinned_pos + rest

    order = _filtered_order()
    total = len(order)

    initial_selected = 0

    for pos, orig_idx in enumerate(order):
        if sessions[orig_idx].get("id") == current_id:
            initial_selected = pos
            break

    version = 0
    layout_cache: dict = {}

    def _layout(width: int) -> tuple[int, int, int, int, int]:
        """Return visible session column widths for the current terminal width"""
        key = (width, version)
        cached = layout_cache.get(key)

        if cached is not None:
            return cached

        when_w = msgs_w = tok_w = dir_w = 0

        for i in order:
            _t, when, msgs, tok, folder = static[i]
            when_w = max(when_w, cell_width(s=when))
            msgs_w = max(msgs_w, cell_width(s=msgs))
            tok_w = max(tok_w, cell_width(s=tok))
            dir_w = max(dir_w, cell_width(s=folder))

        dir_w = min(dir_w, 16)
        # Remaining session-title width in terminal cells
        free = width - ROW_INDENT - 1 - 3

        for drop in range(4):
            widths = [when_w, msgs_w, tok_w, dir_w]

            for d in range(drop):
                widths[3 - d] = 0

            used = sum(w + 2 for w in widths if w)

            if free - used >= 18 or drop == 3:
                res = (max(8, min(free - used, 72)), *widths)
                layout_cache[key] = res
                return res

        return (18, when_w, msgs_w, tok_w, dir_w)  # pragma: no cover

    def render_fn(sel: int) -> str:
        """Render the current session-selection frame"""
        pal = Palette()
        width = render_width()
        title_w, when_w, msgs_w, tok_w, dir_w = _layout(width)
        budget = max(3, overlay_rows(reserve=2))
        start, end, above, below = scroll_window(total=total, selected=sel, budget=budget)

        position_label = ""

        if total:
            position_label = f"{sel + 1}/{total}"

        lines = [
            section_line(
                text=tr(key="menu.sessions_title"),
                width=width,
                bold=True,
                right=position_label,
            ),
            search_line(
                query=query,
                width=width,
                placeholder="type to search by title, id or model",
            ),
        ]

        if total == 0:
            lines.append(f"  {pal.dim}{tr(key='common.no_data')}{pal.reset}")
            return "\n".join(lines)

        if above:
            lines.append(more_note(n=above, up=True))

        for pos in range(start, end):
            orig = order[pos]
            title, when, msgs, tok, folder = static[orig]
            sid = sessions[orig].get("id", "")
            is_current = sid == current_id

            if sid in pinned_ids:
                pin_marker = "✱"
            else:
                pin_marker = " "

            if is_current:
                active_marker = "● "
                title_style = pal.success
            else:
                active_marker = "  "
                title_style = ""

            cells = [
                (pin_marker, pal.warning),
                (active_marker, pal.success),
                (cell(value=title, width=title_w), title_style),
            ]

            if when_w:
                cells.append(("  " + cell(value=when, width=when_w, align="right"), pal.dim))

            if msgs_w:
                cells.append(("  " + cell(value=msgs, width=msgs_w, align="right"), pal.dim))

            if tok_w:
                cells.append(("  " + cell(value=tok, width=tok_w, align="right"), pal.dim))

            if dir_w:
                cells.append(("  " + cell(value=folder, width=dir_w), pal.muted))

            lines.append(row_line(cells=cells, width=width, selected=pos == sel))

        if below:
            lines.append(more_note(n=below, up=False))

        return "\n".join(lines)

    def on_key(key: str, sel: int):
        """Handle search and pin keys for the session selector"""
        nonlocal order, query, total, version, pinned_ids
        key = _normalize_panel_key(key=key)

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

        if key == "ctrl-p" and 0 <= sel < len(order):
            sid = sessions[order[sel]].get("id", "")

            if sid:
                toggle_pin(sid=sid)
                pinned_ids = get_pinned()
                return _refilter(0)

            return None

        if len(key) == 1 and key.isprintable():
            query += key
            return _refilter(0)

        return None

    result_pos = await _run_panel(
        render_fn=render_fn,
        hint_text=key_hints(
            ("type", "to search"),
            ("↑↓", "move"),
            ("pgup/pgdn", "page"),
            ("enter", "open"),
            ("^p", "pin"),
            ("esc", "close"),
        ),
        total=total,
        initial_selected=initial_selected,
        on_key=on_key,
    )

    if result_pos is None or not order:
        return None

    return order[min(result_pos, len(order) - 1)]


async def select_api_model_menu(
    api_models: list,
    current_id: str = "",
    provider_name: str = "",
    group_labels: list[str] | None = None,
    title: str = "",
    action_indices: tuple[int, ...] = (),
) -> int | None:
    """Run the searchable model-selection menu"""
    if not api_models:
        return None

    if group_labels is not None:
        groups = group_labels
    else:
        groups = [model_group(name=m.display_name or m.id) for m in api_models]

    static = [
        (
            m.display_name,
            f"${m.input_price:.2f}",
            f"${m.output_price:.2f}",
            _format_context_limit(limit=m.context_window),
            m.id,
        )
        for m in api_models
    ]

    if group_labels is not None:
        haystacks = [
            f"{m.display_name} {m.id} {group_labels[i]}".casefold()
            for i, m in enumerate(api_models)
        ]
    else:
        haystacks = [f"{m.display_name} {m.id}".casefold() for m in api_models]

    if group_labels is not None:
        base_order = list(range(len(api_models)))
    else:
        base_order = sorted(
            range(len(api_models)),
            key=lambda i: (model_group_order(group=groups[i]), api_models[i].display_name),
        )

    query = ""
    order: list[int] = []
    flat: list[int] = []
    flat_group: list[str] = []
    row_of_pos: list[int] = []
    total = 0
    version = 0

    def _rebuild() -> None:
        """Rebuild filtered model order and grouped render rows"""
        nonlocal order, flat, flat_group, row_of_pos, total, version
        q = query.casefold()
        tokens = q.split()
        order = [i for i in base_order if not tokens or all(t in haystacks[i] for t in tokens)]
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
        if api_models[orig].id == current_id:
            initial_selected = pos
            break

    layout_cache: dict = {}

    def _layout(width: int) -> tuple[int, int, int, int, int]:
        """Return visible model column widths for the current terminal width"""
        key = (width, version)
        cached = layout_cache.get(key)

        if cached is not None:
            return cached

        name_w = cell_width(s=tr(key="menu.col_model")) + 2
        in_w = cell_width(s=tr(key="menu.col_input"))
        out_w = cell_width(s=tr(key="menu.col_output"))
        ctx_w = cell_width(s=tr(key="menu.col_context"))
        id_w = cell_width(s=tr(key="menu.col_id"))

        for i in order:
            name, price_in, price_out, ctx, mid = static[i]
            name_w = max(name_w, cell_width(s=name) + 2)
            in_w = max(in_w, cell_width(s=price_in))
            out_w = max(out_w, cell_width(s=price_out))
            ctx_w = max(ctx_w, cell_width(s=ctx))
            id_w = max(id_w, cell_width(s=mid))

        free = width - ROW_INDENT - 1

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

    def render_fn(sel: int) -> str:
        """Render the current model-selection frame"""
        pal = Palette()
        width = render_width()
        name_w, in_w, out_w, ctx_w, id_w = _layout(width)
        budget = max(3, overlay_rows(reserve=3))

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
            menu_title = tr(key="menu.models_for", name=provider_name)
        else:
            menu_title = tr(key="menu.model_title")

        position_label = ""

        if total:
            position_label = f"{sel + 1}/{total}"

        head = [
            section_line(
                text=menu_title,
                width=width,
                bold=True,
                right=position_label,
            ),
            search_line(
                query=query,
                width=width,
                placeholder="type to search by name, id or provider",
            ),
        ]

        if not order:
            head.append(f"  {pal.dim}{tr(key='common.no_data')}{pal.reset}")
            return "\n".join(head)

        cols = [("  " + cell(value=tr(key="menu.col_model"), width=name_w - 2), pal.dim)]

        if in_w:
            cols.append(
                ("  " + cell(value=tr(key="menu.col_input"), width=in_w, align="right"), pal.dim)
            )

        if out_w:
            cols.append(
                ("  " + cell(value=tr(key="menu.col_output"), width=out_w, align="right"), pal.dim)
            )

        if ctx_w:
            cols.append(
                ("  " + cell(value=tr(key="menu.col_context"), width=ctx_w, align="right"), pal.dim)
            )

        if id_w:
            cols.append(("  " + cell(value=tr(key="menu.col_id"), width=id_w), pal.dim))

        head.append(row_line(cells=cols, width=width))

        lines = head

        if above:
            lines.append(more_note(n=above, up=True))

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
                    )
                )
                continue

            name, price_in, price_out, ctx, mid = static[orig]

            if orig in action_indices:
                lines.append(
                    row_line(cells=[(f"  {name}", pal.accent)], width=width, selected=ridx == sel_row)
                )
                continue

            is_current = mid == current_id

            if is_current:
                active_marker = "● "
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

            lines.append(row_line(cells=cells, width=width, selected=ridx == sel_row))

        if below:
            lines.append(more_note(n=below, up=False))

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

        if len(key) == 1 and key.isprintable():
            query += key
            return _refilter(0)

        return None

    result_pos = await _run_panel(
        render_fn=render_fn,
        hint_text=key_hints(
            ("type", "to search"),
            ("↑↓", "move"),
            ("pgup/pgdn", "page"),
            ("enter", "select"),
            ("esc", "close"),
        ),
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
        nav_suffix = " · ←→ steps"
    elif allow_back:
        nav_suffix = " · ← step"
    elif allow_forward:
        nav_suffix = " · → step"
    else:
        nav_suffix = ""

    hint_line = f"  {DIM}{hint_text}{nav_suffix}{RESET}"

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
