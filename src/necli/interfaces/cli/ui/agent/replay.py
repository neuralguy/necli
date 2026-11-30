from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from contextvars import ContextVar
from traceback import format_exception
from typing import Any, Literal

from rich.console import Console, Group
from rich.text import Text
from wcwidth import strip_sequences

import necli.interfaces.cli.ui.agent.tool_view as tool_view
from necli.application.sessions.session import Session
from necli.application.sessions.transcript import (
    message_tool_calls,
    pair_tool_results,
    parse_tool_results,
)
from necli.core.models.archive import ArchivedMapping
from necli.core.models.planning import Plan, PlanStep, StepStatus
from necli.core.models.session import ArchivedMessage, Message
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown
from necli.interfaces.cli.ui.agent.plan_view import render_plan_panel
from necli.interfaces.cli.ui.agent.projection_context import (
    CliAgentProjection,
    get_cli_projection,
    use_cli_projection,
)
from necli.interfaces.cli.ui.agent.render_store import (
    RenderItem,
    RenderStore,
    deserialize_tool_call,
    deserialize_tool_result,
)
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.agent.stream_view import render_reasoning_panel
from necli.interfaces.cli.ui.agent.working_view import _finished_header
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import ansi_24bit, ansi_style
from necli.interfaces.cli.ui.configuration.themes import t as theme
from necli.interfaces.cli.ui.formatting import format_tokens
from necli.interfaces.cli.ui.prompt import separator_fragments
from necli.interfaces.cli.ui.terminal import color_system_for, detect_color_depth
from necli.interfaces.cli.ui.text_layout import visible_width
from necli.interfaces.shared.time import format_local


class _StaticWriter:
    """Route Rich console writes through the shell static-output path"""

    def __init__(self) -> None:
        """Initialize an empty pending write buffer"""
        self._parts: ContextVar[tuple[str, ...]] = ContextVar("replay_static_writer_parts", default=())

    def write(self, text: str) -> int:
        """Append text to the pending write buffer"""
        self._parts.set((*self._parts.get(), text))
        return len(text)

    def flush(self) -> None:
        """Send buffered text through the static output path"""
        parts = self._parts.get()
        if not parts:
            return

        text = "".join(parts)
        self._parts.set(())
        _raw(text=text)

    def isatty(self) -> bool:
        """Report terminal output so Rich keeps terminal rendering enabled"""
        return True

    def fileno(self) -> int:
        """Return the real stdout file descriptor"""
        return sys.__stdout__.fileno()


console = Console(file=_StaticWriter(), force_terminal=True)

# This is a task/context-scoped routing handle, not a process-wide active sink.
_REPLAY_SINK: ContextVar[tuple[Console, io.StringIO] | None] = ContextVar("cli_replay_sink", default=None)


def _diagnose(
    *, event_name: str, message: str, error: Exception | None = None,
    diagnostics: DiagnosticSink | None = None, **values: object,
) -> None:
    """Report failures only to the projection/run that owns this replay."""
    projection = get_cli_projection()
    sink = diagnostics if diagnostics is not None else getattr(projection, "diagnostics", None)
    if sink is None:
        return
    if error is not None:
        values.update(error=str(error), error_type=type(error).__name__, traceback="".join(format_exception(error)))
    sink.record(level="debug", event_name=event_name, message=message, values=values)


def _out() -> Console:
    """Return the active replay console or the default static console"""
    sink = _REPLAY_SINK.get()
    if sink is not None:
        return sink[0]

    return console


def _raw(text: str, *, diagnostics: DiagnosticSink | None = None) -> None:
    """Write raw ANSI text through the replay sink or shell static channel"""
    if not text:
        return

    sink = _REPLAY_SINK.get()
    if sink is not None:
        sink[1].write(text)
        return

    shell = get_shell()

    if shell is not None:
        shell.print_static_raw(text=text)
        return

    try:
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
    except OSError as error:
        _diagnose(event_name='ui.replay.raw_write_failed', message="Raw replay output failed", error=error, diagnostics=diagnostics)


def set_welcome_capture(capture: str, *, projection: CliAgentProjection) -> None:
    """Store the welcome panel on its owning terminal projection."""
    projection.welcome_capture = capture


