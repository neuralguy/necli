from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


class MascotHooks:
    """Translate lifecycle events into phrase events for one shell"""

    def __init__(self, *, shell: Shell):
        """Initialize shell-owned mascot event state"""
        self.shell = shell
        self._state = {
            "fail_streak": 0,
            "test_fail_streak": 0,
            "last_chunk": 0.0,
            "slow_said_turn": False,
            "context_high_said": False,
            "git_state": None,
            "last_git_notice": None,
            "long_debug_said": False,
        }

    def _say(self, event: str, *, force: bool = False, count: int | None = None) -> None:
        """Send one phrase event to the owning shell mascot"""
        self.shell.mascot_say(event=event, force=force, count=count)

    def notify_tool_result(self, result) -> None:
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
            had_fails = self._state["test_fail_streak"] >= 2
            self._state["fail_streak"] = 0
            self._state["long_debug_said"] = False

            if is_test:
                self._state["test_fail_streak"] = 0

                if had_fails:
                    self._say(event="tests_green", force=True)

            if command.strip().startswith("git commit"):
                self._say(event="commit_success", force=True)

            return

        self._state["fail_streak"] += 1

        if any(token in command for token in ("git merge", "git rebase", "git cherry-pick")):
            if "conflict" in output:
                self._say(event="merge_conflict", force=True)
                return

        if is_test:
            self._state["test_fail_streak"] += 1
            n = self._state["test_fail_streak"]

            if n == 2 or n % 5 == 0:
                self._say(event="tests_failing", force=True, count=n)
                return

        if self._state["fail_streak"] >= 5 and not self._state["long_debug_said"]:
            self._state["long_debug_said"] = True
            self._say(event="long_debug", count=self._state["fail_streak"])
            return

        if self._state["fail_streak"] >= 2:
            self._say(event="tool_error")

    def notify_stream_chunk(self) -> None:
        """Record the arrival time of a streamed response chunk"""
        self._state["last_chunk"] = time.monotonic()

    def turn_started(self) -> None:
        """Reset per-turn mascot timing state"""
        self._state["last_chunk"] = time.monotonic()
        self._state["slow_said_turn"] = False

    def check_slow_response(self) -> None:
        """Emit one slow-response phrase after an extended stream gap"""
        if self._state["slow_said_turn"] or not self._state["last_chunk"]:
            return

        gap = time.monotonic() - self._state["last_chunk"]

        if gap > 30.0:
            self._state["slow_said_turn"] = True
            self._say(event="slow_response", force=True)

    def turn_done(self, cancelled: bool) -> None:
        """React to a completed or cancelled turn"""
        if cancelled:
            self._say(event="interrupted")
        else:
            self._say(event="task_done")

    def notify_retry(self) -> None:
        """Emit the retry phrase event"""
        self._say(event="retry")

    def notify_context(self, pruned: bool) -> None:
        """Emit context-pressure or context-pruned phrase events"""
        if pruned:
            self._state["context_high_said"] = False
            self._say(event="context_pruned", force=True)
        elif not self._state["context_high_said"]:
            self._state["context_high_said"] = True
            self._say(event="context_high", force=True)

    def context_ratio(self, ratio: float) -> None:
        """Update context-pressure state from the occupied context ratio"""
        if ratio < 0.8:
            if self._state["context_high_said"]:
                self._state["context_high_said"] = False

            return

        if not self._state["context_high_said"]:
            self.notify_context(pruned=False)

    def notify_git(self, changed_lines: int, dirty: bool) -> None:
        """React to meaningful git working-tree state transitions"""
        if not dirty:
            state = "clean"
        elif changed_lines > 500:
            state = "big"
        else:
            state = "dirty"

        previous = self._state["git_state"]

        if previous is None:
            self._state["git_state"] = state
            return

        if previous == state:
            return

        now = time.monotonic()
        last_notice = self._state["last_git_notice"]

        if last_notice is not None and now - last_notice < 300.0:
            return

        self._state["git_state"] = state
        self._state["last_git_notice"] = now

        if state == "clean":
            self._say(event="clean_git")
        elif state == "big":
            self._say(event="big_diff", count=changed_lines)
        else:
            self._say(event="dirty_git")

    def notify_subagents(self, total: int) -> None:
        """React when a multi-agent run starts"""
        if total >= 2:
            self._say(event="subagents_busy", force=True)
