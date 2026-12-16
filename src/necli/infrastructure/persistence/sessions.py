import json
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import date, datetime
from datetime import time as day_time
from pathlib import Path
from typing import Any

import necli.infrastructure.providers.model_catalog as app_models
from necli.core.models.session import CompressionBoundary as CompressionRecord
from necli.core.models.session import (
    SessionSearchMatch,
    SessionSearchResult,
    SessionSnapshot,
    SubagentRunArchive,
)
from necli.core.models.usage import accumulate_usage, cache_cost_params, input_cost_with_cache
from necli.core.ports.session_notes import SessionNotesSource
from necli.core.ports.tokens import TokenCounter
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.configuration.paths import safe_child_path
from necli.infrastructure.persistence.atomic import atomic_write_json, sync_directory
from necli.infrastructure.persistence.session_journal import (
    append_events,
    compact_events,
    lock_journal,
    read_events,
    recover_history,
    unapplied_progress,
)
from necli.infrastructure.persistence.session_payloads import SessionPayloads
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.notes import save_session_notes

_SUMMARY_RAW = "_summary_raw"

# Maps a legacy session directory name to per-model subagent usage derived from its
# persisted subagent runs, so summaries saved before per-model accounting skip re-reading history
_subagent_usage_cache: dict[str, dict[str, dict[str, int]]] = {}


def format_local(*, ts: float, short: bool = False) -> str:
    """Format persisted timestamps in the local timezone"""

    if short:
        return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")

    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _cached_pricing(prices: dict[str, tuple[float, float]], model: str) -> tuple[float, float]:
    """Return cached token prices for one batch calculation"""
    price = prices.get(model)

    if price is None:
        price = app_models.get_pricing(model=model)
        prices[model] = price

    return price


def _recalc_model_cost(
    model: str, mdata: dict, prices: dict[str, tuple[float, float]] | None = None
) -> float:
    """Recalculate one model's cost from persisted token counts and current pricing"""
    if prices is None:
        prices = {}

    price_in, price_out = _cached_pricing(prices=prices, model=model)
    inp = mdata.get("input_tokens", 0)
    out = mdata.get("output_tokens", 0)
    cache_read = min(inp, max(0, mdata.get("cache_read_tokens", 0) or 0))
    cache_billed = max(0, mdata.get("cache_read_billed_tokens", 0) or 0)
    billed_input = inp - cache_read + cache_billed
    return billed_input * price_in / 1_000_000 + out * price_out / 1_000_000


def _subagent_journal_usage(*, events: Iterable[dict], position: int, since: float = 0.0, usage: dict[str, dict[str, int]], recorded_runs: set[str] | None = None) -> tuple[int, int]:
    """Merge usage absent from the snapshot and return input and output deltas"""
    input_tokens = 0
    output_tokens = 0

    for event in unapplied_progress(events=events, position=position):
        if event["kind"] != "subagent_usage":
            continue

        if recorded_runs is not None:
            recorded_runs.add(event["run_id"])

        if event["timestamp"] < since:
            continue

        tokens = event["usage"]
        input_tokens += tokens["input_tokens"]
        output_tokens += tokens["output_tokens"]

        if event["model"]:
            accumulate_usage(usage=usage, model=event["model"], **tokens)

    return input_tokens, output_tokens


def _subagent_usage_from_history(data: dict, since: float = 0.0, *, events: Iterable[dict] = ()) -> dict[str, dict[str, int]]:
    """Aggregate recorded worker usage and fall back to legacy run buffers"""
    usage: dict[str, dict[str, int]] = {}
    recorded_runs = set()

    for worker in data.get("subagent_activity", []):
        if "usage_samples" not in worker:
            continue

        recorded_runs.add(worker["run_id"])

        for timestamp, model, tokens in worker["usage_samples"]:
            if timestamp >= since and model:
                accumulate_usage(usage=usage, model=model, **tokens)

    _subagent_journal_usage(events=events, position=data.get("journal_position", 0), since=since, usage=usage, recorded_runs=recorded_runs)
    raw_runs = data.get("subagent_runs", [])

    if not isinstance(raw_runs, list):
        return usage

    for run in raw_runs:
        if not isinstance(run, dict) or run.get("run_id") in recorded_runs:
            continue

        if since and float(run.get("created_at") or 0) < since:
            continue

        for buffer in run.get("buffers", []):
            if not isinstance(buffer, dict):
                continue

            model = str(buffer.get("model_label") or "")

            if not model:
                continue

            accumulate_usage(
                usage=usage, model=model, input_tokens=int(buffer.get("input_tokens") or 0),
                output_tokens=int(buffer.get("output_tokens") or 0), cache_read_tokens=int(buffer.get("cache_read_tokens") or 0),
            )

    return usage


def _legacy_subagent_usage(session_dir: Path, data: dict) -> dict[str, dict[str, int]]:
    """Derive per-model subagent usage for a legacy summary without direct accounting"""

    if not data.get("subagent_input_tokens"):
        return {}

    cached = _subagent_usage_cache.get(session_dir.name)

    if cached is not None:
        return cached

    usage: dict[str, dict[str, int]] = {}
    history_path = session_dir / "history.json"

    try:
        history = json.loads(history_path.read_text(encoding="utf-8"))

        if isinstance(history, dict):
            usage = _subagent_usage_from_history(data=history)
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.debug(f"statistics: subagent usage parse {history_path} failed", exc_info=True)

    _subagent_usage_cache[session_dir.name] = usage
    return usage


def _subagent_usage_cost(
    usage: dict[str, dict[str, int]], prices: dict[str, tuple[float, float]]
) -> float:
    """Calculate the billed cost of per-model subagent usage"""
    total = 0.0

    for model, tokens in usage.items():
        price_in, price_out = _cached_pricing(prices=prices, model=model)
        total += input_cost_with_cache(
            input_tokens=tokens["input_tokens"],
            input_price=price_in,
            cache_read_tokens=tokens["cache_read_tokens"],
        )
        total += tokens["output_tokens"] * price_out / 1_000_000

    return total