def _term_width() -> int:
    """Return the current terminal width"""
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 80


def _open_sink(*, emit: bool = True) -> Callable[[], str]:
    """Install a task-local replay sink and restore it even for nested replays."""

    buf = io.StringIO()
    con = Console(
        file=buf,
        force_terminal=True,
        width=_term_width(),
        color_system=_replay_color_system(),
        soft_wrap=False,
    )
    saved_capture = tool_view.get_static_capture()
    token = _REPLAY_SINK.set((con, buf))
    tool_view.set_static_capture(target=con)

    def close() -> str:
        """Restore the previous sink and return the captured text, optionally emitting it"""
        _REPLAY_SINK.reset(token)
        tool_view.set_static_capture(target=saved_capture)
        text = buf.getvalue()

        if emit:
            _raw(text=text)

        return text

    return close


def _replay_color_system() -> str:
    """Resolve the color system used by shell rendering"""
    shell = get_shell()

    if shell is not None:
        return shell.bridge.color_system

    return color_system_for(depth=detect_color_depth())


def clear_terminal(*, diagnostics: DiagnosticSink | None = None) -> None:
    """Clear the visible terminal and scrollback through static output"""
    _raw(text="\x1b[2J\x1b[H\x1b[3J", diagnostics=diagnostics)


def _render_tail(*, store: RenderStore, max_chars: int) -> Iterator[str]:
    """Render whole blocks once, newest first, up to the visible character budget"""
    chars = 0

    for item in reversed(store.items):
        close = _open_sink(emit=False)

        try:
            _replay_items(items=[item])
        finally:
            rendered = close()

        size = len(strip_sequences(text=rendered))

        if not size:
            yield ""
            continue

        if chars and chars + size > max_chars:
            break

        chars += size
        yield rendered

        if chars >= max_chars:
            break


def _write_tail(*, parts: list[str], omitted: int) -> None:
    """Write the welcome, omission notice and selected output in replay order"""
    _replay_welcome()

    if omitted:
        _out().print(Text(tr(key="sh.replay_tail_omitted", count=omitted), style=theme(role="muted")))

    for text in reversed(parts):
        _raw(text=text)


def replay(store: RenderStore, *, expand: bool = False, max_chars: int | None = None) -> None:
    """Rebuild compact or expanded history with an optional visible character budget"""
    if not store.items:
        return

    projection = get_cli_projection()
    previous_replay = bool(projection.replay_active) if projection is not None else False
    tool_view.set_replay_active(active=True)

    try:
        tool_view.set_expanded_preview(active=bool(expand))
        close = _open_sink()
        try:
            if max_chars is None:
                _replay_inner(store=store)
            else:
                parts = list(_render_tail(store=store, max_chars=max_chars))
                _write_tail(parts=parts, omitted=len(store.items) - len(parts))

            _out().print()
        finally:
            close()
    finally:
        tool_view.set_replay_active(active=previous_replay)


async def replay_async(
    store: RenderStore, *, expand: bool = False, max_chars: int | None = None,
    batch_size: int = 8, batch_ms: float = 25.0, redraw: bool = False,
) -> None:
    """Yield between batches and optionally replace the terminal output with the replay"""
    if redraw and max_chars is None:
        raise ValueError("redraw requires a bounded history replay")

    if not store.items and not redraw:
        return
    if batch_size < 1 or batch_ms <= 0:
        raise ValueError("replay batch limits must be positive")

    projection = get_cli_projection()
    previous_replay = bool(projection.replay_active) if projection is not None else False
    tool_view.set_replay_active(active=True)
    try:
        tool_view.set_expanded_preview(active=bool(expand))

        if max_chars is not None:
            total = len(store.items)
            parts = []
            started = time.perf_counter()

            for text in _render_tail(store=store, max_chars=max_chars):
                parts.append(text)

                if not redraw and (len(parts) % batch_size == 0 or (time.perf_counter() - started) * 1000 >= batch_ms):
                    await asyncio.sleep(0)
                    started = time.perf_counter()

            close = _open_sink()

            try:
                if redraw:
                    clear_terminal()
                _write_tail(parts=parts, omitted=total - len(parts))
                _out().print()
            finally:
                close()

            return

        close = _open_sink()
        try:
            _replay_welcome()
        finally:
            close()

        cursor = 0
        while cursor < len(store.items):
            close = _open_sink()
            try:
                started = time.perf_counter()
                count = 0
                while cursor < len(store.items) and count < batch_size:
                    _replay_items([store.items[cursor]])
                    cursor += 1
                    count += 1
                    if (time.perf_counter() - started) * 1000 >= batch_ms:
                        break
                if cursor >= len(store.items):
                    _out().print()
            finally:
                close()
            if cursor < len(store.items):
                await asyncio.sleep(0)
    finally:
        tool_view.set_replay_active(active=previous_replay)


