from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.core.models.providers import ProviderCommand
from necli.interfaces.cli.ui.formatting import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
    format_tokens,
    progress_bar,
)
from necli.interfaces.cli.ui.provider_usage import format_provider_usage
from necli.interfaces.cli.ui.text_layout import visible_width
from necli.interfaces.shared.formatting import format_cost

_git_cache: dict[str, tuple[float, str]] = {}
_git_refreshing: set[str] = set()
_git_cache_lock = threading.Lock()


def _visible_len(value: str) -> int:
    """Return the visible terminal width after removing progress-bar markers"""
    # Match every internal progress-bar boundary marker inserted by ui.formatting
    marker_pattern = "|".join(
        re.escape(pattern=marker)
        for marker in (
            BAR_FILLED_START,
            BAR_FILLED_END,
            BAR_EMPTY_START,
            BAR_EMPTY_END,
        )
    )
    clean = re.sub(pattern=marker_pattern, repl="", string=value)
    return visible_width(s=clean)


def _refresh_git_cache(key: str, workdir: str, on_error: Callable[[str, Exception], None] | None = None) -> None:
    """Refresh cached Git status for one working directory"""

    try:
        value = _query_git(workdir=workdir, on_error=on_error)

        with _git_cache_lock:
            _git_cache[key] = (time.monotonic(), value)

            while len(_git_cache) > 64:
                oldest = min(_git_cache, key=lambda cache_key: _git_cache[cache_key][0])

                if oldest == key and len(_git_cache) > 1:
                    candidates = (cache_key for cache_key in _git_cache if cache_key != key)
                    oldest = min(candidates, key=lambda cache_key: _git_cache[cache_key][0])

                _git_cache.pop(oldest, None)
    except Exception as error:
        if on_error is not None:
            on_error("git_refresh", error)
    finally:
        with _git_cache_lock:
            _git_refreshing.discard(key)


def _git_section(workdir: str | None, *, on_error: Callable[[str, Exception], None] | None = None) -> str:
    """Return cached Git status and schedule at most one stale-cache refresh"""
    key = os.path.abspath(workdir or os.getcwd())
    now = time.monotonic()

    with _git_cache_lock:
        cached = _git_cache.get(key)

        if cached is not None and now - cached[0] < 2.0:
            return cached[1]

        stale = ""

        if cached is not None:
            stale = cached[1]

        if key in _git_refreshing:
            return stale

        _git_refreshing.add(key)

    threading.Thread(
        target=_refresh_git_cache,
        kwargs={"key": key, "workdir": key, "on_error": on_error},
        name="git-status",
        daemon=True,
    ).start()
    return stale


def _numstat(workdir: str | None, extra: list[str], *, on_error: Callable[[str, Exception], None] | None = None) -> list[tuple[int, int]]:
    """Return added and deleted line counts from one Git numstat view"""

    try:
        result = subprocess.run(
            ["git", "diff", "--numstat", *extra],
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if on_error is not None:
            on_error("git_numstat", exc)
        return []

    if result.returncode != 0:
        return []

    pairs: list[tuple[int, int]] = []

    for line in result.stdout.splitlines():
        parts = line.split("\t")

        if len(parts) < 3:
            continue

        if parts[0] == "-" or parts[1] == "-":
            continue

        pairs.append((int(parts[0]), int(parts[1])))

    return pairs


def _count_file_lines(workdir: str, path: str, *, on_error: Callable[[str, Exception], None] | None = None) -> int:
    """Return the number of text lines in one untracked file"""

    try:
        with open(
            os.path.join(workdir, path),
            encoding="utf-8",
            errors="replace",
        ) as file:
            return sum(1 for _ in file)
    except OSError as exc:
        if on_error is not None:
            on_error("git_untracked", exc)
        return 0


def _query_git(workdir: str | None, *, on_error: Callable[[str, Exception], None] | None = None) -> str:
    """Return a compact Git branch and changed-line summary"""

    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "-b"],
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if on_error is not None:
            on_error("git_status", exc)
        return ""

    if result.returncode != 0 or not result.stdout:
        return ""

    lines = result.stdout.splitlines()
    head = lines[0]

    if not head.startswith("## "):
        return ""

    branch = head[3:].split("...")[0]
    pairs = _numstat(workdir=workdir, extra=[], on_error=on_error) + _numstat(
        workdir=workdir,
        extra=["--cached"],
        on_error=on_error,
    )
    replaced = sum(min(added, deleted) for added, deleted in pairs)
    added = sum(added for added, _ in pairs) - replaced
    deleted = sum(deleted for _, deleted in pairs) - replaced
    modified = replaced
    untracked = 0

    for line in lines[1:]:
        if line.startswith("?? ") and workdir:
            untracked += _count_file_lines(workdir=workdir, path=line[3:], on_error=on_error)

    added += untracked
    parts: list[str] = []

    if added:
        parts.append(f"+{added}")

    if modified:
        parts.append(f"~{modified}")

    if deleted:
        parts.append(f"-{deleted}")


    if parts:
        return f"{branch} {' '.join(parts)}"

    return branch


