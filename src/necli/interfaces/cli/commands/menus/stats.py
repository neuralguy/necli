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
from necli.interfaces.cli.ui.formatting import format_cost, format_tokens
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
    row,
    scroll_window,
    section,
    spacer,
    strip_ansi,
)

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


def _bar(ratio: float, width: int) -> str:
    """Build a styled proportional usage bar"""
    plain = _bar_plain(ratio=ratio, width=width)
    filled = plain.count(current_ui_settings().get(key="menu_icons.bar_filled"))
    return f"{role_fg(role='bar_filled')}{current_ui_settings().get(key='menu_icons.bar_filled') * filled}{RESET}{ansi_style(name='secondary')}{current_ui_settings().get(key='menu_icons.bar_empty') * (width - filled)}{RESET}"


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


def _metric_grid(
    metrics: list[tuple[str, str, str]],
    width: int,
    *,
    max_columns: int,
) -> list[str]:
    """Build a compact metric grid for wide statistic sections"""

    if not metrics:
        return []

    inner = max(1, width - current_ui_settings().get(key="spacing.stats_gutter"))
    columns = min(len(metrics), max_columns, max(1, inner // 14))
    column_width = max(1, inner // columns)
    lines: list[str] = []

    for start in range(0, len(metrics), columns):
        chunk = metrics[start : start + columns]
        values = "".join(
            _cell(text=paint(text=value, role=role, bold=True), width=column_width)
            for _label, value, role in chunk
        )
        labels = "".join(
            _cell(text=f"{ansi_style(name='secondary')}{label}{RESET}", width=column_width) for label, _value, _role in chunk
        )
        lines.extend((values, labels))

    return lines


def _inline_metrics(metrics: list[tuple[str, str, str]], width: int) -> list[str]:
    """Build wrapped inline statistic metrics"""
    separator = f"{ansi_style(name='secondary')}{current_ui_settings().get(key='symbols.metric_separator')}{RESET}"
    lines: list[str] = []
    current = ""

    for label, value, role in metrics:
        label = label[:1].upper() + label[1:]
        metric = f"{ansi_style(name='secondary')}{label}{RESET} {paint(text=value, role=role, bold=True)}"
        candidate = metric

        if current:
            candidate = current + separator + metric

        if current and cell_width(s=candidate) > width:
            lines.append(current)
            current = metric
        else:
            current = candidate

    if current:
        lines.append(current)

    return lines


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
        if msg.role == "user":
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
    return snap


@dataclass
class Body:
    """Store rendered section rows and selection metadata"""

    head: list[str] = field(default_factory=list)
    rows: list[tuple[str, str]] = field(default_factory=list)
    foot: list[str] = field(default_factory=list)
    selectable: bool = True


def _section_session(snap: Snapshot, width: int) -> Body:
    """Build the current-session summary section"""
    body = Body(selectable=False)
    total_tokens = snap.billed_input + snap.output + snap.subagent_input + snap.subagent_output
    inner = max(12, width - current_ui_settings().get(key="spacing.stats_gutter"))
    lines = _metric_grid(
        metrics=[
            (tr(key="stats.metric_cost"), _money(cost=snap.total_cost), "accent"),
            (tr(key="stats.metric_tokens"), format_tokens(n=total_tokens), ""),
            (tr(key="stats.tab_turns"), str(len(snap.turns)), ""),
            (tr(key="stats.metric_elapsed"), _dur(seconds=snap.elapsed), ""),
        ],
        width=width,
        max_columns=4,
    )

    lines.append(spacer())
    ratio = 0.0

    if snap.context_limit:
        ratio = snap.context_used / snap.context_limit

    lines.append(
        section(
            title=tr(key="stats.metric_context").upper(),
            right=paint(text=f"{ratio * 100:.0f}%", role="accent", bold=True),
            width=inner,
            indent=0,
        )
    )
    lines.append(_bar(ratio=ratio, width=inner))
    context_free = max(0, snap.context_limit - snap.context_used)
    context_detail = tr(
        key="stats.context_detail",
        used=format_tokens(n=snap.context_used),
        limit=format_tokens(n=snap.context_limit),
        free=format_tokens(n=context_free),
    )
    model_suffix = ""

    if snap.model:
        model_suffix = f"{current_ui_settings().get(key='symbols.metric_separator')}{snap.model}"

    if model_suffix and cell_width(s=context_detail + model_suffix) <= inner:
        context_detail += f"{ansi_style(name='secondary')}{model_suffix}{RESET}"

    lines.append(clip(s=context_detail, width=inner))

    lines.append(spacer())
    column_width = inner

    if inner >= 96:
        column_width = (inner - 4) // 2

    main_lines = [section(title=tr(key="stats.metric_main"), width=column_width, indent=0)]
    usage = [
        (tr(key="stats.metric_cost"), _money(cost=snap.total_cost - snap.subagent_cost), "accent"),
        (tr(key="stats.col_input"), format_tokens(n=snap.billed_input - snap.cache_read), ""),
        (tr(key="stats.col_output"), format_tokens(n=snap.output), ""),
    ]

    if snap.cache_read:
        usage.append((tr(key="stats.metric_cache"), format_tokens(n=snap.cache_read), "success"))

    if snap.reasoning:
        usage.append((tr(key="stats.metric_reasoning"), format_tokens(n=snap.reasoning), ""))

    main_lines.extend(_metric_grid(metrics=usage, width=column_width + current_ui_settings().get(key="spacing.stats_gutter"), max_columns=3))
    subagent_lines = []

    if snap.subagent_cost or snap.subagent_input or snap.subagent_output or snap.subagent_cache_read:
        subagent_lines.append(section(title=tr(key="stats.metric_subagents"), width=column_width, indent=0))
        subagent_lines.extend(
            _metric_grid(
                metrics=[
                    (
                        tr(key="stats.metric_cost"),
                        _money(cost=snap.subagent_cost),
                        "accent",
                    ),
                    (tr(key="stats.col_input"), format_tokens(n=snap.subagent_input - snap.subagent_cache_read), ""),
                    (tr(key="stats.col_output"), format_tokens(n=snap.subagent_output), ""),
                    (tr(key="stats.metric_cache"), format_tokens(n=snap.subagent_cache_read), "success"),
                ],
                width=column_width + current_ui_settings().get(key="spacing.stats_gutter"),
                max_columns=3,
            )
        )

    if inner >= 96 and subagent_lines:
        for index in range(max(len(main_lines), len(subagent_lines))):
            left = ""
            right = ""

            if index < len(main_lines):
                left = main_lines[index]

            if index < len(subagent_lines):
                right = subagent_lines[index]

            lines.append(f"{_cell(text=left, width=column_width)}    {right}")

    else:
        lines.extend(main_lines)

        if subagent_lines:
            lines.append(spacer())
            lines.extend(subagent_lines)

    body.rows = _body_rows(lines=lines)
    return body


def _section_turns(snap: Snapshot, width: int, selected: int) -> Body:
    """Build the current-session turn section"""
    body = Body()

    if not snap.turns:
        body.selectable = False
        body.head.append(section(title=tr(key="stats.no_data"), indent=current_ui_settings().get(key="spacing.stats_gutter") - 1))
        return body

    inner = max(20, width - current_ui_settings().get(key="spacing.stats_gutter"))
    show_tokens = inner >= 54
    number_width = 3
    tokens_width = 0

    if show_tokens:
        tokens_width = 8

    cost_width = 9
    fixed = number_width + 1 + cost_width

    if show_tokens:
        fixed += 1 + tokens_width

    prompt_width = max(8, inner - fixed - 1)

    def line(number: str, prompt: str, tokens: str, cost: str) -> str:
        """Render one turn table line"""
        result = f"{_cell(text=number, width=number_width, right=True)} {_cell(text=prompt, width=prompt_width)}"

        if show_tokens:
            result += f" {_cell(text=tokens, width=tokens_width, right=True)}"

        return result + f" {_cell(text=cost, width=cost_width, right=True)}"

    body.head.append(
        " " * (current_ui_settings().get(key="spacing.stats_gutter") - 1)
        + paint(
            text=f"{tr(key='stats.tab_turns').capitalize()}  {ansi_style(name='secondary')}{len(snap.turns)}{RESET}",
            role="accent",
            bold=True,
        )
    )
    tokens_label = ""

    if show_tokens:
        tokens_label = tr(key="stats.metric_tokens")

    body.head.append(
        section(
            title=line(
                "#",
                tr(key="stats.col_prompt"),
                tokens_label,
                tr(key="stats.col_cost"),
            ),
            indent=current_ui_settings().get(key="spacing.stats_gutter") - 1,
        )
    )

    peak = max((turn.cost for turn in snap.turns), default=0.0)

    for turn in snap.turns:
        tokens = format_tokens(n=turn.input_tokens + turn.output_tokens)
        cost = _money(cost=turn.cost)
        plain = line(str(turn.num), turn.prompt or "—", tokens, cost)
        cost_color = ""

        if peak > 0 and turn.cost >= peak * 0.75:
            cost_color = role_fg(role="accent")

        styled = (
            f"{ansi_style(name='secondary')}{_cell(text=str(turn.num), width=number_width, right=True)}{RESET} "
            f"{_cell(text=turn.prompt or '—', width=prompt_width)}"
        )

        if show_tokens:
            styled += f" {ansi_style(name='secondary')}{_cell(text=tokens, width=tokens_width, right=True)}{RESET}"

        styled += f" {cost_color}{_cell(text=cost, width=cost_width, right=True)}{RESET}"
        body.rows.append((plain, styled))

    turn = snap.turns[max(0, min(selected, len(snap.turns) - 1))]
    lead = " " * (current_ui_settings().get(key="spacing.stats_gutter") - 1) + paint(text=current_ui_settings().get(key="menu_icons.cursor") + " ", role="accent", bold=True)
    body.foot.append(lead + clip(s=turn.prompt or "—", width=width - current_ui_settings().get(key="spacing.stats_gutter") - 2))
    details = [
        turn.model or "—",
        time.strftime("%H:%M", time.localtime(turn.ts)),
        _dur(seconds=turn.wall),
        _plural(n=turn.replies, noun="step"),
        tr(key="stats.prompt_tokens", n=format_tokens(n=turn.prompt_tokens)),
        f"{current_ui_settings().get(key='symbols.output_tokens')}{format_tokens(n=turn.output_tokens)}",
    ]

    if turn.cache_read:
        details.append(tr(key="stats.cached_tokens", n=format_tokens(n=turn.cache_read)))

    body.foot.append(
        section(title=clip(s=current_ui_settings().get(key="symbols.separator").join(details), width=width - current_ui_settings().get(key="spacing.stats_gutter") - 2), indent=current_ui_settings().get(key="spacing.stats_gutter") + 1)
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
        body.head.append(section(title=f"{title}{current_ui_settings().get(key='symbols.separator')}{tr(key='stats.no_data')}", indent=current_ui_settings().get(key="spacing.stats_gutter") - 1))
        return body

    total_tokens = int(stats["total_input_tokens"]) + int(stats["total_output_tokens"])
    body.head.append(" " * (current_ui_settings().get(key="spacing.stats_gutter") - 1) + paint(text=title, role="accent", bold=True))
    body.head.extend(
        " " * (current_ui_settings().get(key="spacing.stats_gutter") - 1) + line
        for line in _metric_grid(
            metrics=[
                (tr(key="stats.metric_cost"), _money(cost=stats["total_cost"]), "accent"),
                (tr(key="stats.metric_tokens"), format_tokens(n=total_tokens), ""),
                (tr(key="stats.col_sessions"), str(stats["total_sessions"]), ""),
                (tr(key="stats.col_msgs"), str(stats["total_messages"]), ""),
            ],
            width=width,
            max_columns=4,
        )
    )
    body.head.append(spacer())

    subagent_input = int(stats.get("subagent_input_tokens", 0))
    subagent_cache = int(stats.get("subagent_cache_read_tokens", 0))
    subagent_output = int(stats.get("subagent_output_tokens", 0))
    subagent_cost = float(stats.get("subagent_cost", 0.0))

    for label, input_tokens, cache_tokens, output_tokens, cost in (
        (tr(key="stats.metric_main"), int(stats["total_input_tokens"]) - subagent_input,
         int(stats.get("total_cache_read_tokens", 0)) - subagent_cache,
         int(stats["total_output_tokens"]) - subagent_output, stats["total_cost"] - subagent_cost),
        (tr(key="stats.metric_subagents"), subagent_input, subagent_cache, subagent_output, subagent_cost),
    ):
        body.head.append(section(title=label, indent=current_ui_settings().get(key="spacing.stats_gutter") - 1))
        body.head.extend(
            " " * (current_ui_settings().get(key="spacing.stats_gutter") - 1) + line
            for line in _inline_metrics(
                metrics=[
                    (tr(key="stats.col_input"), format_tokens(n=input_tokens - cache_tokens), ""),
                    (tr(key="stats.metric_cache"), format_tokens(n=cache_tokens), "success"),
                    (tr(key="stats.col_output"), format_tokens(n=output_tokens), ""),
                    (tr(key="stats.metric_cost"), _money(cost=cost), "accent"),
                ],
                width=max(20, width - current_ui_settings().get(key="spacing.stats_gutter")),
            )
        )

    body.head.append(spacer())
    model_rows = []

    for model, values in stats["by_model"].items():
        main_values = dict(values)
        subagent_values = stats.get("subagents_by_model", {}).get(model)

        if subagent_values is not None:
            for key in ("input_tokens", "output_tokens", "cost"):
                main_values[key] -= subagent_values[key]

            main_values["cache_read_tokens"] = main_values.get("cache_read_tokens", 0) - subagent_values.get("cache_read_tokens", 0)
            model_rows.append((f"{tr(key='stats.metric_subagents')}{current_ui_settings().get(key='symbols.separator')}{model}", subagent_values))

        if main_values["input_tokens"] or main_values["output_tokens"] or main_values["cost"] or main_values.get("sessions"):
            model_rows.append((f"{tr(key='stats.metric_main')}{current_ui_settings().get(key='symbols.separator')}{model}", main_values))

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

    total_cost = sum(float(data.get("cost") or 0) for _name, data in items) or 1.0
    inner = max(20, width - current_ui_settings().get(key="spacing.stats_gutter"))
    show_bar = inner >= 58
    show_share = inner >= 38
    bar_width = 14

    if inner < 78:
        bar_width = 10

    tokens_width = 8
    cost_width = 8
    percent_width = 4
    fixed = 1 + tokens_width + 1 + cost_width

    if show_bar:
        fixed += bar_width + 1

    if show_share:
        fixed += percent_width + 1

    name_width = max(6, min(34, inner - fixed))

    def line(name: str, tokens: str, cost: str, bar: str, percent: str) -> str:
        """Render one model history table line"""
        result = (
            f"{_cell(text=name, width=name_width)} {_cell(text=tokens, width=tokens_width, right=True)}"
            f" {_cell(text=cost, width=cost_width, right=True)}"
        )

        if show_bar:
            result += f" {_cell(text=bar, width=bar_width)}"

        if show_share:
            result += f" {_cell(text=percent, width=percent_width, right=True)}"

        return result

    share_label = ""

    if show_bar:
        share_label = tr(key="stats.col_share")

    body.head.append(
        section(
            title=line(
                tr(key="stats.col_model"),
                tr(key="stats.metric_tokens"),
                tr(key="stats.col_cost"),
                share_label,
                "",
            ),
            indent=current_ui_settings().get(key="spacing.stats_gutter") - 1,
        )
    )

    for name, data in items:
        model_tokens = int(data.get("input_tokens") or 0) + int(data.get("output_tokens") or 0)
        cost_value = float(data.get("cost") or 0.0)
        share = cost_value / total_cost
        tokens = format_tokens(n=model_tokens)
        cost = _money(cost=cost_value)
        percent = f"{share * 100:.0f}%"
        plain = line(name, tokens, cost, _bar_plain(ratio=share, width=bar_width), percent)
        styled = (
            f"{_cell(text=name, width=name_width)} {ansi_style(name='secondary')}{_cell(text=tokens, width=tokens_width, right=True)}{RESET}"
            f" {role_fg(role='accent')}{_cell(text=cost, width=cost_width, right=True)}{RESET}"
        )

        if show_bar:
            styled += f" {_bar(ratio=share, width=bar_width)}"

        if show_share:
            styled += f" {ansi_style(name='secondary')}{_cell(text=percent, width=percent_width, right=True)}{RESET}"

        body.rows.append((plain, styled))

    _name, data = items[max(0, min(selected, len(items) - 1))]
    details = current_ui_settings().get(key="symbols.separator").join(
        (
            _plural(n=int(data.get("sessions") or 0), noun="session"),
            _plural(n=int(data.get("messages") or 0), noun="message"),
            f"{current_ui_settings().get(key='symbols.cache_tokens')}{format_tokens(n=int(data.get('cache_read_tokens') or 0))}",
            f"{current_ui_settings().get(key='symbols.input_tokens')}{format_tokens(n=int(data.get('input_tokens') or 0) - int(data.get('cache_read_tokens') or 0))}",
            f"{current_ui_settings().get(key='symbols.output_tokens')}{format_tokens(n=int(data.get('output_tokens') or 0))}",
        )
    )
    body.foot.append(section(title=clip(s=details, width=width - current_ui_settings().get(key="spacing.stats_gutter")), indent=current_ui_settings().get(key="spacing.stats_gutter") - 1))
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

    def _body(self, width: int) -> Body:
        """Build the currently selected statistics section"""
        name = SECTIONS[self.section]
        selected = self.sel[name]

        if name == "session":
            return _section_session(snap=self.snap, width=width)

        if name == "turns":
            return _section_turns(snap=self.snap, width=width, selected=selected)

        return _section_history(
            width=width,
            selected=selected,
            period=self.period,
            stats=self._stats(),
        )

    def _tabs(self, width: int) -> str:
        """Render section tabs for the statistics overlay"""
        selected_bg = role_bg(role="bg_select")
        title = paint(text=tr(key="stats.title"), role="accent", bold=True)
        labels = [tr(key=f"stats.tab_{name}") for name in SECTIONS]
        cells = []

        for index, label in enumerate(labels):
            cell = f"{ansi_style(name='secondary')} {label} {RESET}"

            if index == self.section:
                cell = f"{selected_bg}{ansi_style(name='strong')} {label} {RESET}"

            cells.append(cell)

        navigation = "  ".join(cells)
        line = f"  {title}   {navigation}"
        return clip(s=line, width=max(1, width - 1))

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

        body = self._body(width=width)
        name = SECTIONS[self.section]

        available = max(1, budget - 2 - len(body.head) - len(body.foot))

        if body.rows and available < 3 and body.foot:
            body.foot = []
            available = max(1, budget - 2 - len(body.head))

        self._page = max(1, available - 1)

        selected = 0

        if body.rows:
            selected = max(0, min(self.sel[name], len(body.rows) - 1))

        self.sel[name] = selected
        start, end, above, below = scroll_window(
            total=len(body.rows), selected=selected, budget=available
        )

        output = [self._tabs(width=width), spacer(), *body.head]

        if above:
            output.append(more_note(n=above, up=True))

        for index in range(start, end):
            plain, styled = body.rows[index]
            picked = index == selected and body.selectable
            rendered = styled

            if picked:
                rendered = plain

            output.append(row(label=rendered, selected=picked, width=width))

        if below:
            output.append(more_note(n=below, up=False))

        output.extend(body.foot)
        return "\n".join(output[: max(1, budget)])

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
        lines.extend(_flat(body=_section_session(snap=snap, width=width)))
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