def _replay_inner(store: RenderStore) -> None:
    """Replay all persisted render items in order"""
    _replay_welcome()
    _replay_items(store.items)


def _replay_items(items: list[RenderItem]) -> None:
    """Replay a contiguous history batch, retaining per-item diagnostics."""
    for item in items:
        try:
            _replay_item(
                item=item,
                show_tool_combined=tool_view.show_tool_combined,
                show_command=tool_view.show_command,
                render_md_panel=tool_view.render_md_panel,
            )
        except (KeyError, TypeError, ValueError) as error:
            _diagnose(
                event_name='ui.replay.item_failed', message="Replay item could not be rendered",
                error=error, kind=item.kind,
            )


def _replay_item(
    item: RenderItem,
    show_tool_combined: Callable[..., None],
    show_command: Callable[..., None],
    render_md_panel: Callable[..., Any],
) -> None:
    """Replay one persisted render item"""
    kind = item.kind

    if kind == "raw_console":
        return

    p = item.payload

    if isinstance(p, ArchivedMapping):
        p = p.materialize()

    if kind == "history_omitted":
        _out().print(Text(tr(key="sh.history_omitted", count=p["count"]), style=theme(role="muted")))
        return

    if kind == "user":
        text = p.get("text", "")

        if text:
            _out().print()

            _print_user_line(
                text=text,
                status=p.get("status", ""),
                time_str=p.get("time", ""),
            )

        return

    if kind == "assistant":
        text = p.get("text", "")

        if not text.strip():
            return

        _out().print()
        _out().print(
            render_md_panel(
                text=text,
                subtitle=p.get("subtitle", ""),
                message_num=int(p.get("message_num") or 0),
            )
        )
        return

    if kind == "tool":
        call_d = p.get("call")
        result_d = p.get("result")
        subtitle = p.get("subtitle", "")

        if not call_d:
            return

        _out().print()
        call = deserialize_tool_call(d=call_d)
        result = None

        if result_d:
            result = deserialize_tool_result(d=result_d)

        if result is None:
            show_command(
                cmd=call.command,
                tool_name=call.tool_name,
                args=call.args,
                subtitle=subtitle,
            )
        else:
            show_tool_combined(call=call, result=result, subtitle=subtitle)

        return

    if kind == "scan_group":
        pairs = []

        for pair in p.get("pairs") or []:
            if not isinstance(pair, dict) or not pair.get("call") or not pair.get("result"):
                continue

            pairs.append(
                (
                    deserialize_tool_call(d=pair["call"]),
                    deserialize_tool_result(d=pair["result"]),
                )
            )

        if pairs:
            _out().print()
            tool_view.show_scan_combined(pairs=pairs)

        return

    if kind == "command_only":
        call_d = p.get("call")

        if not call_d:
            return

        _out().print()
        call = deserialize_tool_call(d=call_d)
        show_command(
            cmd=call.command,
            tool_name=call.tool_name,
            args=call.args,
            subtitle=p.get("subtitle", ""),
        )
        return

    if kind == "reasoning":
        text = p.get("text", "")
        _replay_reasoning(text=text)
        return

    if kind == "plan":
        plan = p.get("plan") or {}
        _replay_plan(plan=plan, focus_index=p.get("focus_index"))
        return

    if kind == "worked":
        label = p.get("label", "")

        if label:
            _out().print()
            _out().print(f"[{ui_for_render().get(path='styles.timer')}]{ui_for_render().get(path='symbols.timer')} {label}[/]")

        return

    if kind == "working":
        elapsed = float(p.get("elapsed", 0.0) or 0.0)
        calls = int(p.get("calls", 0) or 0)
        ai_requests = int(p.get("ai_requests", 0) or 0)
        outcome = str(p.get("outcome") or "worked")
        has_split_tokens = "input_tokens" in p or "output_tokens" in p
        cache_read_tokens = int(p.get("cache_read_tokens", 0) or 0)
        input_tokens = int(p.get("input_tokens", 0) or 0)
        output_tokens = int(p.get("output_tokens", 0) or 0)

        if not output_tokens and not has_split_tokens:
            output_tokens = int(p.get("tokens", 0) or 0)

        output_prefix = ""

        if p.get("output_estimated") or not has_split_tokens:
            output_prefix = "~"

        _out().print()
        header = _finished_header(elapsed=elapsed, outcome=outcome, model=p.get("model", ""))
        subagent_input = int(p.get("subagent_input_tokens", 0))
        subagent_output = int(p.get("subagent_output_tokens", 0))
        subagent_cache = int(p.get("subagent_cache_read_tokens", 0))
        subagent_requests = int(p.get("subagent_ai_requests", 0))
        subagent_calls = int(p.get("subagent_calls", 0))
        has_subagents = bool(subagent_requests or subagent_calls or subagent_input or subagent_output or subagent_cache)

        if has_subagents:
            details = Text(ui_for_render().get(path="symbols.summary_branch"), style=theme(role="dim_text"))
            details.append(f"{tr(key='status.main')} ", style=theme(role="fg_primary"))
        else:
            details = Text(
                "  " + ui_for_render().get(path="symbols.summary_prefix").rstrip() + " ",
                style=theme(role="dim_text"),
            )

        details.append(f"{ai_requests} {ui_for_render().get(path='symbols.requests')}", style=theme(role="fg_primary"))
        details.append(ui_for_render().get(path="symbols.separator"), style=ui_for_render().get(path="styles.secondary"))
        details.append(f"{calls} {ui_for_render().get(path='symbols.calls')}", style=theme(role="fg_primary"))
        details.append(ui_for_render().get(path="symbols.separator"), style=ui_for_render().get(path="styles.secondary"))
        details.append(f"{ui_for_render().get(path='symbols.cache_tokens')}{format_tokens(n=cache_read_tokens)}", style=theme(role="fg_primary"))
        details.append(" ", style=ui_for_render().get(path="styles.secondary"))
        details.append(f"{ui_for_render().get(path='symbols.input_tokens')}{format_tokens(n=input_tokens - cache_read_tokens)}", style=theme(role="fg_primary"))
        details.append(" ", style=ui_for_render().get(path="styles.secondary"))
        details.append(f"{ui_for_render().get(path='symbols.output_tokens')}{output_prefix}{format_tokens(n=output_tokens)}", style=theme(role="fg_primary"))
        _out().print(header)
        _out().print(details)

        if has_subagents:
            _out().print(Text(
                f"{ui_for_render().get(path='symbols.summary_last')}{tr(key='status.subagents')} {subagent_requests} "
                f"{ui_for_render().get(path='symbols.requests')}"
                f"{ui_for_render().get(path='symbols.separator')}{subagent_calls} "
                f"{ui_for_render().get(path='symbols.calls')}"
                f"{ui_for_render().get(path='symbols.separator')}{ui_for_render().get(path='symbols.cache_tokens')}{format_tokens(n=subagent_cache)} "
                f"{ui_for_render().get(path='symbols.input_tokens')}{format_tokens(n=subagent_input - subagent_cache)} {ui_for_render().get(path='symbols.output_tokens')}{format_tokens(n=subagent_output)}",
                style=theme(role="fg_primary"),
            ))

        return

    if kind == "compressed":
        tool_view.print_block(renderable=_compression_marker(
            summary=p.get("summary", ""), timestamp=p.get("timestamp") or item.ts, width=_term_width(),
        ))
        return


