from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from rich.console import Console
from rich.text import Text

from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.session import Session
from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.usage import input_cost_with_cache
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.pricing import ModelStatisticsCatalog
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.formatting import format_tokens
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import (
    RESET,
    cell_width,
    clip,
    key_hints,
    more_note,
    pad,
    paint,
    role_bg,
    role_fg,
    scroll_window,
    strip_ansi,
)
from necli.interfaces.shared.formatting import format_cost

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

SECTIONS = ("session", "turns", "history")


def _cell(text: str, width: int, right: bool = False) -> str:
    """Clip and align text within one terminal cell"""
    alignment = "left"

    if right:
        alignment = "right"

    return pad(s=clip(s=text, width=width), width=width, align=alignment)


def _bar_plain(ratio: float, width: int) -> str:
    """Build an unstyled proportional usage bar"""
    ratio = max(0.0, min(float(ratio), 1.0))
    filled = round(width * ratio)

    if ratio > 0 and filled == 0:
        filled = 1

    return current_ui_settings().get(key="menu_icons.bar_filled") * filled + current_ui_settings().get(key="menu_icons.bar_empty") * (width - filled)


def _bar(ratio: float, width: int, *, role: str = "bar_filled") -> str:
    """Build a styled proportional usage bar"""
    plain = _bar_plain(ratio=ratio, width=width)
    filled = plain.count(current_ui_settings().get(key="menu_icons.bar_filled"))
    return f"{role_fg(role=role)}{current_ui_settings().get(key='menu_icons.bar_filled') * filled}{RESET}{ansi_style(name='secondary')}{current_ui_settings().get(key='menu_icons.bar_empty') * (width - filled)}{RESET}"


def _plural(n: int, noun: str) -> str:
    """Format a localized statistic count label"""
    return tr(key=f"stats.count_{noun}", n=n)


def _dur(seconds: float) -> str:
    """Format a duration for statistics output"""
    return format_duration(seconds=seconds, decimal_seconds=True, milliseconds=True)


def _money(cost: float) -> str:
    """Format a statistic cost value"""

    if not cost:
        return "$0"

    return format_cost(cost=cost)


def _body_rows(lines: list[str]) -> list[tuple[str, str]]:
    """Convert rendered lines into selectable body rows"""
    return [(strip_ansi(s=line), line) for line in lines]


@dataclass
class Turn:
    """Store aggregated usage for one user turn"""

    num: int
    ts: float
    prompt: str
    model: str
    prompt_tokens: int
    input_tokens: int
    output_tokens: int
    reasoning: int
    cache_read: int
    cost: float
    wall: float
    replies: int


@dataclass
class Snapshot:
    """Store a stable session-statistics snapshot"""

    title: str = ""
    model: str = ""
    context_used: int = 0
    context_limit: int = DEFAULT_CONTEXT_LIMIT
    billed_input: int = 0
    output: int = 0
    reasoning: int = 0
    cache_read: int = 0
    total_cost: float = 0.0
    subagent_cost: float = 0.0
    subagent_input: int = 0
    subagent_output: int = 0
    subagent_cache_read: int = 0
    elapsed: float = 0.0
    compression_count: int = 0
    turns: list[Turn] = field(default_factory=list)


