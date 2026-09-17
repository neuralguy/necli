"""Persist session histories and provide session summaries and statistics

Constants:
    _SUMMARY_RAW: Carries raw summary data between fast reads and local enrichment

Functions:
    _recalc_model_cost: Recalculates one model's cost from persisted token counts and current pricing
    _compressed_total_cost: Reads the persisted cost of compressed conversation history
    _save_history: Writes a session's complete history
    _save_summary: Writes a session's derived summary
    save: Persists a non-empty session and removes storage for an empty session
    _load_from_dir: Loads and validates a session from its storage directory
    load: Resolves an exact or unique partial session identifier and loads it
    _history_context_tokens: Estimates active provider context from persisted history
    _get_context_tokens: Reads the best available persisted context token count
    _recalc_summary_total_cost: Recalculates a persisted summary's total cost
    _preview_title: Normalizes message content for use as a title
    _first_user_message_title: Selects the first non-empty user message as a title
    _read_summary_from_history: Derives summary metadata from a persisted history
    _read_summary: Reads summary metadata from a session directory
    _enrich_summary: Adds expensive token, cost, and title data to summary metadata
    list_sessions: Lists non-empty persisted sessions with newest activity first
    _empty_statistics: Creates an empty statistics result for an optional period
    _ensure_model_stats: Returns the mutable statistics bucket for one model
    _get_period_statistics_from_history: Calculates statistics for recent activity from histories
    get_statistics: Calculates all-time or period session statistics
"""

import json
import shutil
import time
from pathlib import Path

import apis.model_catalog as app_models
import config
from config.atomic import atomic_write_json
from config.logger import logger
from config.paths import safe_child_path
from session.compression import CompressionRecord
from session.message import Message
from session.notes import save_session_notes
from session.session import Session, iter_assistant_usage
from session.time import format_local
from session.tokens import count_tokens

_SUMMARY_RAW = "_summary_raw"


def _recalc_model_cost(model: str, mdata: dict) -> float:
    """Recalculate one model's cost from persisted token counts and current pricing"""
    price_in, price_out = app_models.get_pricing(model=model)
    inp = mdata.get("input_tokens", 0)
    out = mdata.get("output_tokens", 0)
    cache_read = min(inp, max(0, mdata.get("cache_read_tokens", 0) or 0))
    cache_billed = max(0, mdata.get("cache_read_billed_tokens", 0) or 0)
    billed_input = inp - cache_read + cache_billed
    return billed_input * price_in / 1_000_000 + out * price_out / 1_000_000