def _compression_marker(*, summary: str, timestamp: float, width: int) -> Group:
    """Build the timestamped marker and full Markdown summary"""
    return Group(
        Text(ui_for_render().get(path="symbols.horizontal") * width, style=theme(role="muted")),
        Text(
            f"{ui_for_render().get(path='symbols.compressed')} {tr(key='sh.compressed')}"
            f"{ui_for_render().get(path='symbols.separator')}{format_local(ts=timestamp).rsplit(' ', 1)[-1]}",
            style=f"{ui_for_render().get(path='styles.strong')} {theme(role='warning')}",
        ),
        ResponseMarkdown(summary),
        Text(ui_for_render().get(path="symbols.horizontal") * width, style=theme(role="muted")),
        Text(""),
    )


def _render_compression_marker(*, summary: str, timestamp: float, width: int, color_system: str | None) -> str:
    """Render the complete marker without accessing terminal output"""
    buffer = io.StringIO()
    output = Console(file=buffer, width=width, force_terminal=True, color_system=color_system, soft_wrap=False)
    output.print(_compression_marker(summary=summary, timestamp=timestamp, width=width))
    return buffer.getvalue()


async def print_compressed_marker(*, summary: str) -> float:
    """Prepare live compression scrollback off the terminal event loop"""
    timestamp = time.time()
    shell = get_shell()

    if shell is None:
        tool_view.print_block(renderable=_compression_marker(summary=summary, timestamp=timestamp, width=_term_width()))
        return timestamp

    rendered = await asyncio.to_thread(
        _render_compression_marker, summary=summary, timestamp=timestamp,
        width=_term_width(), color_system=_replay_color_system(),
    )
    shell.print_block_raw(text=rendered)
    return timestamp