def _usage_int(msg, key: str) -> int:
    """Read an integer provider-usage field from a message"""
    usage = None

    if isinstance(msg.usage, dict):
        usage = msg.usage

    if not usage:
        return 0

    try:
        return int(usage.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _msg_cost(
    msg,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    usage: dict | None,
    catalog: ModelStatisticsCatalog,
    prices: dict[str, tuple[float, float]] | None = None,
) -> float:
    """Calculate billed assistant cost from normalized usage"""
    if prices is None:
        prices = {}

    name = model or "unknown"
    price = prices.get(name)

    if price is None:
        price = catalog.get_pricing(model=name)
        prices[name] = price

    price_in, price_out = price
    usage = usage or {}
    cost = (
        input_cost_with_cache(
            input_tokens=input_tokens,
            input_price=price_in,
            cache_creation_tokens=_usage_int(msg=msg, key="cache_creation"),
            cache_creation_factor=float(usage.get("cache_creation_factor", 1.25)),
            cache_read_tokens=_usage_int(msg=msg, key="cache_read"),
            cache_read_factor=float(usage.get("cache_read_factor", 0.1)),
        )
        + output_tokens * price_out / 1_000_000
    )
    return cost


def _collect_turns(session: Session, *, catalog: ModelStatisticsCatalog) -> list[Turn]:
    """Aggregate session messages into user turns"""
    turns: list[Turn] = []
    current: Turn | None = None
    assistant_usage = iter(session.assistant_usage())
    prices: dict[str, tuple[float, float]] = {}

    for msg in session.messages:
        if msg.role == "user" and not msg.synthetic:
            current = Turn(
                num=len(turns) + 1,
                ts=msg.timestamp,
                prompt=" ".join((msg.content or "").split()),
                model="",
                prompt_tokens=0,
                input_tokens=0,
                output_tokens=0,
                reasoning=0,
                cache_read=0,
                cost=0.0,
                wall=0.0,
                replies=0,
            )
            turns.append(current)
            continue

        if msg.role != "assistant":
            continue

        model, input_tokens, output_tokens, usage = next(assistant_usage)

        if current is None:
            continue

        cost = _msg_cost(
            msg=msg,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage=usage,
            prices=prices,
            catalog=catalog,
        )
        current.replies += 1
        current.cost += cost
        current.input_tokens += input_tokens
        current.output_tokens += output_tokens
        current.prompt_tokens = max(current.prompt_tokens, input_tokens)
        current.reasoning += _usage_int(msg=msg, key="reasoning")
        current.cache_read += _usage_int(msg=msg, key="cache_read")
        current.model = model or current.model
        current.wall = max(0.0, msg.timestamp - current.ts)

    return turns


def collect(session: Session, active_model: str = "", *, catalog: ModelStatisticsCatalog) -> Snapshot:
    """Build a statistics snapshot for a session"""
    snap = Snapshot()
    snap.title = session.title or session.id
    snap.model = active_model or session.last_model or ""
    snap.context_used = session.context_tokens
    snap.context_limit = catalog.get_context_limit(model=snap.model)
    snap.turns = _collect_turns(session=session, catalog=catalog)

    snap.total_cost = float(session.total_cost or 0.0)
    snap.subagent_cost = float(session.subagent_cost or 0.0)
    snap.billed_input = session.input_tokens
    snap.output = session.output_tokens
    snap.subagent_input = int(getattr(session, "subagent_input_tokens", 0) or 0)
    snap.subagent_output = int(getattr(session, "subagent_output_tokens", 0) or 0)
    snap.reasoning = sum(turn.reasoning for turn in snap.turns)
    snap.cache_read = session.cache_read_tokens
    snap.subagent_cache_read = int(getattr(session, "subagent_cache_read_tokens", 0) or 0)
    snap.elapsed = max(0.0, session.updated_at - session.created_at)
    snap.compression_count = len(session.compressions)
    return snap


@dataclass
class Body:
    """Store rendered section rows and selection metadata"""

    head: list[str] = field(default_factory=list)
    rows: list[tuple[str, str]] = field(default_factory=list)
    foot: list[str] = field(default_factory=list)
    selectable: bool = True


def _overview_wrap(parts: list[str], width: int) -> list[str]:
    """Wrap complete overview metrics without separating their labels and values"""
    lines: list[str] = []
    current = ""
    separator = paint(text=" · ", dim=True)

    for part in parts:
        candidate = part

        if current:
            candidate = current + separator + part

        if current and cell_width(s=candidate) > width:
            lines.append(clip(s=current, width=width))
            current = part
        else:
            current = candidate

    if current:
        lines.append(clip(s=current, width=width))

    return lines


def _overview_usage(snap: Snapshot, width: int) -> list[str]:
    """Render role usage as rows or transpose it when the terminal is narrow"""
    has_subagents = bool(
        snap.subagent_cost
        or snap.subagent_input
        or snap.subagent_output
        or snap.subagent_cache_read
    )
    headers = [
        tr(key="stats.overview_agent"),
        tr(key="stats.overview_input"),
        tr(key="stats.overview_cache"),
        tr(key="stats.col_output"),
    ]
    values = [
        [
            tr(key="stats.metric_main").capitalize(),
            format_tokens(n=snap.billed_input - snap.cache_read),
            format_tokens(n=snap.cache_read),
            format_tokens(n=snap.output),
        ]
    ]

    if has_subagents:
        headers.insert(1, tr(key="stats.col_cost"))
        values[0].insert(1, _money(cost=snap.total_cost - snap.subagent_cost))
        values.append(
            [
                tr(key="stats.metric_subagents").capitalize(),
                _money(cost=snap.subagent_cost),
                format_tokens(n=snap.subagent_input - snap.subagent_cache_read),
                format_tokens(n=snap.subagent_cache_read),
                format_tokens(n=snap.subagent_output),
            ]
        )

    rows = [headers, *values]
    widths = [max(cell_width(s=value) for value in column) for column in zip(*rows, strict=True)]

    if width < 60 or sum(widths) + (len(widths) - 1) * 2 > width:
        rows = [["", tr(key="stats.overview_main_short")]]

        if has_subagents:
            rows[0].append(tr(key="stats.metric_subagents").capitalize())

        for index in range(1, len(headers)):
            rows.append([headers[index], *(values_row[index] for values_row in values)])

        widths = [
            max(cell_width(s=value) for value in column) for column in zip(*rows, strict=True)
        ]

    if sum(widths) + (len(widths) - 1) * 2 > width:
        widths[0] = max(1, width - sum(widths[1:]) - (len(widths) - 1) * 2)
    else:
        numeric_width = max(widths[1:])
        numeric_grid_width = widths[0] + (numeric_width + 2) * (len(widths) - 1)

        if numeric_grid_width <= width:
            widths = [
                widths[0] + width - numeric_grid_width,
                *([numeric_width] * (len(widths) - 1)),
            ]
        else:
            extra, remainder = divmod(width - sum(widths) - (len(widths) - 1) * 2, len(widths))

            for column in range(len(widths)):
                widths[column] += extra

                if column < remainder:
                    widths[column] += 1

    lines = []

    for index, values_row in enumerate(iterable=rows):
        line = "  ".join(
            _cell(text=value, width=column_width, right=column > 0)
            for column, (value, column_width) in enumerate(
                iterable=zip(values_row, widths, strict=True),
            )
        )

        if index == 0:
            line = paint(text=line, dim=True)

        lines.append(line)

    return lines


def _section_session(
    snap: Snapshot,
    width: int,
    *,
    navigation: str = "",
    budget: int | None = None,
) -> Body:
    """Build the framed overview within the available terminal grid"""
    body = Body(selectable=False)
    minimum_width = 44

    if width < minimum_width:
        body.rows = _body_rows(
            lines=[
                clip(
                    s=tr(key="stats.overview_min_width", n=minimum_width), width=max(1, width - 1)
                ),
            ]
        )
        return body

    inner = min(88, width - 6)
    content_width = inner - 4
    total_input = snap.billed_input + snap.subagent_input
    total_tokens = total_input + snap.output + snap.subagent_output
    turns = len(snap.turns)
    cost = paint(text=_money(cost=snap.total_cost), role="accent", bold=True)
    tokens = paint(
        text=tr(key="stats.tokens_count", n=format_tokens(n=total_tokens)),
        bold=True,
    )
    turn_count = _plural(n=turns, noun="turn")
    elapsed = tr(key="stats.overview_elapsed", duration=_dur(seconds=snap.elapsed))
    average = ""

    if turns:
        average = tr(key="stats.overview_cost_turn", cost=_money(cost=snap.total_cost / turns))

    ratio = 0.0
    percent = "—"
    context_size = "—"
    free = "—"

    if snap.context_limit:
        ratio = snap.context_used / snap.context_limit
        percent = f"{ratio * 100:.0f}%"
        context_size = (
            f"{format_tokens(n=snap.context_used)} / {format_tokens(n=snap.context_limit)}"
        )
        free = format_tokens(n=max(0, snap.context_limit - snap.context_used))

    bar_role = "bar_filled"
    warning = ""

    if ratio >= 1:
        bar_role = "error"
        warning = tr(key="stats.overview_context_full")
    elif ratio >= 0.85:
        bar_role = "warning"
        warning = tr(key="stats.overview_context_low")

    context_title = tr(key="stats.metric_context").capitalize()

    if snap.model:
        context_title += f" · {snap.model}"

    context_free = tr(key="stats.overview_context_free", n=free)
    compressions = tr(key="stats.overview_compressions", n=snap.compression_count)
    details = []

    if total_input:
        cache_ratio = (snap.cache_read + snap.subagent_cache_read) / total_input
        details.append(tr(key="stats.overview_cache_share", pct=f"{cache_ratio * 100:.1f}"))

    replies = sum(turn.replies for turn in snap.turns)

    if replies:
        details.append(tr(key="stats.overview_replies", n=replies))

    if snap.reasoning:
        details.append(tr(key="stats.overview_reasoning", n=format_tokens(n=snap.reasoning)))

    usage = _overview_usage(snap=snap, width=content_width)

    if not total_tokens and not snap.total_cost:
        usage = [tr(key="stats.overview_empty"), tr(key="stats.overview_empty_action")]

    frame_title = f"─ {tr(key='stats.title')} "
    top = "  " + paint(
        text="╭" + frame_title + "─" * (inner - cell_width(s=frame_title)) + "╮",
        dim=True,
    )
    bottom = "  " + paint(text="╰" + "─" * inner + "╯", dim=True)
    border = paint(text="│", dim=True)
    divider = paint(text="├" + "─" * inner + "┤", dim=True)
    header = []

    if navigation:
        title = " ".join(snap.title.split())
        title_width = inner - cell_width(s=navigation) - 4
        nav_line = navigation

        if title_width > 4:
            nav_line = pad(s=nav_line, width=inner - title_width - 2)
            nav_line += paint(
                text=_cell(text=title, width=title_width, right=True),
                dim=True,
            )

        header.append(f"{border}{pad(s=nav_line, width=inner)}{border}")

    full = []

    if inner >= 70:
        left_width = (inner - 4) // 2
        right_width = inner - left_width - 1
        left_column = (left_width - 4) // 2
        left = [
            "  "
            + _cell(text=cost, width=left_column)
            + _cell(text=tokens, width=left_width - left_column - 2),
            "  "
            + _cell(text=turn_count, width=left_column)
            + _cell(text=elapsed, width=left_width - left_column - 2),
            "  " + paint(text=average, dim=True),
        ]
        right = [
            "  " + _bar(ratio=ratio, width=right_width - 12, role=bar_role) + "  " + percent,
            "  " + context_size,
            "  " + paint(text=f"{context_free} · {compressions}", dim=True),
        ]
        left_heading = f"─ {tr(key='stats.overview_session')} "
        left_heading += "─" * (left_width - cell_width(s=left_heading))
        right_heading = clip(s=f"─ {context_title} ", width=right_width)
        right_heading += "─" * (right_width - cell_width(s=right_heading))
        full.append(paint(text="├" + left_heading + "┬" + right_heading + "┤", dim=True))

        for left_line, right_line in zip(left, right, strict=True):
            full.append(
                border
                + _cell(text=left_line, width=left_width)
                + border
                + _cell(text=right_line, width=right_width)
                + border
            )

        full.append(paint(text="├" + "─" * left_width + "┴" + "─" * right_width + "┤", dim=True))
    else:
        summary = _overview_wrap(parts=[cost, tokens, turn_count, elapsed], width=content_width)
        full.extend("  " + line for line in summary)

        if average:
            full.append("  " + paint(text=average, dim=True))

        full.append("")
        full.append("  " + paint(text=clip(s=context_title, width=content_width), dim=True))
        full.append(
            "  " + _bar(ratio=ratio, width=content_width - 7, role=bar_role) + "  " + percent
        )
        full.extend(
            "  " + line
            for line in _overview_wrap(
                parts=[context_size, context_free, compressions],
                width=content_width,
            )
        )
        full.append(divider)

    full.extend("  " + line for line in usage)

    if warning:
        full.append("  " + paint(text=warning, role=bar_role))

    if details:
        full.append("")
        full.extend(
            "  " + paint(text=line, dim=True)
            for line in _overview_wrap(
                parts=details,
                width=content_width,
            )
        )

    lines = full
    reserved = len(header) + 2

    if budget is not None and len(lines) + reserved > budget:
        lines = [
            "  " + line
            for line in _overview_wrap(
                parts=[cost, tokens, turn_count, elapsed],
                width=content_width,
            )
        ]
        context = [
            clip(s=context_title, width=max(4, content_width - 12)),
            _bar(ratio=ratio, width=min(16, content_width // 3), role=bar_role) + f" {percent}",
            context_size,
        ]

        if warning:
            context.append(paint(text=warning, role=bar_role))

        lines.extend("  " + line for line in _overview_wrap(parts=context, width=content_width))
        lines.extend("  " + line for line in usage)
        compact_details = [compressions]

        if details:
            compact_details.insert(0, details[0])

        if average:
            compact_details.append(average)

        footer = _overview_wrap(parts=compact_details, width=content_width)

        if len(lines) + len(footer) + reserved <= budget:
            lines.extend("  " + paint(text=line, dim=True) for line in footer)

        if len(lines) + reserved > budget:
            body.rows = _body_rows(
                lines=[
                    clip(s=tr(key="stats.overview_min_height"), width=width - 1),
                ]
            )
            return body

    framed = [top, *("  " + line for line in header)]

    for line in lines:
        if strip_ansi(s=line).startswith("├") or line.startswith(border):
            framed.append("  " + line)
        else:
            framed.append("  " + border + pad(s=line, width=inner) + border)

    framed.append(bottom)
    body.rows = _body_rows(lines=framed)
    return body


def _section_turns(snap: Snapshot, width: int, selected: int) -> Body:
    """Build main-agent turn totals, aligned rows and selected-turn details"""
    body = Body()

    if not snap.turns:
        body.selectable = False
        body.head = [paint(text=tr(key="stats.no_data"), dim=True)]
        return body

    body.head = _overview_wrap(
        parts=[
            paint(text=tr(key="stats.metric_main").capitalize(), dim=True),
            paint(text=_money(cost=sum(turn.cost for turn in snap.turns)), role="accent", bold=True),
            paint(
                text=tr(key="stats.tokens_count", n=format_tokens(
                    n=sum(turn.input_tokens + turn.output_tokens for turn in snap.turns),
                )), bold=True,
            ),
            _plural(n=len(snap.turns), noun="turn"),
        ],
        width=width,
    )
    body.head.append("")
    show_tokens = width >= 54
    number_width = max(2, len(str(snap.turns[-1].num)))
    tokens_width = max(
        cell_width(s=tr(key="stats.metric_tokens")),
        *(cell_width(s=format_tokens(n=turn.input_tokens + turn.output_tokens)) for turn in snap.turns),
    )
    cost_width = max(
        cell_width(s=tr(key="stats.col_cost")),
        *(cell_width(s=_money(cost=turn.cost)) for turn in snap.turns),
    )
    fixed = number_width + cost_width + 4

    if show_tokens:
        fixed += tokens_width + 2

    prompt_width = width - fixed

    def line(number: str, prompt: str, tokens: str, cost: str) -> str:
        """Render one turn table line with right-aligned numeric cells"""
        result = f"{_cell(text=number, width=number_width, right=True)}  {_cell(text=prompt, width=prompt_width)}"

        if show_tokens:
            result += f"  {_cell(text=tokens, width=tokens_width, right=True)}"

        return result + f"  {_cell(text=cost, width=cost_width, right=True)}"

    tokens_label = ""

    if show_tokens:
        tokens_label = tr(key="stats.metric_tokens")

    body.head.append(
        paint(
            text=line(
                number="#", prompt=tr(key="stats.col_prompt"),
                tokens=tokens_label, cost=tr(key="stats.col_cost"),
            ),
            dim=True,
        )
    )

    peak = max((turn.cost for turn in snap.turns), default=0.0)

    for turn in snap.turns:
        tokens = format_tokens(n=turn.input_tokens + turn.output_tokens)
        cost = _money(cost=turn.cost)
        prompt = " ".join(turn.prompt.split()) or "—"
        plain = strip_ansi(s=line(number=str(turn.num), prompt=prompt, tokens=tokens, cost=cost))
        cost_color = ""

        if peak > 0 and turn.cost >= peak * 0.75:
            cost_color = role_fg(role="accent")

        styled = (
            f"{ansi_style(name='secondary')}{_cell(text=str(turn.num), width=number_width, right=True)}{RESET}  "
            f"{_cell(text=prompt, width=prompt_width)}"
        )

        if show_tokens:
            styled += f"  {ansi_style(name='secondary')}{_cell(text=tokens, width=tokens_width, right=True)}{RESET}"

        styled += f"  {cost_color}{_cell(text=cost, width=cost_width, right=True)}{RESET}"
        body.rows.append((plain, styled))

    turn = snap.turns[max(0, min(selected, len(snap.turns) - 1))]
    body.foot.append(paint(text=clip(s=" ".join(turn.prompt.split()) or "—", width=width), bold=True))
    details = [
        turn.model or "—",
        time.strftime("%H:%M", time.localtime(turn.ts)),
        _dur(seconds=turn.wall),
        tr(key="stats.turn_replies", n=turn.replies),
        tr(key="stats.prompt_tokens", n=format_tokens(n=turn.prompt_tokens)),
        f"{current_ui_settings().get(key='symbols.input_tokens')}{format_tokens(n=turn.input_tokens - turn.cache_read)}",
        f"{current_ui_settings().get(key='symbols.output_tokens')}{format_tokens(n=turn.output_tokens)}",
    ]

    if turn.cache_read:
        details.append(tr(key="stats.cached_tokens", n=format_tokens(n=turn.cache_read)))

    body.foot.extend(
        paint(text=line, dim=True) for line in _overview_wrap(parts=details, width=width)
    )
    return body


def _section_history(
    width: int,
    selected: int,
    period: int | None,
    stats: dict,
) -> Body:
    """Build the persisted history section"""
    body = Body()
    title = tr(key="stats.overall")

    if period is not None:
        title = tr(key="stats.last_n_days", n=period)

    if not stats or not stats.get("total_sessions"):
        body.selectable = False
        body.head = [paint(text=title, bold=True), paint(text=tr(key="stats.no_data"), dim=True)]
        return body

    total_tokens = int(stats["total_input_tokens"]) + int(stats["total_output_tokens"])
    body.head = [paint(text=title, bold=True)]
    body.head.extend(_overview_wrap(
        parts=[
            paint(text=_money(cost=stats["total_cost"]), role="accent", bold=True),
            paint(text=tr(key="stats.tokens_count", n=format_tokens(n=total_tokens)), bold=True),
            _plural(n=int(stats["total_sessions"]), noun="session"),
            _plural(n=int(stats["total_messages"]), noun="message"),
        ],
        width=width,
    ))
    body.head.append("")
    model_rows = []

    for model, values in stats["by_model"].items():
        main_values = dict(values)
        subagent_values = stats.get("subagents_by_model", {}).get(model)

        if subagent_values is not None:
            for key in ("input_tokens", "output_tokens", "cost"):
                main_values[key] -= subagent_values[key]

            main_values["cache_read_tokens"] = main_values.get("cache_read_tokens", 0) - subagent_values.get("cache_read_tokens", 0)
            name = f"{tr(key='stats.metric_subagents')}{current_ui_settings().get(key='symbols.separator')}{model}"

            if width < 60:
                name = f"{model}{current_ui_settings().get(key='symbols.separator')}{tr(key='stats.metric_subagents')}"

            model_rows.append((name, subagent_values))

        if main_values["input_tokens"] or main_values["output_tokens"] or main_values["cost"] or main_values.get("sessions"):
            name = f"{tr(key='stats.metric_main')}{current_ui_settings().get(key='symbols.separator')}{model}"

            if width < 60:
                name = f"{model}{current_ui_settings().get(key='symbols.separator')}{tr(key='stats.overview_main_short')}"

            model_rows.append((name, main_values))

    items = sorted(
        model_rows,
        key=lambda item: (
            -float(item[1].get("cost") or 0),
            -(int(item[1].get("input_tokens") or 0) + int(item[1].get("output_tokens") or 0)),
            item[0].casefold(),
        ),
    )

    if not items:
        body.selectable = False
        return body

    total_cost = sum(float(data.get("cost") or 0) for _name, data in items)
    show_share = width >= 60 and total_cost > 0
    tokens_width = max(
        cell_width(s=tr(key="stats.metric_tokens")),
        *(cell_width(s=format_tokens(n=int(data.get("input_tokens") or 0) + int(data.get("output_tokens") or 0))) for _name, data in items),
    )
    cost_width = max(
        cell_width(s=tr(key="stats.col_cost")),
        *(cell_width(s=_money(cost=float(data.get("cost") or 0))) for _name, data in items),
    )
    percent_width = max(4, cell_width(s=tr(key="stats.col_share")))
    name_width = width - tokens_width - cost_width - 4

    if show_share:
        name_width -= percent_width + 2

    def line(name: str, tokens: str, cost: str, percent: str) -> str:
        """Render history cells on the shared numeric grid"""
        result = (
            f"{_cell(text=name, width=name_width)}  {_cell(text=tokens, width=tokens_width, right=True)}"
            f"  {_cell(text=cost, width=cost_width, right=True)}"
        )

        if show_share:
            result += f"  {_cell(text=percent, width=percent_width, right=True)}"

        return result

    body.head.append(paint(
        text=line(
            name=tr(key="stats.col_model"), tokens=tr(key="stats.metric_tokens"),
            cost=tr(key="stats.col_cost"), percent=tr(key="stats.col_share"),
        ), dim=True,
    ))

    for name, data in items:
        model_tokens = int(data.get("input_tokens") or 0) + int(data.get("output_tokens") or 0)
        cost_value = float(data.get("cost") or 0.0)
        share = 0.0

        if total_cost:
            share = cost_value / total_cost

        tokens = format_tokens(n=model_tokens)
        cost = _money(cost=cost_value)
        percent = f"{share * 100:.0f}%"
        plain = strip_ansi(s=line(name=name, tokens=tokens, cost=cost, percent=percent))
        styled = (
            f"{_cell(text=name, width=name_width)}  {ansi_style(name='secondary')}{_cell(text=tokens, width=tokens_width, right=True)}{RESET}"
            f"  {role_fg(role='accent')}{_cell(text=cost, width=cost_width, right=True)}{RESET}"
        )

        if show_share:
            styled += f"  {ansi_style(name='secondary')}{_cell(text=percent, width=percent_width, right=True)}{RESET}"

        body.rows.append((plain, styled))

    name, data = items[max(0, min(selected, len(items) - 1))]
    body.foot.append(paint(text=clip(s=name, width=width), bold=True))
    details = []

    for key, noun in (("sessions", "session"), ("messages", "message")):
        if key in data:
            details.append(_plural(n=int(data[key]), noun=noun))

    details.extend([
        f"{current_ui_settings().get(key='symbols.cache_tokens')}{format_tokens(n=int(data.get('cache_read_tokens') or 0))}",
        f"{current_ui_settings().get(key='symbols.input_tokens')}{format_tokens(n=int(data.get('input_tokens') or 0) - int(data.get('cache_read_tokens') or 0))}",
        f"{current_ui_settings().get(key='symbols.output_tokens')}{format_tokens(n=int(data.get('output_tokens') or 0))}",
    ])
    body.foot.extend(paint(text=line, dim=True) for line in _overview_wrap(parts=details, width=width))
    return body


class StatsOverlay(Overlay):
    """Present session, turn, and history statistics in the shell overlay"""

    def __init__(
        self,
        session: Session,
        period: int | None = None,
        active_model: str = "",
        *, sessions: FrontendSessionService, catalog: ModelStatisticsCatalog, diagnostics: DiagnosticSink,
    ) -> None:
        """Initialize the statistics overlay snapshot and navigation state"""
        super().__init__()
        self._sessions = sessions
        self._diagnostics = diagnostics
        self.snap = collect(session=session, active_model=active_model, catalog=catalog)
        self.periods: list[int | None] = [None, 1, 7, 30]

        if period is not None and period not in self.periods:
            self.periods.insert(1, period)

        self.period = period
        self._stats_cache: dict[int | None, dict] = {}
        self.section = SECTIONS.index("session")
        self.sel = dict.fromkeys(SECTIONS, 0)
        self._page = 1
        self._cache_key: tuple | None = None
        self._cache_text = ""

    def _stats(self) -> dict:
        """Return cached persisted statistics for the selected period"""

        if self.period not in self._stats_cache:
            try:
                self._stats_cache[self.period] = self._sessions.get_statistics(days=self.period)
            except Exception:
                self._diagnostics.record(level="warning", event_name="stats_query_failed", message="Statistics query failed", values={})
                self._stats_cache[self.period] = {}

        return self._stats_cache[self.period]

    @property
    def expand_height(self) -> bool:
        """Give all statistics tabs the same available terminal height"""
        return True

    def _tabs(self, width: int) -> str:
        """Render section tabs for the statistics overlay"""
        selected_bg = role_bg(role="bg_select")
        labels = [tr(key=f"stats.tab_{name}") for name in SECTIONS]
        cells = []

        for index, label in enumerate(labels):
            cell = f"{ansi_style(name='secondary')} {label} {RESET}"

            if index == self.section:
                cell = f"{selected_bg}{ansi_style(name='strong')} {label} {RESET}"

            cells.append(cell)

        navigation = "  ".join(cells)

        return clip(s=f"  {navigation}", width=max(1, width - 1))

    def render(self, width: int) -> str:
        """Render the cached overlay content for the current viewport"""
        name = SECTIONS[self.section]
        owner = current_ui_settings()
        revision = getattr(owner, "appearance_revision", None)
        theme = revision() if callable(revision) else None
        key = (width, self.section, self.sel[name], self.period, id(owner), theme,
               self.shell.overlay_budget() if self.shell is not None else 20)

        if key != self._cache_key:
            self._cache_key = key
            self._cache_text = self._render(width=width)

        return self._cache_text

    def version(self):
        """Return the overlay state used to invalidate shell rendering"""
        name = SECTIONS[self.section]
        return self.section, self.sel[name], self.period

    def _render(self, width: int) -> str:
        """Render the statistics overlay body"""
        budget = 20

        if self.shell is not None:
            try:
                budget = self.shell.overlay_budget()
            except Exception:
                self._diagnostics.record(level="debug", event_name="stats_overlay_budget_failed", message="Statistics overlay budget unavailable", values={})

        name = SECTIONS[self.section]

        if name == "session":
            body = _section_session(
                snap=self.snap, width=width, budget=budget,
                navigation=self._tabs(width=width - 6),
            )
            return "\n".join(styled for _plain, styled in body.rows)

        if width < 44:
            return clip(s=tr(key="stats.overview_min_width", n=44), width=max(1, width - 1))

        inner = min(88, width - 6)
        content_width = inner - 4

        if name == "turns":
            body = _section_turns(snap=self.snap, width=content_width, selected=self.sel[name])
        else:
            body = _section_history(
                width=content_width, selected=self.sel[name], period=self.period, stats=self._stats(),
            )

        available = budget - 4 - len(body.head) - len(body.foot)

        if body.foot:
            available -= 1

        if body.rows and available < 3:
            body.foot = []
            available = budget - 4 - len(body.head)

        if available < 1:
            body.head = [line for line in body.head if line]
            available = budget - 4 - len(body.head)

        if available < 1:
            return clip(s=tr(key="stats.min_height"), width=width - 1)

        self._page = max(1, available - 2)
        selected = 0

        if body.rows:
            selected = max(0, min(self.sel[name], len(body.rows) - 1))

        self.sel[name] = selected
        start, end, above, below = scroll_window(
            total=len(body.rows), selected=selected, budget=available,
        )

        if available < 3 and body.rows:
            start, end, above, below = selected, selected + 1, 0, 0

        frame_title = f"─ {tr(key='stats.title')} "
        top = paint(text="╭" + frame_title + "─" * (inner - cell_width(s=frame_title)) + "╮", dim=True)
        border = paint(text="│", dim=True)
        divider = paint(text="├" + "─" * inner + "┤", dim=True)
        navigation = self._tabs(width=inner)
        title_width = inner - cell_width(s=navigation) - 4

        if title_width > 4:
            metadata = ""

            if body.rows:
                metadata = f"{selected + 1}/{len(body.rows)}"

            if name == "turns":
                title = clip(s=" ".join(self.snap.title.split()), width=title_width - cell_width(s=metadata) - 2)
                metadata = f"{title}  {metadata}"

            navigation = pad(s=navigation, width=inner - title_width - 2)
            navigation += paint(
                text=_cell(text=metadata, width=title_width, right=True), dim=True,
            )

        output = ["  " + top, "  " + border + pad(s=navigation, width=inner) + border, "  " + divider]

        for line in body.head:
            output.append("  " + border + "  " + _cell(text=line, width=content_width) + "  " + border)

        if above:
            output.append("  " + border + _cell(text=more_note(n=above, up=True), width=inner) + border)

        for index in range(start, end):
            plain, styled = body.rows[index]
            rendered = "  " + styled + "  "

            if index == selected and body.selectable:
                rendered = (
                    role_bg(role="bg_select")
                    + paint(text=current_ui_settings().get(key="menu_icons.cursor"), role="accent", bold=True)
                    + role_bg(role="bg_select") + " " + plain + "  " + RESET
                )

            output.append("  " + border + pad(s=rendered, width=inner) + border)

        if below:
            output.append("  " + border + _cell(text=more_note(n=below, up=False), width=inner) + border)

        if body.foot:
            output.append("  " + divider)

            for line in body.foot:
                output.append("  " + border + "  " + _cell(text=line, width=content_width) + "  " + border)

        output.append("  " + paint(text="╰" + "─" * inner + "╯", dim=True))
        return "\n".join(output)

    def hint(self) -> str:
        """Render keyboard hints for the active statistics section"""
        name = SECTIONS[self.section]
        pairs = [("←→", tr(key="stats.hint_section"))]

        if name == "history":
            pairs.extend((("↑↓", tr(key="stats.hint_row")), ("p", tr(key="stats.hint_period"))))
        elif name == "turns":
            pairs.extend(
                (("↑↓", tr(key="stats.hint_row")), ("pgup/pgdn", tr(key="stats.hint_page")))
            )

        pairs.append(("esc", tr(key="stats.hint_close")))
        return key_hints(*pairs)

    def _move(self, delta: int) -> None:
        """Move the selected row within the active statistics section"""
        name = SECTIONS[self.section]
        self.sel[name] = max(0, self.sel[name] + delta)

    def handle_key(self, key: str, event) -> bool:
        """Handle navigation keys for the statistics overlay"""

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
            return True

        if key in ("left", "h"):
            self.section = (self.section - 1) % len(SECTIONS)
        elif key in ("right", "l", "tab"):
            self.section = (self.section + 1) % len(SECTIONS)
        elif key in ("up", "k"):
            self._move(delta=-1)
        elif key in ("down", "j"):
            self._move(delta=1)
        elif key == "pageup":
            self._move(delta=-self._page)
        elif key == "pagedown":
            self._move(delta=self._page)
        elif key == "home":
            self.sel[SECTIONS[self.section]] = 0
        elif key == "end":
            self._move(delta=10_000)
        elif key in ("p", "P") and SECTIONS[self.section] == "history":
            index = 0

            if self.period in self.periods:
                index = self.periods.index(self.period)

            self.period = self.periods[(index + 1) % len(self.periods)]
            self.sel["history"] = 0
        elif len(key) == 1 and key.isdigit() and 1 <= int(key) <= len(SECTIONS):
            self.section = int(key) - 1

        self._cache_key = None
        return True


def _flat(body: Body) -> list[str]:
    """Flatten a rendered body for headless output"""
    prefix = " " * (current_ui_settings().get(key="spacing.stats_gutter") - 1)
    lines = list(body.head)

    for _plain, styled in body.rows:
        line = ""

        if styled:
            line = prefix + styled

        lines.append(line)

    lines.extend(body.foot)
    return lines


def _static_summary(
    session: Session,
    period: int | None,
    active_model: str = "",
    *, sessions: FrontendSessionService, catalog: ModelStatisticsCatalog, diagnostics: DiagnosticSink,
) -> str:
    """Build the headless statistics summary"""
    snap = collect(session=session, active_model=active_model, catalog=catalog)
    width = 78

    try:
        stats = sessions.get_statistics(days=period)
    except Exception:
        diagnostics.record(level="warning", event_name="stats_query_failed", message="Statistics query failed", values={})
        stats = {}

    lines: list[str] = []

    if snap.turns and period is None:
        lines.extend(styled for _plain, styled in _section_session(snap=snap, width=width).rows)
        lines.append("")

    lines.extend(
        _flat(
            body=_section_history(
                width=width,
                selected=0,
                period=period,
                stats=stats,
            )
        )
    )
    return "\n".join(lines)


async def stats_interactive(
    session: Session,
    period: int | None = None,
    active_model: str = "",
    *, sessions: FrontendSessionService, catalog: ModelStatisticsCatalog, diagnostics: DiagnosticSink, shell: Shell | None,
) -> None:
    """Open the statistics overlay or print the headless summary"""
    if shell is None:
        Console().print(
            Text.from_ansi(
                _static_summary(
                    session=session,
                    period=period,
                    active_model=active_model,
                    sessions=sessions, catalog=catalog, diagnostics=diagnostics,
                )
            )
        )
        return

    await shell.run_overlay(
        overlay=StatsOverlay(
            session=session,
            period=period,
            active_model=active_model,
            sessions=sessions, catalog=catalog, diagnostics=diagnostics,
        )
    )