def _compressed_total_cost(data: dict) -> float:
    """Return the persisted cost of compressed conversation history"""
    stats = data.get("compressed_stats") or {}

    if not isinstance(stats, dict):
        return 0.0

    try:
        return float(stats.get("total_cost") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _save_history(session: Session) -> None:
    """Write a session's complete history to its storage directory"""
    data = {
        "id": session.id,
        "title": session.title,
        "working_dir": session.working_dir,
        "created_at": session.created_at,
        "created": format_local(ts=session.created_at),
        "updated_at": session.updated_at,
        "updated": format_local(ts=session.updated_at),
        "messages": [m.to_dict() for m in session.messages],
        "compressions": [compression.to_dict() for compression in session.compressions],
        "compressed_stats": session._compressed_stats,
        # Preserve the provider's exact context estimate across resumed sessions
        "last_provider_input": session.last_provider_input,
        "subagent_input_tokens": session.subagent_input_tokens,
        "subagent_output_tokens": session.subagent_output_tokens,
    }
    path = session.dir / "history.json"
    atomic_write_json(path=path, data=data)


def _save_summary(session: Session) -> None:
    """Write a session's derived summary to its storage directory"""
    path = session.dir / "summary.json"
    atomic_write_json(path=path, data=session.summary())


def save(session: Session) -> None:
    """Persist a non-empty session and remove storage for an empty session"""

    if session.message_count == 0:
        if session.dir.exists():
            shutil.rmtree(path=session.dir, ignore_errors=False)
            logger.debug(f"session.save: removed empty session dir {session.id[:16]}")

        return

    session.ensure_dir()

    try:
        _save_history(session=session)
        _save_summary(session=session)
        save_session_notes(session=session)
        logger.debug(
            f"session.save: {session.id[:16]} messages={len(session.messages)} "
            f"cost=${session.total_cost:.4f}"
        )
    except Exception as error:
        logger.opt(exception=True).error(f"session.save failed for {session.id}: {error}")
        raise


def _load_from_dir(session_dir: Path) -> Session | None:
    """Load and validate a session from its storage directory"""
    history_path = session_dir / "history.json"

    if not history_path.exists():
        logger.warning(f"session.load: no history.json in {session_dir}")
        return None

    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))

        if not isinstance(data, dict):
            raise ValueError("history root must be a JSON object")

        raw_messages = data.get("messages", [])

        if not isinstance(raw_messages, list) or not all(isinstance(m, dict) for m in raw_messages):
            raise ValueError("history.messages must be a list of objects")

        raw_compressions = data.get("compressions", [])
    except (json.JSONDecodeError, OSError, ValueError) as error:
        logger.warning(f"session.load: parse error in {history_path}: {error}")
        return None

    # The directory name prevents persisted content from redirecting later saves
    session = Session(
        session_id=session_dir.name,
        working_dir=data.get("working_dir", ""),
    )
    session.title = data.get("title", "")
    session.created_at = data.get("created_at", time.time())
    session.updated_at = data.get("updated_at", session.created_at)

    try:
        session.messages = [Message.from_dict(d=m) for m in raw_messages]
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


def load(session_id: str) -> Session | None:
    """Resolve an exact or unique partial session identifier and load it"""
    key = session_id.strip()

    if not key or not config.SESSIONS_DIR.is_dir():
        return None

    session_dir = safe_child_path(base=config.SESSIONS_DIR, name=key)

    if session_dir is None:
        return None

    if session_dir.is_dir():
        return _load_from_dir(session_dir=session_dir)

    try:
        dirs = [d for d in config.SESSIONS_DIR.iterdir() if d.is_dir()]
    except OSError:
        logger.debug(f"session.load: cannot list {config.SESSIONS_DIR}", exc_info=True)
        return None

    matches = [d for d in dirs if d.name.startswith(key)]

    if len(matches) == 1:
        return _load_from_dir(session_dir=matches[0])

    if not matches:
        matches = [d for d in dirs if key in d.name]

        if len(matches) == 1:
            return _load_from_dir(session_dir=matches[0])

    return None


def _history_context_tokens(data: dict) -> int:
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

        compression_tokens = count_tokens(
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


def _get_context_tokens(summary_data: dict, session_dir: Path) -> int:
    """Read the best available persisted context token count"""
    ctx = summary_data.get("context_tokens")

    if ctx is not None:
        return ctx

    history_path = session_dir / "history.json"

    if history_path.exists():
        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))
            return _history_context_tokens(data=data)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            logger.debug(f"_get_context_tokens: read {history_path} failed", exc_info=True)

    return summary_data.get("total_tokens", 0)