def print_session_history(
    session: Session, store: RenderStore | None = None,
    *, projection: CliAgentProjection | None = None,
) -> RenderStore:
    """Build and render all visible persisted session messages"""
    history_store = build_session_render_store(session=session)

    if store is not None:
        store.items = history_store.items
        store.archive_session = history_store.archive_session
        history_store = store

    scope = use_cli_projection(projection=projection) if projection is not None else nullcontext()
    with scope:
        replay(store=history_store, expand=False)
    return history_store


async def print_session_history_async(
    session: Session, store: RenderStore | None = None,
    *, projection: CliAgentProjection | None = None, start_index: int | Literal["tail"] | None = 0,
) -> RenderStore:
    """Restore selected dialogue or clear replay state without printing history"""
    if start_index is None:
        if store is not None:
            store.clear()
            return store

        return RenderStore()

    if start_index == "tail":
        start_index = session_history_tail_start(session=session)

    history_store = build_session_render_store(session=session, start_index=start_index)

    if store is not None:
        store.items = history_store.items
        store.archive_session = history_store.archive_session
        history_store = store
    scope = use_cli_projection(projection=projection) if projection is not None else nullcontext()
    with scope:
        await replay_async(store=history_store, expand=False)
    return history_store


def _history_text_size(*, value: object) -> int:
    """Estimate structured replay text without serializing or tokenizing it"""
    if isinstance(value, str):
        return len(value)

    if isinstance(value, dict):
        return sum(_history_text_size(value=item) for item in value.values())

    if isinstance(value, list):
        return sum(_history_text_size(value=item) for item in value)

    return 0


def _message_history_size(*, message: Message) -> int:
    """Estimate visible message text without counting duplicated payloads"""
    if isinstance(message, ArchivedMessage):
        message = Message.from_dict(d=message.to_dict())

    if message.role == "assistant":
        return len(message.content) + len(message.reasoning)

    if message.role == "user":
        if getattr(message, "synthetic", False) or message.content.startswith("[BACKGROUND WORK FINISHED]"):
            return 0

        return len(message.content)

    if message.role == "tool_call":
        if message.tool_calls:
            return _history_text_size(value=message.tool_calls)

        return len(message.content)

    if message.role in {"tool_result", "background_result"}:
        size = 0

        if message.role == "background_result":
            size += _history_text_size(value=message.tool_calls)

        if message.tool_results:
            for result in message.tool_results:
                record = result.get("execution_record", {}).get("result", result)
                size += _history_text_size(value=record.get("output", ""))
                size += _history_text_size(value=record.get("data", {}))

            return size

        return size + len(message.content)

    if message.role == "worked":
        return len(message.content)

    return 0