def build_status_line(state, extra: str = "") -> str:
    """Build the complete status line within the available terminal width"""
    session = state.session
    message_count = session.message_count
    cache_tokens = session.cache_read_tokens
    input_tokens = session.input_tokens - cache_tokens
    output_tokens = session.output_tokens
    context_tokens = session.context_tokens
    # Model metadata and the selected provider must come from this terminal run,
    # not the global API configuration of another run.
    settings = state.frontend_services.settings
    api_id = str(settings.get(key="active_api", default="") or "")
    api_model = str(settings.get(key="active_api_model", default="") or "")
    service = state.frontend_services.providers
    provider = None
    selected = None

    if api_id:
        provider = service.get_provider(provider_id=api_id)

    if provider is not None:
        selected = next((model for model in provider.models if model.model_id == api_model), None)

    context_limit = max(1, int(getattr(selected, "context_window", 0) or DEFAULT_CONTEXT_LIMIT))

    if state.mascot_hooks is not None:
        state.mascot_hooks.context_ratio(ratio=context_tokens / context_limit)

    if not settings.get(key="statusline.enabled", default=True):
        return ""

    separator = settings.get(key="symbols.separator")
    subagent_cost = session.subagent_cost
    provider_balance = ""

    if api_id and settings.get(key="statusline.balance", default=True):
        if provider is not None and provider.descriptor.capabilities.usage_reporting:
            if provider.authenticated:
                usage = service.usage(provider_id=api_id).values
                provider_balance = format_provider_usage(usage=usage)
        elif provider is not None and provider.descriptor.capabilities.composite:
            route_provider = None
            routed_provider = state.projection.routed_provider

            if routed_provider is not None and routed_provider[0] is session and routed_provider[1] == api_model:
                provider_id = routed_provider[2]
                router = next((router for router in service.routers() if router["id"] == api_model), None)

                if router is not None and any(route["provider_id"] == provider_id for route in router["routes"]):
                    route_provider = service.get_provider(provider_id=provider_id)

            if route_provider is not None and route_provider.descriptor.capabilities.usage_reporting and route_provider.authenticated:
                provider_balance = format_provider_usage(usage=service.usage(provider_id=provider_id).values)
            else:
                balance = service.execute(command=ProviderCommand(provider_id=api_model, action="router_balance"))
                provider_balance = f"{balance:g}$"
        elif provider is not None:
            balance = service.usage(provider_id=api_id).values["balance"]
            provider_balance = f"{balance:g}$"

    provider_parts = []

    if api_id and api_id != "routers" and settings.get(key="statusline.provider", default=True):
        provider_parts.append(api_id)

    if state.cur_model and settings.get(key="statusline.model", default=True):
        provider_parts.append(state.cur_model)

    if provider_balance:
        provider_parts.append(provider_balance)

    provider_section = separator.join(provider_parts)
    context = ""

    if settings.get(key="statusline.context", default=True):
        context_bar = progress_bar(current=context_tokens, total=context_limit)
        context = f"{context_bar} {format_tokens(n=context_tokens)}/{format_tokens(n=context_limit)}"

    message_text = ""
    io_text = ""
    subagent_text = ""

    if message_count > 0 and settings.get(key="statusline.messages", default=True):
        message_text = f"🗩 {message_count}"

    if message_count > 0 and settings.get(key="statusline.main_usage", default=True):
        io_text = (
            f"main {settings.get(key='symbols.cache_tokens')}{format_tokens(n=cache_tokens)} {settings.get(key='symbols.input_tokens')}{format_tokens(n=input_tokens)} "
            f"{settings.get(key='symbols.output_tokens')}{format_tokens(n=output_tokens)} {settings.get(key='symbols.estimate')}{format_cost(cost=session.total_cost - subagent_cost)}"
        )

    if settings.get(key="statusline.subagent_usage", default=True) and (
        session.subagent_input_tokens or session.subagent_output_tokens or session.subagent_cache_read_tokens
    ):
        subagent_text = (
            f"sub {settings.get(key='symbols.cache_tokens')}{format_tokens(n=session.subagent_cache_read_tokens)} "
            f"{settings.get(key='symbols.input_tokens')}{format_tokens(n=session.subagent_input_tokens - session.subagent_cache_read_tokens)} {settings.get(key='symbols.output_tokens')}{format_tokens(n=session.subagent_output_tokens)} "
            f"{settings.get(key='symbols.estimate')}{format_cost(cost=subagent_cost)}"
        )

    usage = [item for item in (message_text, io_text, subagent_text, context) if item]
    removable = [message_text, io_text, subagent_text]

    if not settings.get(key="statusline.queue", default=True):
        extra = ""

    budget = max(
        0,
        shutil.get_terminal_size(fallback=(80, 24)).columns - visible_width(s=settings.get(key="symbols.status_prefix")) - len(" ") - 3,
    )

    def render(
        current_usage: list[str],
        extra_text: str,
        git_text: str,
    ) -> str:
        """Render one status-line candidate from already selected sections"""
        parts = []

        if provider_section:
            parts.append(f"[{provider_section}]")

        if current_usage:
            parts.append(f"[{separator.join(current_usage)}]")

        if git_text:
            parts.append(f"[{git_text}]")

        if extra_text:
            parts.append(extra_text)

        return separator.join(parts)

    current_usage = list(usage)
    # Capture the originating run's sink before the worker starts. A new terminal
    # run must never inherit the previous run's background error destination.
    diagnostics = state.frontend_services.diagnostics

    def git_error(operation: str, error: Exception) -> None:
        """Report Git lookup failures to the originating terminal run"""
        diagnostics.record(
            level="debug", event_name="terminal.git_status_failed",
            message=f"Git status {operation} failed",
            values={"operation": operation, "error": str(error), "error_type": type(error).__name__},
        )

    git = ""

    if settings.get(key="statusline.git", default=True):
        git = _git_section(workdir=getattr(state, "workdir", None), on_error=git_error)

    line = render(
        current_usage=current_usage,
        extra_text=extra,
        git_text=git,
    )

    for item in removable:
        if _visible_len(value=line) <= budget:
            break

        if item in current_usage:
            current_usage.remove(item)
            line = render(
                current_usage=current_usage,
                extra_text=extra,
                git_text=git,
            )

    if _visible_len(value=line) > budget and git:
        git = ""
        line = render(
            current_usage=current_usage,
            extra_text=extra,
            git_text=git,
        )

    if _visible_len(value=line) > budget:
        if settings.get(key="statusline.model", default=True):
            provider_section = separator.join(item for item in (state.cur_model, provider_balance) if item)

        line = render(
            current_usage=[item for item in (context,) if item],
            extra_text="",
            git_text="",
        )

    return line