def _add_subagent_model_stats(
    stats: dict,
    usage: dict[str, dict[str, int]],
    prices: dict[str, tuple[float, float]],
) -> None:
    """Merge per-model subagent usage into statistics totals"""

    for model, tokens in usage.items():
        if model in ("unknown", ""):
            continue

        price_in, price_out = _cached_pricing(prices=prices, model=model)
        cost = (
            input_cost_with_cache(
                input_tokens=tokens["input_tokens"],
                input_price=price_in,
                cache_read_tokens=tokens["cache_read_tokens"],
            )
            + tokens["output_tokens"] * price_out / 1_000_000
        )
        model_stats = _ensure_model_stats(stats=stats, model=model)
        model_stats["input_tokens"] += tokens["input_tokens"]
        model_stats["cache_read_tokens"] += tokens["cache_read_tokens"]
        model_stats["output_tokens"] += tokens["output_tokens"]
        model_stats["cost"] += cost
        subagent_stats = stats["subagents_by_model"].setdefault(
            model, {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cost": 0.0}
        )
        subagent_stats["input_tokens"] += tokens["input_tokens"]
        subagent_stats["output_tokens"] += tokens["output_tokens"]
        subagent_stats["cache_read_tokens"] += tokens["cache_read_tokens"]
        subagent_stats["cost"] += cost
        stats["subagent_input_tokens"] += tokens["input_tokens"]
        stats["subagent_output_tokens"] += tokens["output_tokens"]
        stats["subagent_cache_read_tokens"] += tokens["cache_read_tokens"]
        stats["subagent_cost"] += cost
        stats["total_input_tokens"] += tokens["input_tokens"]
        stats["total_cache_read_tokens"] += tokens["cache_read_tokens"]
        stats["total_output_tokens"] += tokens["output_tokens"]
        stats["total_cost"] += cost


def _compressed_total_cost(data: dict) -> float:
    """Return the persisted cost of compressed conversation history"""
    stats = data.get("compressed_stats") or {}

    if not isinstance(stats, dict):
        return 0.0

    try:
        return float(stats.get("total_cost") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _decode_subagent_run(*, payloads: SessionPayloads, session_id: str, event: dict) -> SubagentRunArchive:
    """Resolve compact completion metadata without loading worker logs"""
    terminal = event["terminal"]

    if terminal is not None:
        terminal = {**terminal, "buffers": [payloads.decode_mapping(session_id=session_id, data=buffer) for buffer in terminal["buffers"]]}

    return SubagentRunArchive(
        task=payloads.decode_mapping(session_id=session_id, data=event["task"]),
        terminal=terminal,
        telegram=tuple(payloads.reference(session_id=session_id, key=key) for key in event["telegram"]),
    )


def _prepare_history(*, session: Any, directory: Path) -> dict:
    """Store immutable details before taking the journal publication lock"""
    payloads = SessionPayloads(root=directory.parent)
    start = session.active_start_index
    runs = []

    activity = []

    with payloads.batch():
        for run in session.subagent_runs:
            runs.append({**run, "buffers": [payloads.encode_mapping(session_id=session.id, data=buffer, fields={"prompt", "streaming_text", "response_history", "tool_events", "error"}) for buffer in run.get("buffers", [])]})

        for worker in session.subagent_activity:
            if worker.get("finished", False):
                activity.append(payloads.encode_mapping(session_id=session.id, data=worker, fields={"calls"}))
            else:
                activity.append(worker)

        messages = [payloads.encode_message(session_id=session.id, message=message, archive=index < start) for index, message in enumerate(session.messages)]
        tasks = [payloads.encode_mapping(session_id=session.id, data=run, fields={"workers", "results", "phases"}) for run in session.task_runs]

    return {
        "id": session.id,
        "title": session.title,
        "working_dir": session.working_dir,
        "created_at": session.created_at,
        "created": format_local(ts=session.created_at),
        "updated_at": session.updated_at,
        "updated": format_local(ts=session.updated_at),
        "messages": messages,
        "compressions": [compression.to_dict() for compression in session.compressions],
        "compressed_stats": session._compressed_stats,
        # Preserve the provider's exact context estimate across resumed sessions
        "last_provider_input": session.last_provider_input,
        "subagent_input_tokens": session.subagent_input_tokens,
        "subagent_output_tokens": session.subagent_output_tokens,
        "subagent_cache_read_tokens": int(
            getattr(session, "subagent_cache_read_tokens", 0) or 0
        ),
        "subagent_runs": runs,
        "subagent_activity": activity,
        "task_runs": tasks,
        "subagent_usage": session.subagent_usage,
        "journal_position": session.journal_position,
    }


def _save_history(*, session: Any, directory: Path, data: dict) -> None:
    """Publish the manifest and release payloads from the detached aggregate"""
    atomic_write_json(path=directory / "history.json", data=data)
    sync_directory(directory=directory)
    sync_directory(directory=directory.parent)
    payloads = SessionPayloads(root=directory.parent)
    session.messages = [payloads.decode_message(session_id=session.id, data=message) for message in data["messages"]]
    session.subagent_runs = [{**run, "buffers": [payloads.decode_mapping(session_id=session.id, data=buffer) for buffer in run["buffers"]]} for run in data["subagent_runs"]]
    session.subagent_activity = [payloads.decode_mapping(session_id=session.id, data=worker) for worker in data["subagent_activity"]]
    session.task_runs = [payloads.decode_mapping(session_id=session.id, data=run) for run in data["task_runs"]]


def _save_summary(*, session: Any, directory: Path) -> None:
    """Publish compact metadata with the same journal boundary as the history"""
    latest_worker_usage = max(
        (sample[0] for worker in session.subagent_activity for sample in dict.get(worker, "usage_samples", ())),
        default=0.0,
    )
    atomic_write_json(path=directory / "summary.json", data={**session.summary(), "journal_position": session.journal_position, "latest_worker_usage": latest_worker_usage})


def _save_session(session: Any, *, directory: Path, history: dict) -> None:
    """Publish a snapshot and compact only the journal prefix represented in it"""
    try:
        (directory / "attachments").mkdir(exist_ok=True)
        events = list(read_events(directory=directory, include_checkpoint=True))
        _save_history(session=session, directory=directory, data=history)
        _save_summary(session=session, directory=directory)

        if not any(event["kind"] == "message" and event.get("position", 0) > session.journal_position for event in events):
            save_session_notes(session=session, directory=directory)

        sync_directory(directory=directory)
        compact_events(directory=directory, events=events, messages=history["messages"], position=session.journal_position, saved_subagent_runs={run["id"] for run in session.task_runs})
        logger.debug(
            f"session.save: {session.id[:16]} messages={len(session.messages)} "
            f"cost=${session.total_cost:.4f}"
        )
    except Exception as error:
        logger.opt(exception=True).error(f"session.save failed for {session.id}: {error}")
        raise


def _read_archive(*, directory: Path, accounting_only: bool = False) -> tuple[dict, list[dict], os.stat_result]:
    """Capture an archive and committed journal prefix without locking during parsing"""
    with lock_journal(directory=directory):
        with (directory / "history.json").open(mode="rb") as stream:
            published = os.fstat(stream.fileno())
            archive = stream.read()

        events = list(read_events(directory=directory, include_worker_tools=not accounting_only, include_checkpoint=accounting_only))

    return json.loads(s=archive), events, published


def _load_from_dir(session_dir: Path, *, data: dict, events: list[dict], session_factory: Callable, token_counter: TokenCounter, accounting_only: bool = False) -> Any | None:
    """Restore the aggregate from its manifest and a captured journal prefix"""
    history_path = session_dir / "history.json"

    try:
        if not isinstance(data, dict):
            raise ValueError("history root must be a JSON object")

        raw_messages = data.get("messages", [])

        if not isinstance(raw_messages, list) or not all(isinstance(m, dict) for m in raw_messages):
            raise ValueError("history.messages must be a list of objects")

        data = recover_history(events=events, data=data)
        raw_messages = data.get("messages", [])
        raw_compressions = data.get("compressions", [])
    except (json.JSONDecodeError, OSError, ValueError) as error:
        logger.warning(f"session.load: parse error in {history_path}: {error}")
        return None

    # The directory name prevents persisted content from redirecting later saves
    session = session_factory(
        session_id=session_dir.name,
        working_dir=data.get("working_dir", ""),
        pricing=ModelPricingCatalog(),
        token_counter=token_counter,
    )
    session.title = data.get("title", "")
    session.created_at = data.get("created_at", time.time())
    session.updated_at = data.get("updated_at", session.created_at)

    payloads = SessionPayloads(root=session_dir.parent)

    try:
        session.messages = []

        for raw in raw_messages:
            migrated = dict(raw)

            if migrated.get("tokens") is None:
                migrated["tokens"] = token_counter.count(text=migrated.get("content", ""), model=migrated.get("model", ""))

            session.messages.append(payloads.decode_message(session_id=session.id, data=migrated))
    except (KeyError, TypeError, ValueError) as error:
        logger.warning(f"session.load: invalid message in {history_path}: {error}")
        return None

    compressed_stats = data.get("compressed_stats")

    if isinstance(compressed_stats, dict):
        session._compressed_stats = compressed_stats
    else:
        session._compressed_stats = None

    try:
        if not isinstance(raw_compressions, list) or not all(
            isinstance(compression, dict) for compression in raw_compressions
        ):
            raise ValueError("history.compressions must be a list of objects")

        session.compressions = [
            CompressionRecord.from_dict(data=compression) for compression in raw_compressions
        ]
        session.validate_compressions()
    except (KeyError, TypeError, ValueError) as error:
        session.compressions = []
        session.compression_error = str(error)
        logger.warning(
            f"session.load: invalid compression metadata in {history_path}: {error}; "
            "using full archived history"
        )

    if session.compression_error:
        session.last_provider_input = 0
    else:
        session.last_provider_input = int(data.get("last_provider_input") or 0)

    session.subagent_input_tokens = int(data.get("subagent_input_tokens") or 0)
    session.subagent_output_tokens = int(data.get("subagent_output_tokens") or 0)
    session.subagent_cache_read_tokens = int(data.get("subagent_cache_read_tokens") or 0)
    raw_subagent_usage = data.get("subagent_usage", {})

    if isinstance(raw_subagent_usage, dict):
        session.subagent_usage = {
            str(model): {
                "input_tokens": int(tokens.get("input_tokens") or 0),
                "output_tokens": int(tokens.get("output_tokens") or 0),
                "cache_read_tokens": int(tokens.get("cache_read_tokens") or 0),
            }
            for model, tokens in raw_subagent_usage.items()
            if isinstance(tokens, dict)
        }

    session.subagent_activity = []

    if not accounting_only:
        for worker in data.get("subagent_activity", []):
            worker = dict(worker)

            if "journal_position" not in data:
                worker["finished"] = True

            if "completed_calls" not in worker:
                worker["completed_calls"] = sum(call["finished_at"] is not None for call in worker.get("calls", []))

            session.subagent_activity.append(payloads.decode_mapping(session_id=session.id, data=worker))

    position = data.get("journal_position", 0)

    for event in unapplied_progress(events=events, position=position):
        if accounting_only:
            session.add_subagent_usage(model=event["model"], **event["usage"])
        else:
            session.apply_subagent_progress(event=event)

    session.journal_position = max(position, max((event.get("position", 0) for event in events), default=0))
    if not accounting_only:
        session.task_runs = [payloads.decode_mapping(session_id=session.id, data=run) for run in data.get("task_runs", [])]
        raw_subagent_runs = data.get("subagent_runs", [])

        if isinstance(raw_subagent_runs, list):
            session.subagent_runs = [{**run, "buffers": [payloads.decode_mapping(session_id=session.id, data=buffer) for buffer in run.get("buffers", [])]} for run in raw_subagent_runs if isinstance(run, dict)]

        for event in events:
            if event["kind"] == "subagent_run_finished":
                archive = _decode_subagent_run(payloads=payloads, session_id=session.id, event=event)
                session.apply_subagent_archive(task=archive.task, terminal=archive.terminal)
    # Restore unsaved last-response tokens from the final assistant message
    for m in reversed(session.messages):
        if m.role == "assistant":
            if isinstance(m.usage, dict):
                usage = m.usage
            else:
                usage = None

            if usage and (usage.get("input") or usage.get("output")):
                session._last_assistant_tokens = int(usage.get("output") or 0) or m.tokens
            else:
                session._last_assistant_tokens = m.tokens

            break

    return session


def _resolve_session_directory(*, session_id: str, root: Path) -> Path | None:
    """Resolve an exact or unique partial session identifier without reading history"""
    key = session_id.strip()

    if not key or not root.is_dir():
        return None

    session_dir = safe_child_path(base=root, name=key)

    if session_dir is None:
        return None

    if session_dir.is_dir():
        return session_dir

    try:
        dirs = [d for d in root.iterdir() if d.is_dir() and safe_child_path(base=root, name=d.name) == d]
    except OSError:
        logger.debug(f"session.load: cannot list {root}", exc_info=True)
        return None

    matches = [d for d in dirs if d.name.startswith(key)]

    if len(matches) == 1:
        return matches[0]

    if not matches:
        matches = [d for d in dirs if key in d.name]

        if len(matches) == 1:
            return matches[0]

    return None


def _history_context_tokens(data: dict, *, token_counter: TokenCounter) -> int:
    """Estimate active provider context from one persisted history payload"""
    messages = data.get("messages", [])

    if not isinstance(messages, list):
        raise ValueError("history.messages must be a list")

    start = 0
    compression_tokens = 0
    compressions = data.get("compressions", [])

    latest_compression = None

    if isinstance(compressions, list) and compressions:
        try:
            parsed_compressions = [
                CompressionRecord.from_dict(data=compression) for compression in compressions
            ]
            compressed_stats = data.get("compressed_stats")

            if isinstance(compressed_stats, dict):
                legacy_rounds = int(compressed_stats.get("messages") or 0)
            else:
                legacy_rounds = 0

            total_rounds = legacy_rounds + sum(
                1
                for message in messages
                if isinstance(message, dict) and message.get("role") == "user"
            )
            previous_boundary = -1
            previous_round_count = legacy_rounds

            for compression in parsed_compressions:
                matches = [
                    index
                    for index, message in enumerate(messages)
                    if isinstance(message, dict)
                    and message.get("id") == compression.through_message_id
                ]

                if len(matches) != 1:
                    raise ValueError("compression boundary is invalid")

                boundary = matches[0]
                covered_rounds = legacy_rounds + sum(
                    1
                    for message in messages[: boundary + 1]
                    if isinstance(message, dict) and message.get("role") == "user"
                )

                if boundary < previous_boundary:
                    raise ValueError("compression boundaries move backwards")

                if compression.round_count < covered_rounds:
                    raise ValueError("compression round_count is before its boundary")

                if compression.round_count > total_rounds:
                    raise ValueError("compression round_count exceeds history")

                if compression.round_count < previous_round_count:
                    raise ValueError("compression round counts move backwards")

                previous_boundary = boundary
                previous_round_count = compression.round_count

            latest_compression = parsed_compressions[-1]
        except (KeyError, TypeError, ValueError):
            latest_compression = None

    if latest_compression is not None:
        matches = [
            index
            for index, message in enumerate(messages)
            if isinstance(message, dict)
            and message.get("id") == latest_compression.through_message_id
        ]
        start = matches[0] + 1
        context_model = ""

        for message in reversed(messages):
            if not isinstance(message, dict):
                continue

            model = str(message.get("model") or "")

            if model and model != "unknown":
                context_model = model
                break

        compression_tokens = token_counter.count(
            text=latest_compression.summary,
            model=context_model,
        )

    active_tokens = sum(
        int(message.get("tokens") or 0)
        for message in messages[start:]
        if isinstance(message, dict)
        and message.get("role") in ("user", "system", "tool_result", "assistant")
    )
    return active_tokens + compression_tokens


def _get_context_tokens(summary_data: dict, session_dir: Path, *, token_counter: TokenCounter) -> int:
    """Read the best available persisted context token count"""
    ctx = summary_data.get("context_tokens")

    if ctx is not None:
        return ctx

    history_path = session_dir / "history.json"

    if history_path.exists():
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            return _history_context_tokens(data=data, token_counter=token_counter)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            logger.debug(f"_get_context_tokens: read {history_path} failed", exc_info=True)

    return summary_data.get("total_tokens", 0)


def _recalc_summary_total_cost(
    data: dict, prices: dict[str, tuple[float, float]] | None = None
) -> float:
    """Recalculate a persisted summary's total cost"""
    if prices is None:
        prices = {}

    cbm = data.get("cost_by_model") or {}

    if not isinstance(cbm, dict) or not cbm:
        try:
            return float(data.get("total_cost", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    total = _compressed_total_cost(data=data)
    subagent_usage = data.get("subagent_usage")

    if isinstance(subagent_usage, dict) and subagent_usage:
        total += _subagent_usage_cost(usage=subagent_usage, prices=prices)

    for model, mdata in cbm.items():
        if model in ("unknown", ""):
            continue

        total += _recalc_model_cost(model=model, mdata=mdata, prices=prices)

    return total


def _preview_title(content: str) -> str:
    """Normalize message content for use as a title"""
    return " ".join(str(content).split())


def _first_user_message_title(msgs: list, fallback: str) -> str:
    """Use the saved title or derive one from the first user message"""
    if fallback:
        return fallback

    for msg in msgs:
        if msg.get("role") == "user":
            content = _preview_title(content=msg.get("content", ""))

            if content:
                return content

    return fallback


def _read_summary_from_history(session_dir: Path, *, token_counter: TokenCounter, session_factory: Callable) -> dict | None:
    """Derive summary metadata from a persisted history"""
    history_path = session_dir / "history.json"

    if not history_path.exists():
        return None

    try:
        data, events, _ = _read_archive(directory=session_dir, accounting_only=True)

        if not isinstance(data, dict):
            raise ValueError("history root must be a JSON object")

        msgs = data.get("messages", [])

        if not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
            raise ValueError("history.messages must be a list of objects")

        if "journal_position" in data or any(event["kind"] == "subagent_usage" for event in events):
            session = _load_from_dir(session_dir=session_dir, data=data, events=events, session_factory=session_factory, token_counter=token_counter, accounting_only=True)

            if session is None:
                return None

            return _summary_row(session_dir=session_dir, data=session.summary())

        data = recover_history(events=events, data=data)
        msgs = data.get("messages", [])
        compressed_stats = data.get("compressed_stats")

        if isinstance(compressed_stats, dict):
            legacy_messages = int(compressed_stats.get("messages") or 0)
        else:
            legacy_messages = 0

        msg_count = legacy_messages + sum(1 for m in msgs if m.get("role") == "user")
        total_tokens = _history_context_tokens(data=data, token_counter=token_counter)

        models = []
        seen = set()

        for m in msgs:
            mdl = m.get("model", "")

            if mdl and mdl not in seen and mdl != "unknown":
                seen.add(mdl)
                models.append(mdl)

        created = data.get("created_at", 0)
        updated = data.get("updated_at", created)

        if created:
            created_label = format_local(ts=created, short=True)
        else:
            created_label = "—"

        if updated:
            updated_label = format_local(ts=updated, short=True)
        else:
            updated_label = "—"

        if models:
            last_model = models[-1]
        else:
            last_model = ""

        return {
            "id": session_dir.name,
            "title": _first_user_message_title(msgs=msgs, fallback=data.get("title", "")),
            "working_dir": data.get("working_dir", ""),
            "created_at": created,
            "created": created_label,
            "updated_at": updated,
            "updated": updated_label,
            "messages": msg_count,
            "tokens": total_tokens,
            "cumulative_tokens": total_tokens + data.get("subagent_input_tokens", 0) + data.get("subagent_output_tokens", 0),
            "cost": 0.0,
            "models": models,
            "last_model": last_model,
        }
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.debug(f"_read_summary_from_history: parse {history_path} failed", exc_info=True)
        return None


def _summary_row(*, session_dir: Path, data: dict, input_delta: int = 0, output_delta: int = 0, cost_delta: float = 0.0) -> dict:
    """Build one row from summary metadata and unsnapshotted usage"""
    created = data.get("created_at", 0)
    updated = data.get("updated_at", created)
    return {
        "id": session_dir.name,
        "title": str(data.get("title", "")),
        "working_dir": data.get("working_dir", ""),
        "created_at": created,
        "created": data.get("created", format_local(ts=created, short=True)),
        "updated_at": updated,
        "updated": data.get("updated", format_local(ts=updated, short=True)),
        "messages": data.get("messages", 0),
        "tokens": data.get("context_tokens", data.get("total_tokens", 0)),
        "cumulative_tokens": data.get("total_tokens", 0) + data.get("subagent_input_tokens", 0) + data.get("subagent_output_tokens", 0) + input_delta + output_delta,
        "cost": round(float(data.get("total_cost", 0.0) or 0.0) + cost_delta, 8),
        "models": data.get("models", []),
        "last_model": data.get("last_model", ""),
    }


def _read_summary(session_dir: Path, *, events: list[dict], prices: dict[str, tuple[float, float]]) -> dict | None:
    """Read compact session metadata and overlay usage from the journal"""
    summary_path = session_dir / "summary.json"

    if not summary_path.exists():
        return None

    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))

        if not isinstance(data, dict):
            raise ValueError("summary root must be a JSON object")

        journal_usage = {}
        extra_input, extra_output = _subagent_journal_usage(events=events, position=data.get("journal_position", 0), usage=journal_usage)
        extra_cost = _subagent_usage_cost(usage=journal_usage, prices=prices)

        return {
            **_summary_row(session_dir=session_dir, data=data, input_delta=extra_input, output_delta=extra_output, cost_delta=extra_cost),
            _SUMMARY_RAW: data,
            "_journal_cost": extra_cost,
        }
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.debug(f"_read_summary: parse {summary_path} failed", exc_info=True)
        return None


def _enrich_summary(
    info: dict, data: dict, root: Path, *, session_factory: Callable, token_counter: TokenCounter, prices: dict[str, tuple[float, float]] | None = None
) -> None:
    """Add expensive token, cost, and title data to summary metadata"""
    if prices is None:
        prices = {}

    session_dir = root / info["id"]
    info["tokens"] = _get_context_tokens(summary_data=data, session_dir=session_dir, token_counter=token_counter)
    info["cost"] = _recalc_summary_total_cost(data=data, prices=prices) + info["_journal_cost"]

    if str(info.get("title", "")).rstrip().endswith(("...", "\u2026")):
        history = _read_summary_from_history(session_dir=session_dir, token_counter=token_counter, session_factory=session_factory)

        if history and history.get("title"):
            info["title"] = history["title"]


def _summary_needs_history(*, data: dict, events: list[dict]) -> bool:
    """Distinguish usage overlays from missing conversation or snapshot metadata"""
    position = data.get("journal_position", 0)

    for event in events:
        if event["kind"].startswith("subagent_"):
            continue

        if "position" not in event or event["position"] > position:
            return True

    return False


def _list_sessions(*, root: Path, session_factory: Callable, token_counter: TokenCounter, limit: int = 20, fast: bool = False) -> list[dict]:
    """List non-empty persisted sessions with newest activity first"""
    sessions = []

    if not root.exists():
        return sessions

    try:
        session_dirs = list(root.iterdir())
    except OSError:
        logger.debug(f"session.list: cannot list {root}", exc_info=True)
        return sessions

    prices: dict[str, tuple[float, float]] = {}

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue

        try:
            with lock_journal(directory=session_dir):
                events = list(read_events(directory=session_dir, include_worker_tools=False, include_checkpoint=True))
                info = _read_summary(session_dir=session_dir, events=events, prices=prices)
        except (OSError, ValueError):
            logger.debug(f"session.list: cannot read journal in {session_dir}", exc_info=True)
            continue

        if info is None or _summary_needs_history(data=info[_SUMMARY_RAW], events=events):
            info = _read_summary_from_history(session_dir=session_dir, token_counter=token_counter, session_factory=session_factory)

        if info and info.get("messages", 0) > 0:
            sessions.append(info)

    sessions.sort(key=lambda s: s.get("updated_at", s.get("created_at", 0)), reverse=True)

    if limit > 0:
        sessions = sessions[:limit]

    for info in sessions:
        data = info.pop(_SUMMARY_RAW, None)

        if not fast and data is not None:
            _enrich_summary(info=info, data=data, root=root, prices=prices, token_counter=token_counter, session_factory=session_factory)

        info.pop("_journal_cost", None)

    return sessions


def _empty_statistics(days: int | None = None) -> dict:
    """Create an empty statistics result for an optional period"""
    stats: dict = {
        "total_sessions": 0,
        "total_messages": 0,
        "total_input_tokens": 0,
        "total_cache_read_tokens": 0,
        "total_output_tokens": 0,
        "total_cost": 0.0,
        "subagent_input_tokens": 0,
        "subagent_output_tokens": 0,
        "subagent_cache_read_tokens": 0,
        "subagent_cost": 0.0,
        "subagents_by_model": {},
        "by_model": {},
    }

    if days is not None:
        stats["days"] = days

    return stats


def _ensure_model_stats(stats: dict, model: str) -> dict:
    """Return the mutable statistics bucket for one model"""

    if model not in stats["by_model"]:
        stats["by_model"][model] = {
            "sessions": 0,
            "messages": 0,
            "input_tokens": 0,
            "cache_read_tokens": 0,
            "output_tokens": 0,
            "cost": 0.0,
        }

    return stats["by_model"][model]


def _get_period_statistics_from_history(days: int, *, root: Path, usage_iterator: Callable, token_counter: TokenCounter) -> dict:
    """Calculate statistics for recent activity from persisted histories"""
    stats = _empty_statistics(days=days)
    cutoff = time.time() - days * 86400
    prices: dict[str, tuple[float, float]] = {}

    if not root.exists():
        return stats

    try:
        session_dirs = list(root.iterdir())
    except OSError:
        return stats

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue

        summary_path = session_dir / "summary.json"

        try:
            with lock_journal(directory=session_dir):
                if summary_path.exists():
                    summary = json.loads(summary_path.read_text(encoding="utf-8"))
                    updated = max(float(summary.get("updated_at", cutoff) or 0), summary.get("latest_worker_usage", 0))

                    if updated < cutoff and not any(
                        (event["kind"] == "subagent_usage" and event["timestamp"] >= cutoff)
                        or (event["kind"] == "message" and event["metadata"]["updated_at"] >= cutoff)
                        for event in read_events(directory=session_dir, include_worker_tools=False)
                    ):
                        continue
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            logger.debug(f"statistics: parse {summary_path} failed", exc_info=True)

        history_path = session_dir / "history.json"

        if not history_path.exists():
            continue

        try:
            data, events, _ = _read_archive(directory=session_dir, accounting_only=True)

            if not isinstance(data, dict) or not isinstance(data.get("messages", []), list):
                continue

            data = recover_history(events=events, data=data)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            logger.debug(f"statistics: parse {history_path} failed", exc_info=True)
            continue

        period_messages = 0
        period_activity = False
        rows = []
        in_period = []

        for msg in data.get("messages", []):
            if not isinstance(msg, dict):
                continue

            role = str(msg.get("role") or "")
            timestamp = float(msg.get("timestamp") or 0)
            tokens = int(msg.get("tokens") or 0)
            usage = msg.get("usage")

            if not isinstance(usage, dict) or role != "assistant":
                usage = None

            rows.append(
                (
                    msg.get("id"),
                    timestamp,
                    role,
                    tokens,
                    str(msg.get("model") or ""),
                    usage,
                )
            )

            if role == "user" and timestamp >= cutoff:
                period_messages += 1
                period_activity = True
            elif role == "assistant":
                is_in_period = timestamp >= cutoff

                if is_in_period:
                    period_activity = True

                in_period.append(is_in_period)

        raw_compressions = data.get("compressions", [])
        compression_rows = []

        try:
            if not isinstance(raw_compressions, list):
                raise ValueError("history.compressions must be a list")

            for raw_compression in raw_compressions:
                compression = CompressionRecord.from_dict(data=raw_compression)
                compression_rows.append(
                    (
                        compression.round_count,
                        compression.through_message_id,
                        compression.summary,
                    )
                )
        except (KeyError, TypeError, ValueError):
            compression_rows = []
            logger.debug(
                f"statistics: invalid compression metadata in {history_path}",
                exc_info=True,
            )

        compressed_stats = data.get("compressed_stats")

        if isinstance(compressed_stats, dict):
            base_round_count = int(compressed_stats.get("messages") or 0)
        else:
            base_round_count = 0

        try:
            usages = list(
                usage_iterator(
                    rows=rows,
                    compressions=compression_rows,
                    token_counter=token_counter,
                    base_round_count=base_round_count,
                )
            )
        except (TypeError, ValueError):
            logger.debug(
                f"statistics: invalid compression accounting in {history_path}",
                exc_info=True,
            )
            usages = list(
                usage_iterator(
                    rows=rows,
                    token_counter=token_counter,
                    base_round_count=base_round_count,
                )
            )

        flags = iter(in_period)
        session_models = set()
        last_period_model = ""

        for model, input_tokens, output_tokens, usage in usages:
            if not next(flags):
                continue

            if model in ("unknown", ""):
                continue

            price_in, price_out = _cached_pricing(prices=prices, model=model)
            cache_params = cache_cost_params(usage=usage)
            cost = (
                input_cost_with_cache(
                    input_tokens=input_tokens,
                    input_price=price_in,
                    **cache_params,
                )
                + output_tokens * price_out / 1_000_000
            )

            model_stats = _ensure_model_stats(stats=stats, model=model)
            model_stats["input_tokens"] += input_tokens
            model_stats["cache_read_tokens"] += cache_params["cache_read_tokens"]
            model_stats["output_tokens"] += output_tokens
            model_stats["cost"] += cost

            stats["total_input_tokens"] += input_tokens
            stats["total_cache_read_tokens"] += cache_params["cache_read_tokens"]
            stats["total_output_tokens"] += output_tokens
            stats["total_cost"] += cost
            session_models.add(model)
            last_period_model = model

        subagent_usage = _subagent_usage_from_history(data=data, since=cutoff, events=events)

        if not period_activity and not subagent_usage:
            continue

        stats["total_sessions"] += 1
        stats["total_messages"] += period_messages
        _add_subagent_model_stats(stats=stats, usage=subagent_usage, prices=prices)

        for model in session_models:
            stats["by_model"][model]["sessions"] += 1

        if len(session_models) == 1:
            model = next(iter(session_models))
            stats["by_model"][model]["messages"] += period_messages
        elif last_period_model in session_models:
            stats["by_model"][last_period_model]["messages"] += period_messages
        elif session_models:
            per_model = period_messages // len(session_models)

            for model in session_models:
                stats["by_model"][model]["messages"] += per_model

    return stats


def _get_statistics(*, root: Path, session_factory: Callable, usage_iterator: Callable, token_counter: TokenCounter, days: int | None = None) -> dict:
    """Calculate all-time or period session statistics"""

    if days is not None:
        return _get_period_statistics_from_history(days=days, root=root, usage_iterator=usage_iterator, token_counter=token_counter)

    stats = _empty_statistics()
    prices: dict[str, tuple[float, float]] = {}

    if not root.exists():
        return stats

    try:
        session_dirs = list(root.iterdir())
    except OSError:
        return stats

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue

        summary_path = session_dir / "summary.json"

        try:
            with lock_journal(directory=session_dir):
                events = list(read_events(directory=session_dir, include_worker_tools=False, include_checkpoint=True))
                data = None

                if summary_path.exists():
                    data = json.loads(summary_path.read_text(encoding="utf-8"))

                    if not isinstance(data, dict):
                        continue

            if data is None or _summary_needs_history(data=data, events=events):
                if not events:
                    continue

                archive, events, _ = _read_archive(directory=session_dir, accounting_only=True)
                session = _load_from_dir(session_dir=session_dir, data=archive, events=events, session_factory=session_factory, token_counter=token_counter, accounting_only=True)

                if session is None or not session.message_count:
                    continue

                data = {**session.summary(), "journal_position": session.journal_position}
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            logger.debug(f"statistics: parse {summary_path} failed", exc_info=True)
            continue

        stats["total_sessions"] += 1
        stats["total_messages"] += data.get("messages", 0)

        session_models = set()
        session_input = 0
        session_output = 0
        session_total_cost = _compressed_total_cost(data=data)
        cost_by_model = data.get("cost_by_model", {})

        if not isinstance(cost_by_model, dict):
            cost_by_model = {}

        for model, mdata in cost_by_model.items():
            if model in ("unknown", "") or not isinstance(mdata, dict):
                continue

            session_models.add(model)
            m_input = mdata.get("input_tokens", 0)
            m_output = mdata.get("output_tokens", 0)
            session_input += m_input
            session_output += m_output
            m_cost = _recalc_model_cost(model=model, mdata=mdata, prices=prices)
            session_total_cost += m_cost
            model_stats = _ensure_model_stats(stats=stats, model=model)
            model_stats["input_tokens"] += m_input
            model_stats["cache_read_tokens"] += mdata.get("cache_read_tokens", 0)
            model_stats["output_tokens"] += m_output
            model_stats["cost"] += m_cost

        subagent_usage = data.get("subagent_usage")

        if not isinstance(subagent_usage, dict):
            subagent_usage = {model: dict(tokens) for model, tokens in _legacy_subagent_usage(session_dir=session_dir, data=data).items()}

        _subagent_journal_usage(events=events, position=data.get("journal_position", 0), usage=subagent_usage)
        _add_subagent_model_stats(stats=stats, usage=subagent_usage, prices=prices)
        stats["total_cost"] += session_total_cost

        if session_input == 0 and session_output == 0:
            session_input = data.get("input_tokens", 0)
            session_output = data.get("output_tokens", 0)

        stats["total_input_tokens"] += session_input
        stats["total_cache_read_tokens"] += data.get("cache_read_tokens", 0)
        stats["total_output_tokens"] += session_output

        for model in session_models:
            stats["by_model"][model]["sessions"] += 1

        session_msg_count = data.get("messages", 0)

        if len(session_models) == 1:
            m = next(iter(session_models))
            stats["by_model"][m]["messages"] += session_msg_count
        elif session_models:
            last = data.get("last_model", "")

            if last in session_models:
                stats["by_model"][last]["messages"] += session_msg_count
            else:
                per_model = session_msg_count // len(session_models)

                for m in session_models:
                    stats["by_model"][m]["messages"] += per_model

    return stats


def _index_history(*, connection: sqlite3.Connection, history_path: Path) -> None:
    """Index only searchable message fields from one validated archive"""
    data, events, _ = _read_archive(directory=history_path.parent, accounting_only=True)

    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise ValueError("history must contain a messages array")

    data = recover_history(events=events, data=data)
    payloads = SessionPayloads(root=history_path.parent.parent)
    messages = [payloads.decode_message(session_id=history_path.parent.name, data=message) for message in data["messages"]]
    title = _first_user_message_title(msgs=data["messages"], fallback=data.get("title", ""))
    rows = []

    for message in messages:
        if message.role not in {"user", "assistant"}:
            continue

        datetime.fromtimestamp(message.timestamp)
        rows.append((
            history_path.parent.name, title, data.get("working_dir", ""), str(history_path),
            message.id, message.role, message.timestamp, message.content,
            message.content.casefold(),
        ))

    connection.executemany(
        "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows,
    )


def _search_excerpt(*, content: str, position: int) -> str:
    """Map a case-folded match offset back to a bounded original-text excerpt"""
    folded_length = 0
    original_position = 0

    for index, character in enumerate(content):
        folded_length += len(character.casefold())

        if folded_length > position:
            original_position = index
            break

    start = max(0, original_position - 150)
    snippet = content[start:start + 600]

    if start:
        snippet = f"…{snippet}"

    if start + 600 < len(content):
        snippet = f"{snippet}…"

    return snippet


class JsonSessionRepository:
    """Persist snapshots and query existing session JSON histories"""

    def __init__(self, *, root: Path, session_factory: Callable, snapshot_factory: Callable, aggregate_factory: Callable, usage_iterator: Callable, token_counter: TokenCounter):
        """Store the session root and injected aggregate codec operations"""
        self.root = root
        self.session_factory = session_factory
        self.snapshot_factory = snapshot_factory
        self.aggregate_factory = aggregate_factory
        self.usage_iterator = usage_iterator
        self.token_counter = token_counter

    def rename(self, *, session_id: str, user_text: str) -> str:
        """Rename a new session from its first user request"""
        pieces = session_id.split("_")

        if len(pieces) != 3 or len(pieces[0]) != 8 or len(pieces[1]) != 6 or len(pieces[2]) != 6 or not pieces[0].isdecimal() or not pieces[1].isdecimal() or any(char not in "0123456789abcdef" for char in pieces[2]):
            return session_id

        characters = []

        for char in user_text.strip():
            if char.isalnum() or char in "_-":
                characters.append(char)
            else:
                characters.append("_")

        slug = "".join(characters)

        while "__" in slug:
            slug = slug.replace("__", "_")

        slug = slug.strip("_")[:20].rstrip("_") or "chat"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        new_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:4]}"

        while self.location(session_id=new_id).exists():
            new_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:4]}"

        old = self.location(session_id=session_id)

        if old.exists():
            shutil.move(src=str(old), dst=str(self.location(session_id=new_id)))

        return new_id

    def delete(self, *, session_id: str) -> None:
        """Remove a session directory without deleting database files"""
        directory = self.location(session_id=session_id)

        for path in directory.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                raise ValueError(f"Session contains a database file: {path}")

        shutil.rmtree(path=directory)

    def location(self, *, session_id: str, create: bool = False) -> Path:
        """Resolve a safe repository-owned session location"""
        path = safe_child_path(base=self.root, name=session_id)

        if path is None:
            raise ValueError(f"Invalid session id: {session_id!r}")

        if create:
            path.mkdir(parents=True, exist_ok=True)

        return path

    def load(self, *, session_id: str) -> SessionSnapshot | None:
        """Load and migrate an exact or unique partial session identifier"""
        directory = _resolve_session_directory(session_id=session_id, root=self.root)

        if directory is None:
            return None

        history = directory / "history.json"

        while True:
            try:
                data, events, published = _read_archive(directory=directory)
            except FileNotFoundError:
                return None
            except (json.JSONDecodeError, OSError, ValueError) as error:
                logger.warning(f"session.load: parse error in {history}: {error}")
                return None

            session = _load_from_dir(session_dir=directory, data=data, events=events, session_factory=self.session_factory, token_counter=self.token_counter)

            if session is None:
                return None

            if not events:
                return self.snapshot_factory(session=session)

            with lock_journal(directory=directory):
                current = history.stat()

                if (current.st_ino, current.st_mtime_ns) != (published.st_ino, published.st_mtime_ns):
                    continue

                if session.message_count:
                    _save_session(session=session, directory=directory, history=_prepare_history(session=session, directory=directory))

                return self.snapshot_factory(session=session)

    def history_size(self, *, session_id: str) -> int:
        """Estimate stored history bytes from file metadata without opening payloads"""
        directory = _resolve_session_directory(session_id=session_id, root=self.root)

        if directory is None:
            return 0

        size = 0

        for name in ("history.json", "journal.jsonl"):
            path = directory / name

            if path.exists():
                size += path.stat().st_size

        payloads = directory / "payloads"

        if payloads.is_dir():
            size += sum(path.stat().st_size for path in payloads.iterdir() if path.is_file())

        return size

    def save(self, *, snapshot: SessionSnapshot) -> SessionSnapshot:
        """Persist a canonical snapshot and derived summaries"""
        session = self.aggregate_factory(snapshot=snapshot, pricing=ModelPricingCatalog(), token_counter=self.token_counter)
        directory = self.location(session_id=snapshot.session_id)
        if not session.message_count:
            attachments = directory / "attachments"

            if directory.exists() and not (attachments.is_dir() and any(attachments.iterdir())):
                shutil.rmtree(path=directory, ignore_errors=False)
                logger.debug(f"session.save: removed empty session dir {session.id[:16]}")

            return self.snapshot_factory(session=session)

        directory.mkdir(parents=True, exist_ok=True)

        history = _prepare_history(session=session, directory=directory)

        with lock_journal(directory=directory):
            _save_session(session=session, directory=directory, history=history)

        return self.snapshot_factory(session=session)

    def append_subagent_run(self, *, session_id: str, run_id: str, completion: dict) -> SubagentRunArchive:
        """Write immutable logs before atomically checkpointing their references"""
        payloads = SessionPayloads(root=self.root)
        task = payloads.encode_mapping(session_id=session_id, data=completion["task"], fields={"workers", "results", "phases"})
        terminal = completion.get("terminal")

        if terminal is not None:
            terminal = {**terminal, "buffers": [payloads.encode_mapping(session_id=session_id, data=buffer, fields={"prompt", "streaming_text", "response_history", "tool_events", "error"}) for buffer in terminal["buffers"]]}

        telegram = [payloads.write(session_id=session_id, payload=buffer) for buffer in completion.get("telegram", ())]
        event = {"kind": "subagent_run_finished", "run_id": run_id, "task": task, "terminal": terminal, "telegram": telegram}
        self.append_events(session_id=session_id, events=(event,))
        return _decode_subagent_run(payloads=payloads, session_id=session_id, event=event)

    def read_payload(self, *, session_id: str, key: str) -> dict:
        """Read one complete archive detail without retaining it"""
        return SessionPayloads(root=self.root).read(session_id=session_id, key=key)

    def archive_payloads(self, *, session_id: str, payloads: tuple[dict, ...]) -> tuple[str, ...]:
        """Publish immutable archive details before releasing live owners"""
        archive = SessionPayloads(root=self.root)

        with archive.batch():
            return tuple(archive.write(session_id=session_id, payload=payload) for payload in payloads)

    def append_events(self, *, session_id: str, events: tuple[dict, ...]) -> int:
        """Commit a batch to the session journal and return its last sequence"""
        return append_events(directory=self.location(session_id=session_id), events=events)

    def save_notes(self, *, session_id: str, session: SessionNotesSource) -> None:
        """Refresh derived continuity notes without replacing the session snapshot"""
        directory = self.location(session_id=session_id)

        with lock_journal(directory=directory):
            save_session_notes(session=session, directory=directory)

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """List persisted non-empty sessions"""
        return _list_sessions(root=self.root, limit=limit, fast=fast, token_counter=self.token_counter, session_factory=self.session_factory)

    def search(
        self, *, query: str, exclude_session_id: str, date_from: date | None,
        date_to: date | None, limit: int, offset: int,
    ) -> SessionSearchResult:
        """Refresh changed archives in a persistent search index and query one page"""
        try:
            directories = sorted(self.root.iterdir())
        except FileNotFoundError:
            return SessionSearchResult(matches=(), has_more=False, warnings=())

        normalized_query = query.casefold()
        conditions = ["session_id != ?", "instr(folded_content, ?) > 0"]
        parameters: list[Any] = [exclude_session_id, normalized_query]

        if date_from is not None:
            conditions.append("timestamp >= ?")
            parameters.append(datetime.combine(date=date_from, time=day_time.min).timestamp())

        if date_to is not None:
            conditions.append("timestamp <= ?")
            parameters.append(datetime.combine(date=date_to, time=day_time.max).timestamp())

        warnings: list[str] = []

        try:
            with closing(thing=sqlite3.connect(database=self.root / "search.sqlite3", timeout=30)) as connection:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS archives "
                        "(session_id TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, error TEXT)"
                    )
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS messages "
                        "(session_id TEXT, title TEXT, working_dir TEXT, history_path TEXT, "
                        "message_id TEXT, role TEXT, timestamp REAL, content TEXT, folded_content TEXT)"
                    )
                    connection.execute(
                        "CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id)"
                    )
                    cached = {
                        row[0]: row[1:] for row in connection.execute("SELECT * FROM archives")
                    }
                    present = set()

                    for directory in directories:
                        if directory.name == exclude_session_id or not directory.is_dir():
                            continue

                        session_id = directory.name
                        present.add(session_id)
                        history_path = directory / "history.json"

                        try:
                            stat = history_path.stat()
                            modified = stat.st_mtime_ns
                            size = stat.st_size
                            journal_path = directory / "journal.jsonl"

                            if journal_path.exists():
                                journal_stat = journal_path.stat()
                                modified = max(modified, journal_stat.st_mtime_ns)
                                size += journal_stat.st_size

                            signature = (modified, size)

                            if session_id in cached and cached[session_id][:2] == signature:
                                if cached[session_id][2]:
                                    warnings.append(cached[session_id][2])

                                continue

                            connection.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                            error_text = ""

                            try:
                                _index_history(connection=connection, history_path=history_path)
                            except (OSError, ValueError, TypeError, AttributeError, OverflowError) as error:
                                error_text = f"{history_path}: {type(error).__name__}: {error}"
                                warnings.append(error_text)

                            connection.execute(
                                "INSERT OR REPLACE INTO archives VALUES (?, ?, ?, ?)",
                                (session_id, *signature, error_text),
                            )
                        except OSError as error:
                            warnings.append(f"{history_path}: {type(error).__name__}: {error}")
                            connection.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                            connection.execute("DELETE FROM archives WHERE session_id = ?", (session_id,))

                    for session_id in cached.keys() - present - {exclude_session_id}:
                        connection.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                        connection.execute("DELETE FROM archives WHERE session_id = ?", (session_id,))

                rows = connection.execute(
                    "SELECT session_id, title, working_dir, history_path, message_id, role, "
                    "timestamp, content, instr(folded_content, ?) - 1 FROM messages "
                    f"WHERE {' AND '.join(conditions)} "
                    f"ORDER BY timestamp DESC, session_id DESC, message_id DESC LIMIT ? OFFSET ?",
                    [normalized_query, *parameters, limit + 1, offset],
                ).fetchall()
        except sqlite3.Error as error:
            raise OSError(f"Session search index failed: {error}") from error

        return SessionSearchResult(
            matches=tuple(SessionSearchMatch(
                session_id=row[0], title=row[1], working_dir=row[2], history_path=row[3],
                message_id=row[4], role=row[5], timestamp=row[6],
                snippet=_search_excerpt(content=row[7], position=row[8]),
            ) for row in rows[:limit]),
            has_more=len(rows) > limit, warnings=tuple(warnings),
        )

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Calculate persisted usage statistics"""
        return _get_statistics(root=self.root, days=days, session_factory=self.session_factory, usage_iterator=self.usage_iterator, token_counter=self.token_counter)