def _recalc_summary_total_cost(data: dict) -> float:
    """Recalculate a persisted summary's total cost"""
    cbm = data.get("cost_by_model") or {}

    if not isinstance(cbm, dict) or not cbm:
        try:
            return float(data.get("total_cost", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    total = _compressed_total_cost(data=data)

    for model, mdata in cbm.items():
        if model in ("unknown", ""):
            continue

        total += _recalc_model_cost(model=model, mdata=mdata)

    return total


def _preview_title(content: str) -> str:
    """Normalize message content for use as a title"""
    return " ".join(str(content).split())


def _first_user_message_title(msgs: list, fallback: str) -> str:
    """Select the first non-empty user message as a title"""

    for msg in msgs:
        if msg.get("role") == "user":
            content = _preview_title(content=msg.get("content", ""))

            if content:
                return content

    return fallback


def _read_summary_from_history(session_dir: Path) -> dict | None:
    """Derive summary metadata from a persisted history"""
    history_path = session_dir / "history.json"

    if not history_path.exists():
        return None

    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))

        if not isinstance(data, dict):
            raise ValueError("history root must be a JSON object")

        msgs = data.get("messages", [])

        if not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs):
            raise ValueError("history.messages must be a list of objects")

        compressed_stats = data.get("compressed_stats")

        if isinstance(compressed_stats, dict):
            legacy_messages = int(compressed_stats.get("messages") or 0)
        else:
            legacy_messages = 0

        msg_count = legacy_messages + sum(1 for m in msgs if m.get("role") == "user")
        total_tokens = _history_context_tokens(data=data)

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
            "cost": 0.0,
            "models": models,
            "last_model": last_model,
        }
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.debug(f"_read_summary_from_history: parse {history_path} failed", exc_info=True)
        return None


def _read_summary(session_dir: Path, *, fast: bool = False) -> dict | None:
    """Read summary metadata from a session directory"""
    summary_path = session_dir / "summary.json"

    if not summary_path.exists():
        return None

    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))

        if not isinstance(data, dict):
            raise ValueError("summary root must be a JSON object")

        created = data.get("created_at", 0)
        updated = data.get("updated_at", created)
        title = str(data.get("title", ""))

        if not fast and title.rstrip().endswith(("...", "…")):
            history = _read_summary_from_history(session_dir=session_dir)

            if history and history.get("title"):
                title = history["title"]

        if fast:
            tokens = data.get("context_tokens", data.get("total_tokens", 0))
            cost = float(data.get("total_cost", 0.0) or 0.0)
        else:
            tokens = _get_context_tokens(summary_data=data, session_dir=session_dir)
            cost = _recalc_summary_total_cost(data=data)

        result = {
            "id": session_dir.name,
            "title": title,
            "working_dir": data.get("working_dir", ""),
            "created_at": created,
            "created": data.get("created", format_local(ts=created, short=True)),
            "updated_at": updated,
            "updated": data.get("updated", format_local(ts=updated, short=True)),
            "messages": data.get("messages", 0),
            "tokens": tokens,
            "cost": cost,
            "models": data.get("models", []),
            "last_model": data.get("last_model", ""),
        }

        if fast:
            result[_SUMMARY_RAW] = data

        return result
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.debug(f"_read_summary: parse {summary_path} failed", exc_info=True)
        return None


def _enrich_summary(info: dict, data: dict) -> None:
    """Add expensive token, cost, and title data to summary metadata"""
    session_dir = config.SESSIONS_DIR / info["id"]
    info["tokens"] = _get_context_tokens(summary_data=data, session_dir=session_dir)
    info["cost"] = _recalc_summary_total_cost(data=data)

    if str(info.get("title", "")).rstrip().endswith(("...", "\u2026")):
        history = _read_summary_from_history(session_dir=session_dir)

        if history and history.get("title"):
            info["title"] = history["title"]


def list_sessions(limit: int = 20, fast: bool = False) -> list[dict]:
    """List non-empty persisted sessions with newest activity first"""
    sessions = []

    if not config.SESSIONS_DIR.exists():
        return sessions

    try:
        session_dirs = list(config.SESSIONS_DIR.iterdir())
    except OSError:
        logger.debug(f"session.list: cannot list {config.SESSIONS_DIR}", exc_info=True)
        return sessions

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue

        info = _read_summary(session_dir=session_dir, fast=True)

        if not info:
            info = _read_summary_from_history(session_dir=session_dir)

        if info and info.get("messages", 0) > 0:
            sessions.append(info)

    sessions.sort(key=lambda s: s.get("updated_at", s.get("created_at", 0)), reverse=True)

    if limit > 0:
        sessions = sessions[:limit]

    for info in sessions:
        data = info.pop(_SUMMARY_RAW, None)

        if not fast and data is not None:
            _enrich_summary(info=info, data=data)

    return sessions


