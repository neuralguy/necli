"""Translate agent lifecycle events into mascot phrase events

Objects:
    _state - Stores mascot event streaks and notification state

Functions:
    _say - Sends one phrase event to the active shell mascot
    notify_tool_result - Updates failure streaks and mascot reactions for a completed tool call
    notify_stream_chunk - Records the arrival time of a streamed response chunk
    turn_started - Resets per-turn mascot timing state
    check_slow_response - Emits one slow-response phrase after an extended stream gap
    turn_done - Reacts to a completed or cancelled turn
    notify_retry - Emits the retry phrase event
    notify_context - Emits context-pressure or context-pruned phrase events
    context_ratio - Updates context-pressure state from the occupied context ratio
    notify_git - Reacts to meaningful git working-tree state transitions
    notify_subagents - Reacts when a multi-agent run starts
"""

from __future__ import annotations

import time

from ui.shell import get_shell

_state = {
    "fail_streak": 0,
    "test_fail_streak": 0,
    "last_chunk": 0.0,
    "slow_said_turn": False,
    "context_high_said": False,
    "git_state": None,
    "last_git_notice": None,
    "long_debug_said": False,
}


def _say(
    event: str,
    *,
    force: bool = False,
    count: int | None = None,
) -> None:
    """Send one phrase event to the active shell mascot"""
    sh = get_shell()

    if sh is not None:
        sh.mascot_say(event=event, force=force, count=count)


def notify_tool_result(result) -> None:
    """Update failure streaks and mascot reactions for a completed tool call"""
    status = getattr(result, "status", "ok")
    exit_code = getattr(result, "exit_code", 0)
    command = getattr(result, "command", "").lower()
    output = getattr(result, "output", "").lower()
    is_error = status == "error" or exit_code != 0
    is_test = any(
        marker in command
        for marker in ("pytest", "go test", "npm test", "npx jest", "cargo test", "tox")
    )

    if not is_error:
        had_fails = _state["test_fail_streak"] >= 2
        _state["fail_streak"] = 0
        _state["long_debug_said"] = False

        if is_test:
            _state["test_fail_streak"] = 0

            if had_fails:
                _say(event="tests_green", force=True)

        if command.strip().startswith("git commit"):
            _say(event="commit_success", force=True)

        return

    _state["fail_streak"] += 1

    if any(token in command for token in ("git merge", "git rebase", "git cherry-pick")):
        if "conflict" in output:
            _say(event="merge_conflict", force=True)
            return

    if is_test:
        _state["test_fail_streak"] += 1
        n = _state["test_fail_streak"]

        if n == 2 or n % 5 == 0:
            _say(event="tests_failing", force=True, count=n)
            return

    if _state["fail_streak"] >= 5 and not _state["long_debug_said"]:
        _state["long_debug_said"] = True
        _say(event="long_debug", count=_state["fail_streak"])
        return

    if _state["fail_streak"] >= 2:
        _say(event="tool_error")


def notify_stream_chunk() -> None:
    """Record the arrival time of a streamed response chunk"""
    _state["last_chunk"] = time.monotonic()


def turn_started() -> None:
    """Reset per-turn mascot timing state"""
    _state["last_chunk"] = time.monotonic()
    _state["slow_said_turn"] = False


def check_slow_response() -> None:
    """Emit one slow-response phrase after an extended stream gap"""
    if _state["slow_said_turn"] or not _state["last_chunk"]:
        return

    gap = time.monotonic() - _state["last_chunk"]

    if gap > 30.0:
        _state["slow_said_turn"] = True
        _say(event="slow_response", force=True)


def turn_done(cancelled: bool) -> None:
    """React to a completed or cancelled turn"""
    if cancelled:
        _say(event="interrupted")
    else:
        _say(event="task_done")


def notify_retry() -> None:
    """Emit the retry phrase event"""
    _say(event="retry")


def notify_context(pruned: bool) -> None:
    """Emit context-pressure or context-pruned phrase events"""
    if pruned:
        _state["context_high_said"] = False
        _say(event="context_pruned", force=True)
    elif not _state["context_high_said"]:
        _state["context_high_said"] = True
        _say(event="context_high", force=True)


def context_ratio(ratio: float) -> None:
    """Update context-pressure state from the occupied context ratio"""
    if ratio < 0.8:
        if _state["context_high_said"]:
            _state["context_high_said"] = False

        return

    if not _state["context_high_said"]:
        notify_context(pruned=False)


def notify_git(changed_lines: int, dirty: bool) -> None:
    """React to meaningful git working-tree state transitions"""
    if not dirty:
        state = "clean"
    elif changed_lines > 500:
        state = "big"
    else:
        state = "dirty"

    previous = _state["git_state"]

    if previous is None:
        _state["git_state"] = state
        return

    if previous == state:
        return

    now = time.monotonic()
    last_notice = _state["last_git_notice"]

    if last_notice is not None and now - last_notice < 300.0:
        return

    _state["git_state"] = state
    _state["last_git_notice"] = now

    if state == "clean":
        _say(event="clean_git")
    elif state == "big":
        _say(event="big_diff", count=changed_lines)
    else:
        _say(event="dirty_git")


def notify_subagents(total: int) -> None:
    """React when a multi-agent run starts"""
    if total >= 2:
        _say(event="subagents_busy", force=True)
