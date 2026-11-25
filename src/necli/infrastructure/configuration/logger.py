from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import sys
import threading
import time
import traceback
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from loguru import logger as _loguru_logger

if TYPE_CHECKING:
    from typing import TextIO

    from loguru import Record


def _resolve_log_dir() -> Path:
    override = os.environ.get("NECLI_LOG_DIR")
    if override:
        return Path(override).expanduser().resolve()

    if getattr(sys, "frozen", False):
        necli_home = os.environ.get("NECLI_HOME")
        base = Path(necli_home).expanduser() if necli_home else Path.home() / ".necli"
        return (base / "logs").resolve()

    checkout = Path(__file__).resolve().parents[4]
    if (checkout / "pyproject.toml").is_file() and (checkout / "src" / "necli").is_dir():
        return checkout / "logs"
    necli_home = os.environ.get("NECLI_HOME")
    return (Path(necli_home).expanduser() if necli_home else Path.home() / ".necli") / "logs"


_LOG_DIR = _resolve_log_dir()
_SRC_DIR = Path(__file__).resolve().parents[3]

SLOW_TOOL_THRESHOLD = 2.0
SLOW_CONTEXT_THRESHOLD = 0.5
SLOW_FS_THRESHOLD = 0.5
SLOW_API_TTFB_THRESHOLD = 10.0


@dataclass
class _CorrelationContext:
    session_id: str = ""
    turn: int = 0
    round: int = 0
    request: int = 0
    subagent: str = ""
    tool_call: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


_ctx_var: contextvars.ContextVar[_CorrelationContext | None] = contextvars.ContextVar(
    "necli_log_ctx", default=None
)


def _get_ctx() -> _CorrelationContext:
    context = _ctx_var.get()
    if context is None:
        context = _CorrelationContext()
        _ctx_var.set(context)
    return context


def bind(**fields: Any) -> None:
    """Bind correlation data for the current async/thread context."""
    context = _get_ctx()
    known = {
        "session": context.session_id,
        "turn": context.turn,
        "round": context.round,
        "request": context.request,
        "subagent": context.subagent,
        "tool_call": context.tool_call,
    }
    for key in tuple(known):
        if key in fields:
            known[key] = fields[key]

    extra = dict(context.extra)
    for key, value in fields.items():
        if key not in known:
            extra[key] = value

    _ctx_var.set(
        _CorrelationContext(
            session_id=str(known["session"] or ""),
            turn=int(known["turn"] or 0),
            round=int(known["round"] or 0),
            request=int(known["request"] or 0),
            subagent=str(known["subagent"] or ""),
            tool_call=str(known["tool_call"] or ""),
            extra=extra,
        )
    )


@contextmanager
def correlation_scope() -> Iterator[None]:
    """Restore the current correlation context when the scope exits"""
    token = _ctx_var.set(_get_ctx())

    try:
        yield
    finally:
        _ctx_var.reset(token)


def unbind(*keys: str) -> None:
    context = _get_ctx()
    known = {
        "session": context.session_id,
        "turn": context.turn,
        "round": context.round,
        "request": context.request,
        "subagent": context.subagent,
        "tool_call": context.tool_call,
    }
    for key in keys:
        if key in known:
            known[key] = "" if key in {"session", "subagent", "tool_call"} else 0

    extra = dict(context.extra)
    for key in keys:
        extra.pop(key, None)

    _ctx_var.set(
        _CorrelationContext(
            session_id=str(known["session"] or ""),
            turn=int(known["turn"] or 0),
            round=int(known["round"] or 0),
            request=int(known["request"] or 0),
            subagent=str(known["subagent"] or ""),
            tool_call=str(known["tool_call"] or ""),
            extra=extra,
        )
    )


def current_request_id() -> int:
    return int(_get_ctx().request or 0)


def _patch_context(record: Record) -> None:
    """Attach correlation fields to every Loguru record, including plain calls."""
    context = _get_ctx()
    extra = record["extra"]
    extra.setdefault("request_id", int(context.request or 0))
    if context.session_id:
        extra.setdefault("session", context.session_id)
    if context.turn:
        extra.setdefault("turn", context.turn)
    if context.round:
        extra.setdefault("round", context.round)
    if context.subagent:
        extra.setdefault("subagent", context.subagent)
    if context.tool_call:
        extra.setdefault("tool_call", context.tool_call)
    for key, value in context.extra.items():
        extra.setdefault(key, value)


