"""Build the interactive status line without blocking the event loop

Objects:
    _git_cache: Stores recent rendered Git status values by working directory
    _git_refreshing: Tracks working directories with an active background Git refresh
    _git_cache_lock: Protects shared Git status cache state across refresh threads

Functions:
    _visible_len: Measures display width after removing progress-bar marker tokens
    _refresh_git_cache: Refreshes one working directory Git status in a background thread
    _git_section: Returns cached Git status and schedules a refresh when the cache is stale
    _numstat: Reads added and deleted line counts from one Git diff view
    _count_file_lines: Counts text lines in one untracked file
    _query_git: Builds the compact branch and changed-line status fragment
    build_status_line: Builds the complete interactive status line within the terminal width budget
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time

import config
from apis.chatgpt_auth import chatgpt_auth_status
from apis.chatgpt_usage import format_chatgpt_usage, get_cached_chatgpt_usage
from apis.config import get_provider_balance, get_router_balance
from apis.model_catalog import get_context_limit
from apis.registry import get_definition
from config.logger import logger
from ui import mascot_hooks
from ui.formatting import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
    format_cost,
    format_tokens,
    progress_bar,
)
from ui.text_layout import visible_width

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


def _refresh_git_cache(key: str, workdir: str) -> None:
    """Refresh cached Git status for one working directory"""

    try:
        value = _query_git(workdir=workdir)

        with _git_cache_lock:
            _git_cache[key] = (time.monotonic(), value)

            while len(_git_cache) > 64:
                oldest = min(_git_cache, key=lambda cache_key: _git_cache[cache_key][0])

                if oldest == key and len(_git_cache) > 1:
                    candidates = (cache_key for cache_key in _git_cache if cache_key != key)
                    oldest = min(candidates, key=lambda cache_key: _git_cache[cache_key][0])

                _git_cache.pop(oldest, None)
    finally:
        with _git_cache_lock:
            _git_refreshing.discard(key)


def _git_section(workdir: str | None) -> str:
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
        kwargs={"key": key, "workdir": key},
        name="git-status",
        daemon=True,
    ).start()
    return stale


def _numstat(workdir: str | None, extra: list[str]) -> list[tuple[int, int]]:
    """Return added and deleted line counts from one Git numstat view"""

    try:
        result = subprocess.run(
            ["git", "diff", "--numstat", *extra],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug(f"git numstat failed: {exc}")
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


def _count_file_lines(workdir: str, path: str) -> int:
    """Return the number of text lines in one untracked file"""

    try:
        with open(
            os.path.join(workdir, path),
            encoding="utf-8",
            errors="replace",
        ) as file:
            return sum(1 for _ in file)
    except OSError as exc:
        logger.debug(f"untracked file line count failed for {path}: {exc}")
        return 0


def _query_git(workdir: str | None) -> str:
    """Return a compact Git branch and changed-line summary"""

    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "-b"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug(f"git status failed: {exc}")
        return ""

    if result.returncode != 0 or not result.stdout:
        return ""

    lines = result.stdout.splitlines()
    head = lines[0]

    if not head.startswith("## "):
        return ""

    branch = head[3:].split("...")[0]
    pairs = _numstat(workdir=workdir, extra=[]) + _numstat(
        workdir=workdir,
        extra=["--cached"],
    )
    replaced = sum(min(added, deleted) for added, deleted in pairs)
    added = sum(added for added, _ in pairs) - replaced
    deleted = sum(deleted for _, deleted in pairs) - replaced
    modified = replaced
    untracked = 0

    for line in lines[1:]:
        if line.startswith("?? ") and workdir:
            untracked += _count_file_lines(workdir=workdir, path=line[3:])

    added += untracked
    parts: list[str] = []

    if added:
        parts.append(f"+{added}")

    if modified:
        parts.append(f"~{modified}")

    if deleted:
        parts.append(f"-{deleted}")

    mascot_hooks.notify_git(added + modified + deleted, dirty=bool(parts))

    if parts:
        return f"{branch} {' '.join(parts)}"

    return branch


def build_status_line(state, extra: str = "") -> str:
    """Build the complete status line within the available terminal width"""
    session = state.session
    message_count = session.message_count
    cache_tokens = int(getattr(session, "cache_read_tokens", 0) or 0)
    input_tokens = session.input_tokens + session.subagent_input_tokens
    output_tokens = session.output_tokens + session.subagent_output_tokens
    context_tokens = session.context_tokens
    context_limit = get_context_limit(model=state.cur_model)
    context_bar = progress_bar(current=context_tokens, total=context_limit, width=10)

    if context_limit > 0:
        mascot_hooks.context_ratio(context_tokens / context_limit)

    cost = format_cost(session.total_cost)
    api_id = config.get_active_api()
    provider_balance = ""

    if api_id:
        definition = get_definition(provider_id=api_id)

        if definition is not None and definition.type == "chatgpt":
            usage = get_cached_chatgpt_usage()
            authenticated = bool(chatgpt_auth_status().get("authenticated"))

            if authenticated:
                provider_balance = " · " + format_chatgpt_usage(usage=usage)
        else:
            if api_id == "routers":
                balance = get_router_balance(router_id=config.get_active_api_model())
            else:
                balance = get_provider_balance(provider_id=api_id)

            provider_balance = f" · {balance:g}$"

    provider_prefix = ""

    if api_id:
        provider_prefix = f"⌁ {api_id} · "

    provider_section = f"{provider_prefix}{state.cur_model}{provider_balance}"
    context = (
        f"{context_bar} {format_tokens(context_tokens)}/{format_tokens(context_limit)}"
    )
    message_text = ""
    io_text = ""
    cost_text = ""

    if message_count > 0:
        message_text = f"{message_count}msg"
        io_text = (
            f"↑{format_tokens(cache_tokens)}/{format_tokens(input_tokens)} "
            f"↓{format_tokens(output_tokens)}"
        )
        cost_text = f"≈{cost}"

    usage = [item for item in (message_text, io_text, cost_text, context) if item]
    removable = [cost_text, io_text, message_text]

    budget = max(
        0,
        shutil.get_terminal_size(fallback=(80, 24)).columns - len("─── ") - len(" ") - 3,
    )

    def render(
        current_usage: list[str],
        extra_text: str,
        git_text: str,
    ) -> str:
        """Render one status-line candidate from already selected sections"""
        parts = [f"[{provider_section}]", f"[{' · '.join(current_usage)}]"]

        if git_text:
            parts.append(f"[{git_text}]")

        if extra_text:
            parts.append(extra_text)

        return " · ".join(parts)

    current_usage = list(usage)
    git = _git_section(workdir=getattr(state, "workdir", None))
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
        line = f"[{state.cur_model}{provider_balance}] · [{context}]"

    return line