def session_history_tail_start(*, session: Session, max_chars: int = 1_000_000) -> int:
    """Select a soft text-budget tail and retain its preceding tool invocations"""
    start = len(session.messages)
    size = 0

    for index in range(len(session.messages) - 1, -1, -1):
        message_size = _message_history_size(message=session.messages[index])

        if size + message_size > max_chars and start < len(session.messages):
            break

        size += message_size
        start = index

    needed: set[str] = set()
    legacy_result = False

    for index in range(len(session.messages) - 1, start - 1, -1):
        message = session.messages[index]

        if message.role == "user":
            needed.clear()
            legacy_result = False
        elif message.role == "tool_result":
            results = message.tool_results

            if results:
                for result in results:
                    record = result.get("execution_record", {}).get("result", result)
                    call_id = record.get("source_call_id", "")

                    if call_id:
                        needed.add(call_id)
                    else:
                        legacy_result = True
            else:
                legacy_result = True
        elif message.role == "tool_call":
            for call in message_tool_calls(message=message):
                needed.discard(call.id)

            legacy_result = False

    if needed or legacy_result:
        for index in range(start - 1, -1, -1):
            message = session.messages[index]

            if message.role == "user":
                break

            if message.role != "tool_call":
                continue

            start = index

            for call in message_tool_calls(message=message):
                needed.discard(call.id)

            if not needed:
                break

    return start


def build_session_render_store(session: Session, *, start_index: int = 0) -> RenderStore:
    """Reconstruct replay events from visible persisted session messages"""
    store = RenderStore()

    if session.latest_compression is not None:
        store.archive_session = session

    pending_calls: list[ToolCall] = []

    if start_index:
        store.add(kind="history_omitted", payload={"count": start_index})

    for index in range(start_index, len(session.messages)):
        message = session.messages[index]
        content = message.content

        if message.role == "assistant":
            if message.reasoning:
                store.add_reasoning(text=message.reasoning)

            if content.strip():
                store.add_assistant_block(text=content)

            continue

        if not content.strip() and not message.tool_calls and not message.tool_results:
            continue

        if message.role == "user":
            if getattr(message, "synthetic", False) or content.startswith("[BACKGROUND WORK FINISHED]"):
                continue

            _flush_pending(pending_calls=pending_calls, store=store)
            store.add_user(text=content)
            continue

        if message.role == "worked":
            store.add(kind="working", payload=json.loads(content))
            continue

        if message.role == "tool_call":
            pending_calls.extend(message_tool_calls(message=message))
            continue

        if message.role not in {"tool_result", "background_result"}:
            continue

        pairs: list[tuple[ToolCall, ToolResult]] = []

        if message.tool_results:
            results = [
                deserialize_tool_result(d=result.get("execution_record", {}).get("result", result))
                for result in message.tool_results
            ]
        else:
            results = parse_tool_results(text=content)

        if message.role == "background_result":
            calls = message_tool_calls(message=message)
        else:
            calls = pending_calls

        pairs = pair_tool_results(pending_calls=calls, results=results)

        _append_tool_pairs(store=store, pairs=pairs)

    _flush_pending(pending_calls=pending_calls, store=store)
    return store


def _append_tool_pairs(
    store: RenderStore,
    pairs: list[tuple[ToolCall, ToolResult]],
) -> None:
    """Append tool pairs while combining multiple read and grep calls"""
    scans = [(call, result) for call, result in pairs if call.tool_name in {"read", "grep"}]

    for call, result in pairs:
        if call.tool_name == "finish":
            continue

        if len(scans) >= 2 and call.tool_name in {"read", "grep"}:
            continue

        store.add_tool(call=call, result=result)

    if len(scans) >= 2:
        store.add_scan_group(pairs=scans)