def _empty_statistics(days: int | None = None) -> dict:
    """Create an empty statistics result for an optional period"""
    stats: dict = {
        "total_sessions": 0,
        "total_messages": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cost": 0.0,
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
            "output_tokens": 0,
            "cost": 0.0,
        }

    return stats["by_model"][model]


def _get_period_statistics_from_history(days: int) -> dict:
    """Calculate statistics for recent activity from persisted histories"""
    stats = _empty_statistics(days=days)
    cutoff = time.time() - days * 86400

    if not config.SESSIONS_DIR.exists():
        return stats

    try:
        session_dirs = list(config.SESSIONS_DIR.iterdir())
    except OSError:
        return stats

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue
        # The summary timestamp records the session's latest persisted activity
        summary_path = session_dir / "summary.json"

        if summary_path.exists():
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))

                if "updated_at" in summary:
                    updated_at = float(summary.get("updated_at") or 0)

                    if updated_at < cutoff:
                        continue
            except (json.JSONDecodeError, OSError, TypeError, ValueError):
                logger.debug(f"statistics: parse {summary_path} failed", exc_info=True)

        history_path = session_dir / "history.json"

        if not history_path.exists():
            continue

        try:
            data = json.loads(history_path.read_text(encoding="utf-8"))

            if not isinstance(data, dict) or not isinstance(data.get("messages", []), list):
                continue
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
                iter_assistant_usage(
                    rows=rows,
                    compressions=compression_rows,
                    base_round_count=base_round_count,
                )
            )
        except (TypeError, ValueError):
            logger.debug(
                f"statistics: invalid compression accounting in {history_path}",
                exc_info=True,
            )
            usages = list(
                iter_assistant_usage(
                    rows=rows,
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

            price_in, price_out = app_models.get_pricing(model=model)
            cost = (
                app_models.input_cost_with_cache(
                    input_tokens=input_tokens,
                    input_price=price_in,
                    **app_models.cache_cost_params(usage=usage),
                )
                + output_tokens * price_out / 1_000_000
            )

            model_stats = _ensure_model_stats(stats=stats, model=model)
            model_stats["input_tokens"] += input_tokens
            model_stats["output_tokens"] += output_tokens
            model_stats["cost"] += cost

            stats["total_input_tokens"] += input_tokens
            stats["total_output_tokens"] += output_tokens
            stats["total_cost"] += cost
            session_models.add(model)
            last_period_model = model

        if not period_activity:
            continue

        stats["total_sessions"] += 1
        stats["total_messages"] += period_messages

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


def get_statistics(days: int | None = None) -> dict:
    """Calculate all-time or period session statistics"""

    if days is not None:
        return _get_period_statistics_from_history(days=days)

    stats = _empty_statistics()

    if not config.SESSIONS_DIR.exists():
        return stats

    try:
        session_dirs = list(config.SESSIONS_DIR.iterdir())
    except OSError:
        return stats

    for session_dir in session_dirs:
        if not session_dir.is_dir():
            continue

        summary_path = session_dir / "summary.json"

        if not summary_path.exists():
            continue

        try:
            data = json.loads(summary_path.read_text(encoding="utf-8"))

            if not isinstance(data, dict):
                continue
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
            m_cost = _recalc_model_cost(model=model, mdata=mdata)
            session_total_cost += m_cost
            model_stats = _ensure_model_stats(stats=stats, model=model)
            model_stats["input_tokens"] += m_input
            model_stats["output_tokens"] += m_output
            model_stats["cost"] += m_cost

        stats["total_cost"] += session_total_cost

        if session_input == 0 and session_output == 0:
            session_input = data.get("input_tokens", 0)
            session_output = data.get("output_tokens", 0)

        stats["total_input_tokens"] += session_input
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