class _LoguruFacade:
    """Small compatibility facade around Loguru.

    It keeps existing project calls working while removing stdlib logging:
    old ``%s`` formatting and ``exc_info=`` are translated before Loguru emits
    the record.  The actual backend is always Loguru.
    """

    def __init__(
        self,
        inner: Any,
        depth: int = 0,
        opt_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._inner = inner
        self._depth = depth
        self._opt_kwargs = dict(opt_kwargs or {})

    @staticmethod
    def _compat_message(message: Any, args: tuple[Any, ...]) -> tuple[str, tuple[Any, ...]]:
        text = str(message)
        if not args:
            return text, args
        # Old stdlib calls in the codebase use %-formatting. Prefer it only when
        # it actually succeeds; native Loguru {} formatting remains untouched.
        if "%" in text:
            try:
                return text % args, ()
            except (TypeError, ValueError):
                pass
        return text, args

    def _emit(self, level: str | int, message: Any, *args: Any, **kwargs: Any) -> None:
        exc_info = kwargs.pop("exc_info", None)
        text, fmt_args = self._compat_message(message, args)
        opt_kwargs = dict(self._opt_kwargs)
        opt_kwargs["depth"] = int(opt_kwargs.get("depth", 0) or 0) + self._depth + 2
        if exc_info:
            opt_kwargs["exception"] = exc_info
        self._inner.opt(**opt_kwargs).log(level, text, *fmt_args, **kwargs)

    def debug(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit("DEBUG", message, *args, **kwargs)

    def info(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit("INFO", message, *args, **kwargs)

    def success(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit("SUCCESS", message, *args, **kwargs)

    def warning(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit("WARNING", message, *args, **kwargs)

    def error(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit("ERROR", message, *args, **kwargs)

    def exception(self, message: Any, *args: Any, **kwargs: Any) -> None:
        kwargs["exc_info"] = kwargs.get("exc_info") or True
        self._emit("ERROR", message, *args, **kwargs)

    def log(self, level: str | int, message: Any, *args: Any, **kwargs: Any) -> None:
        self._emit(level, message, *args, **kwargs)

    def opt(self, *args: Any, **kwargs: Any) -> _LoguruFacade:
        if args:
            raise TypeError("Loguru logger.opt() accepts keyword arguments only")
        # Loguru's own opt() is not chainable: a later call resets prior options.
        # Keep that behavior while adding our wrapper depth at emit time, otherwise
        # logger.opt(exception=True).error(...) would silently lose the traceback.
        return _LoguruFacade(self._inner, self._depth, kwargs)

    def bind(self, **kwargs: Any) -> _LoguruFacade:
        return _LoguruFacade(self._inner.bind(**kwargs), self._depth, self._opt_kwargs)

    def patch(self, patcher: Any) -> _LoguruFacade:
        return _LoguruFacade(self._inner.patch(patcher), self._depth, self._opt_kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


logger = _LoguruFacade(_loguru_logger.patch(_patch_context))


def _build_fields(event_name: str, **extra: Any) -> dict[str, Any]:
    context = _get_ctx()
    fields: dict[str, Any] = {"event": event_name}
    if context.session_id:
        fields["session"] = context.session_id
    if context.turn:
        fields["turn"] = context.turn
    if context.round:
        fields["round"] = context.round
    if context.request:
        fields["request"] = context.request
    if context.subagent:
        fields["subagent"] = context.subagent
    if context.tool_call:
        fields["tool_call"] = context.tool_call
    fields.update(context.extra)
    fields.update(extra)
    return fields


def _emit_event(level: str, event_name: str, depth: int, fields: dict[str, Any]) -> None:
    data = _build_fields(event_name=event_name, **fields)
    # Structured diagnostics use the event name as action_text and keep optional
    # arguments in a separate field for the package debug format.
    args_text = " ; ".join(
        f"{key}={value}"
        for key, value in data.items()
        if key not in {"event", "session", "turn", "round", "request", "subagent", "tool_call"}
    )
    logger.opt(depth=depth).bind(
        diagnostic_action=event_name,
        diagnostic_args=args_text,
    ).log(level.upper(), event_name)


def info(event_name: str, **fields: Any) -> None:
    _emit_event("INFO", event_name, 2, fields)


def warning(event_name: str, **fields: Any) -> None:
    _emit_event("WARNING", event_name, 2, fields)


def error(event_name: str, **fields: Any) -> None:
    _emit_event("ERROR", event_name, 2, fields)


def debug(event_name: str, **fields: Any) -> None:
    _emit_event("DEBUG", event_name, 2, fields)


def _redact_sensitive_text(text: str) -> str:
    text = re.sub(
        r"(?im)^(\s*(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*)[^\r\n]*",
        r"\1<redacted>",
        text,
    )
    text = re.sub(
        r"(?i)((?:[\"']?)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|password|passwd|proxy[_-]?password|secret)(?:[\"']?)\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}]*)",
        r"\1<redacted>",
        text,
    )
    text = re.sub(
        r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s/:@]+:)[^\s/@]+(@)",
        r"\1<redacted>\2",
        text,
    )
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "<redacted>", text)
    return re.sub(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b", "<redacted>", text)


def payload_preview(text: Any, max_chars: int = 200) -> str:
    if os.environ.get("NECLI_LOG_PAYLOADS", "0") != "1":
        return "<payload hidden>"
    if text is None:
        return ""
    redacted = _redact_sensitive_text(str(text))
    return redacted if len(redacted) <= max_chars else f"{redacted[:max_chars]}...({len(redacted) - max_chars} more)"


def log_api_user(full_text: Any, request_id: int | None = None) -> None:
    """Write one user entry to ``api.log``."""
    logger.bind(
        log_category="api",
        api_role="user",
        request_id=current_request_id() if request_id is None else int(request_id),
        full_text="" if full_text is None else str(full_text),
    ).info("")


def log_api_agent(
    full_text: Any,
    cache_tokens: int = 0,
    input_tokens: int = 0,
    tools_num: int = 0,
    request_id: int | None = None,
    provider: str = "unknown",
    model: str = "unknown",
) -> None:
    """Write one model entry to ``api.log``."""
    logger.bind(
        log_category="api",
        api_role="agent",
        request_id=current_request_id() if request_id is None else int(request_id),
        full_text="" if full_text is None else str(full_text),
        cache_tokens=int(cache_tokens or 0),
        input_tokens=int(input_tokens or 0),
        tools_num=int(tools_num or 0),
        provider=str(provider or "unknown"),
        model=str(model or "unknown"),
    ).info("")


def log_tool_call(
    tool_name: str,
    args: Mapping[str, Any] | None,
    output: Any,
    request_id: int | None = None,
) -> None:
    """Write one completed tool invocation to the concise and raw tool logs"""
    logger.bind(
        log_category="tools",
        request_id=current_request_id() if request_id is None else int(request_id),
        tool_name=str(tool_name or "tool"),
        tool_args=dict(args or {}),
        tool_output="" if output is None else str(output),
    ).info("")


def api_raw_enabled() -> bool:
    """Resolve raw response logging without retaining headless stream events by default"""
    default = "1"

    if len(sys.argv) > 1 and sys.argv[1] in {"run", "serve", "tg"}:
        default = "0"

    return os.environ.get("NECLI_LOG_API_RAW", default).strip().lower() in {"1", "true", "yes", "on"}


def log_api_raw(response: Any, request_id: int | None = None) -> None:
    """Write one final API response as pretty JSON to ``api_raw.log``."""
    if not api_raw_enabled():
        return

    logger.bind(
        log_category="api_raw",
        request_id=current_request_id() if request_id is None else int(request_id),
        raw_response=response,
    ).info("")


@contextmanager
def log_span(name: str, slow_threshold: float | None = None, **fields: Any) -> Iterator[None]:
    started_at = time.monotonic()
    debug(event_name=f"{name}.start", **fields)
    try:
        yield
    finally:
        duration = time.monotonic() - started_at
        debug(event_name=f"{name}.end", duration=duration, **fields)
        threshold = slow_threshold
        if threshold is None:
            threshold = {
                "context.build": SLOW_CONTEXT_THRESHOLD,
                "context.prune": SLOW_CONTEXT_THRESHOLD,
                "fs.snapshot": SLOW_FS_THRESHOLD,
                "project.check": SLOW_FS_THRESHOLD,
                "project.stats": SLOW_FS_THRESHOLD,
                "git.refresh": SLOW_FS_THRESHOLD,
                "tools.batch": SLOW_TOOL_THRESHOLD,
                "api.request": 60.0,
            }.get(name)
        if threshold is not None and duration > threshold:
            warning(event_name=f"perf.{name}.slow", duration=duration, threshold=threshold, **fields)


_stall_task: asyncio.Task[Any] | None = None
_stall_lock = threading.Lock()


async def _stall_monitor(interval: float = 0.25) -> None:
    while True:
        started_at = time.monotonic()
        await asyncio.sleep(interval)
        actual_delay = time.monotonic() - started_at - interval
        if actual_delay > 0.5:
            warning(event_name="event_loop.stall", duration=actual_delay, expected=interval)


def start_stall_monitor() -> None:
    global _stall_task
    with _stall_lock:
        if _stall_task is not None:
            return
        _stall_task = asyncio.get_running_loop().create_task(_stall_monitor(), name="log-stall-monitor")


def _cancel_stall_monitor() -> asyncio.Task[Any] | None:
    global _stall_task
    with _stall_lock:
        task = _stall_task
        _stall_task = None
    if task is not None:
        task.cancel()
    return task


async def stop_stall_monitor_async() -> None:
    task = _cancel_stall_monitor()
    if task is None or task is asyncio.current_task():
        return
    with suppress(asyncio.CancelledError):
        await task


def _escape_format_text(value: Any) -> str:
    return str(value).replace("{", "{{").replace("}", "}}").replace("<", r"\<")


def _date_time(record: Record) -> tuple[str, str]:
    dt = record["time"]
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S.%f")[:-3]


def _request_from_record(record: Record) -> int:
    return int(record["extra"].get("request_id") or 0)


def _api_format(record: Record) -> str:
    date, clock = _date_time(record)
    extra = record["extra"]
    req = _request_from_record(record)
    text = extra.get("full_text", "")
    if extra.get("api_role") == "user":
        line = f"{date}|{clock}|{req}|👤user|{text}\n"
    else:
        cache = int(extra.get("cache_tokens") or 0)
        inp = int(extra.get("input_tokens") or 0)
        tools_num = int(extra.get("tools_num") or 0)
        provider = str(extra.get("provider") or "unknown")
        model = str(extra.get("model") or "unknown")
        line = f"{date}|{clock}|{req}|🤖{provider}:{model}|{cache}/{inp}|{tools_num}|{text}\n"
    return _escape_format_text(line)


def _value_text(value: Any) -> str:
    if isinstance(value, (dict, list, tuple, bool)) or value is None:
        try:
            return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _tools_format(record: Record) -> str:
    date, clock = _date_time(record)
    extra = record["extra"]
    req = _request_from_record(record)
    args = extra.get("tool_args") or {}
    args_text = " ; ".join(f"{key}={_value_text(value)}" for key, value in args.items())
    args_text = " ".join(args_text.splitlines())
    output_text = " ".join(str(extra.get("tool_output", "")).splitlines())
    args_text = args_text[:200]
    output_text = output_text[:200]
    return _escape_format_text(
        f"{date}|{clock}|{req}|🛠️{extra.get('tool_name', 'tool')}|{args_text}|{output_text}\n"
    )


def _tools_raw_format(record: Record) -> str:
    """Render a complete tool invocation as structured JSON"""
    date, clock = _date_time(record)
    req = _request_from_record(record)
    extra = record["extra"]
    payload = {
        "tool": extra.get("tool_name", "tool"),
        "args": extra.get("tool_args") or {},
        "output": extra.get("tool_output", ""),
    }

    try:
        pretty = json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default)
    except (TypeError, ValueError):
        pretty = json.dumps(str(payload), ensure_ascii=False, indent=2)

    return _escape_format_text(f"{date}|{clock}|{req}|{pretty}\n")


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        try:
            return value.model_dump()
        except Exception:
            pass
    if hasattr(value, "dict"):
        try:
            return value.dict()
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        try:
            return dict(value.__dict__)
        except Exception:
            pass
    return str(value)


def _api_raw_format(record: Record) -> str:
    date, clock = _date_time(record)
    req = _request_from_record(record)
    payload = record["extra"].get("raw_response")
    try:
        pretty = json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default)
    except (TypeError, ValueError):
        pretty = json.dumps(str(payload), ensure_ascii=False, indent=2)
    return _escape_format_text(f"{date}|{clock}|{req}|{pretty}\n")


def _diagnostic_format(record: Record) -> str:
    date, clock = _date_time(record)
    req = _request_from_record(record)
    level = record["level"].name
    file_name = record["file"].name
    if level in {"ERROR", "CRITICAL"}:
        text = record["message"]
        diagnostic_args = record["extra"].get("diagnostic_args") or ""
        if diagnostic_args:
            text = f"{text} | {diagnostic_args}"
        exc = record.get("exception")
        if exc:
            try:
                rendered = "".join(
                    traceback.format_exception(exc.type, exc.value, exc.traceback)
                ).rstrip()
                if rendered:
                    text = f"{text}\n{rendered}"
            except Exception:
                text = f"{text}\n{exc.value}"
        line = f"{date}|{clock}|{req}|{file_name}:{record['line']}|{text}\n"
    elif level == "WARNING":
        text = record["message"]
        diagnostic_args = record["extra"].get("diagnostic_args") or ""
        if diagnostic_args:
            text = f"{text} | {diagnostic_args}"
        line = f"{date}|{clock}|{req}|{file_name}:{record['line']}|{text}\n"
    else:
        action = record["extra"].get("diagnostic_action") or record["message"]
        args = record["extra"].get("diagnostic_args") or ""
        line = f"{date}|{clock}|{req}|{file_name}:{record['function']}|{action}|{args}\n"
    return _escape_format_text(line)


def _category_filter(category: str):
    return lambda record: record["extra"].get("log_category") == category


def _package_name(record: Record) -> str:
    """Return the most specific package that owns the record source."""
    name = str(record.get("name") or "")
    if not name or name == "__main__":
        return "root"
    parts = name.split(".")
    # The last dotted component is normally the module itself. Walk outward and
    # choose the deepest real Python package (directory containing __init__.py).
    for size in range(len(parts), 0, -1):
        candidate = _SRC_DIR.joinpath(*parts[:size])
        if candidate.is_dir() and (candidate / "__init__.py").is_file():
            return ".".join(parts[:size])
    return "root"


def _diagnostic_filter(package: str, levels: set[str], debug_only: bool = False):
    def _filter(record: Record) -> bool:
        if record["extra"].get("log_category"):
            return False
        if _package_name(record) != package:
            return False
        if record["level"].name not in levels:
            return False
        if debug_only and not _debug_enabled():
            return False
        return True

    return _filter


def _debug_enabled() -> bool:
    value = os.environ.get("NECLI_DEBUG", os.environ.get("NECLI_LOG_DEBUG", "0"))
    if str(value).strip().lower() in {"1", "true", "yes", "on", "debug"}:
        return True
    return os.environ.get("NECLI_LOG_CONSOLE", "").strip().upper() in {"TRACE", "DEBUG"}


def _load_log_archive_entries(archive_path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
    """Load archived logs in chronological order"""
    with zipfile.ZipFile(file=archive_path, mode="r") as archive:
        return [(info, archive.read(name=info)) for info in archive.infolist()]


def _write_log_archive(
    archive_path: Path,
    entries: list[tuple[zipfile.ZipInfo, bytes]],
) -> None:
    """Atomically write the retained entries into one log archive"""
    temporary_path = archive_path.with_name(f".{archive_path.name}.tmp")

    try:
        with zipfile.ZipFile(
            file=temporary_path,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
        ) as archive:
            for info, data in entries[-3:]:
                archive.writestr(zinfo_or_arcname=info, data=data)

        os.replace(src=temporary_path, dst=archive_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _compress_rotated_log(rotated_path: str, *, archive_path: Path) -> None:
    """Add one rotated log to its fixed archive and retain three entries"""
    source_path = Path(rotated_path)
    entries: list[tuple[zipfile.ZipInfo, bytes]] = []

    if archive_path.is_file():
        entries = _load_log_archive_entries(archive_path=archive_path)

    entries.append(
        (
            zipfile.ZipInfo.from_file(filename=source_path, arcname=source_path.name),
            source_path.read_bytes(),
        )
    )
    _write_log_archive(archive_path=archive_path, entries=entries)
    source_path.unlink()


def _should_rotate_log(message: str, file: TextIO) -> bool:
    """Rotate at one megabyte without archiving an empty file for a large first record"""
    file.seek(0, os.SEEK_END)
    size = file.tell()
    return size > 0 and size + len(message.encode(encoding="utf-8")) > 1_000_000


def _add_rotating_sink(
    path: Path,
    *,
    fmt: Callable[[Record], str],
    filter_fn: Callable[[Record], bool],
    create_process_dir: Callable[[], None],
    level: str,
) -> None:
    """Open a size-limited log on its first matching record"""
    def format_record(record: Record) -> str:
        """Prepare the private log directory before the sink opens its file"""
        formatted = fmt(record)
        create_process_dir()
        return formatted

    logger.add(
        sink=str(path),
        level=level,
        delay=True,
        rotation=_should_rotate_log,
        compression=partial(
            _compress_rotated_log,
            archive_path=path.with_suffix(f"{path.suffix}.zip"),
        ),
        format=format_record,
        filter=filter_fn,
        encoding="utf-8",
        enqueue=False,
        backtrace=False,
        diagnose=False,
    )


_initialized = False


def setup_logging() -> None:
    """Configure process-isolated category and package logs exactly once"""
    global _initialized

    if _initialized:
        return

    started_at = datetime.now().astimezone()
    log_dir = _LOG_DIR / f"{started_at:%Y-%m-%d_%H-%M-%S}_process-{os.getpid()}-{uuid4().hex[:8]}"

    @cache
    def create_process_dir() -> None:
        """Create the process directory with owner-only access"""
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    logger.remove()

    _add_rotating_sink(
        log_dir / "api.log",
        fmt=_api_format,
        filter_fn=_category_filter("api"),
        create_process_dir=create_process_dir,
        level="INFO",
    )
    _add_rotating_sink(
        log_dir / "tools.log",
        fmt=_tools_format,
        filter_fn=_category_filter("tools"),
        create_process_dir=create_process_dir,
        level="INFO",
    )
    _add_rotating_sink(
        log_dir / "api_raw.log",
        fmt=_api_raw_format,
        filter_fn=_category_filter("api_raw"),
        create_process_dir=create_process_dir,
        level="INFO",
    )
    _add_rotating_sink(
        log_dir / "tools_raw.log",
        fmt=_tools_raw_format,
        filter_fn=_category_filter("tools"),
        create_process_dir=create_process_dir,
        level="INFO",
    )

    packages = sorted(
        ".".join(path.relative_to(_SRC_DIR).parts)
        for path in _SRC_DIR.rglob("*")
        if path.is_dir()
        and (path / "__init__.py").is_file()
        and not any(part.endswith(".egg-info") for part in path.parts)
    )
    # The root entry module is not a Python package but needs a deterministic diagnostic destination
    packages.append("root")

    for package in packages:
        if package == "root":
            package_dir = log_dir / "root"
        else:
            package_dir = log_dir / Path(*package.split("."))

        _add_rotating_sink(
            package_dir / "errors.log",
            fmt=_diagnostic_format,
            filter_fn=_diagnostic_filter(package, {"ERROR", "CRITICAL"}),
            create_process_dir=create_process_dir,
            level="ERROR",
        )
        _add_rotating_sink(
            package_dir / "warnings.log",
            fmt=_diagnostic_format,
            filter_fn=_diagnostic_filter(package, {"WARNING"}),
            create_process_dir=create_process_dir,
            level="WARNING",
        )
        _add_rotating_sink(
            package_dir / "debug.log",
            fmt=_diagnostic_format,
            filter_fn=_diagnostic_filter(package, {"TRACE", "DEBUG", "INFO", "SUCCESS"}, debug_only=True),
            create_process_dir=create_process_dir,
            level="TRACE",
        )

    console_level = os.environ.get("NECLI_LOG_CONSOLE", "").strip().upper()
    if console_level and console_level not in {"0", "OFF", "NONE", "FALSE"}:
        valid = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
        if console_level not in valid:
            console_level = "WARNING"
        logger.add(
            sink=sys.stderr,
            level=console_level,
            format="<level>{level: <8}</level> | {message}",
            filter=lambda record: not record["extra"].get("log_category"),
        )

    _initialized = True


__all__ = [
    "SLOW_API_TTFB_THRESHOLD",
    "SLOW_TOOL_THRESHOLD",
    "bind",
    "current_request_id",
    "debug",
    "error",
    "info",
    "log_api_agent",
    "log_api_raw",
    "log_api_user",
    "log_span",
    "log_tool_call",
    "logger",
    "payload_preview",
    "setup_logging",
    "start_stall_monitor",
    "stop_stall_monitor_async",
    "unbind",
    "warning",
]