def _flush_pending(pending_calls: list[ToolCall], store: RenderStore) -> None:
    """Append native tool calls that have no matching result"""
    for call in pending_calls:
        if call.tool_name == "finish":
            continue

        store.add_command_only(call=call)

    pending_calls.clear()


def _replay_welcome() -> None:
    """Replay the cached welcome panel"""
    projection = get_cli_projection()
    capture = None if projection is None else projection.welcome_capture
    if not capture:
        return

    if not capture.endswith("\n"):
        capture += "\n"

    _raw(text=capture)


def _print_user_line(text: str, status: str = "", time_str: str = "") -> None:
    """Render one submitted user input line"""
    try:
        width = os.get_terminal_size().columns
    except OSError:
        width = 80

    def _vw(s: str) -> int:
        """Return the visible terminal-cell width of one string"""
        return visible_width(s=s)

    if status:
        styles = {
            "class:separator": theme(role="muted"),
            "class:status-text": theme(role="fg_primary"),
            "class:bar-filled": theme(role="accent"),
            "class:bar-empty": theme(role="muted"),
        }
        line = Text()

        for style_class, fragment in separator_fragments(status_text=status):
            line.append(
                fragment,
                style=styles.get(style_class, theme(role="muted")),
            )

        _out().print(line)
    else:
        _out().print(Text(ui_for_render().get(path="symbols.horizontal") * width, style=theme(role="muted")))

    mode_prefix = ui_for_render().get(path="symbols.mode_agent") + ui_for_render().get(path="symbols.echo_suffix")
    bg = theme(role="bg_input")
    bg_seq = ""

    if isinstance(bg, str) and bg.startswith("#") and len(bg) == 7:
        r, g, b = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
        bg_seq = f"48;2;{r};{g};{b}"

    foreground = ansi_24bit(color=theme(role="fg_primary"))
    rows: list[str] = []

    if bg_seq:
        rows.append(f"\033[{bg_seq}m{' ' * width}\033[0m\n")
    else:
        rows.append(f"{' ' * width}\n")

    for index, input_line in enumerate(text.split("\n")):
        prefix = ""

        if index == 0:
            prefix = mode_prefix

        filled = prefix + input_line
        padding = max(0, width - _vw(filled))
        body = filled + " " * padding

        if bg_seq:
            rows.append(f"{ansi_style(name='strong')}\033[{foreground};{bg_seq}m{body}\033[0m\n")
        else:
            rows.append(f"{ansi_style(name='strong')}\033[{foreground}m{body}\033[0m\n")

    if time_str:
        time_padding = " " * max(0, width - _vw(time_str))
        timestamp_color = ansi_24bit(color=theme(role="dim_alt"))

        if bg_seq:
            rows.append(f"\033[{timestamp_color};{bg_seq}m{time_padding}{time_str}\033[0m\n")
        else:
            rows.append(f"\033[{timestamp_color}m{time_padding}{time_str}\033[0m\n")

    _raw(text="".join(rows))


def _replay_reasoning(text: str) -> None:
    """Render persisted raw reasoning text"""
    if not text.strip():
        return

    _out().print()
    _out().print(render_reasoning_panel(text=text))


def _replay_plan(plan: dict, focus_index: object | None = None) -> None:
    """Render one persisted plan snapshot"""
    steps: list[PlanStep] = []

    for step_data in plan.get("steps") or []:
        status_str = step_data.get("status", "pending")

        try:
            status = StepStatus(status_str)
        except ValueError:
            _diagnose(event_name='ui.replay.invalid_plan_status', message="Invalid replay plan status", status=repr(status_str))
            status = StepStatus.PENDING

        steps.append(
            PlanStep(
                title=step_data.get("title", ""),
                status=status,
            )
        )

    p = Plan(goal=plan.get("goal", ""), steps=steps)

    if not p.steps:
        return

    idx = None

    try:
        if focus_index is not None:
            idx = int(focus_index)
    except (TypeError, ValueError):
        _diagnose(event_name='ui.replay.invalid_plan_focus', message="Invalid replay plan focus index", focus_index=repr(focus_index))

    _out().print()
    _out().print(render_plan_panel(plan=p, focus_index=idx, ui=tool_view._render_dependencies()[0]))
