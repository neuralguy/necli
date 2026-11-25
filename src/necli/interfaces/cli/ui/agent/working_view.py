from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from rich.console import Group
from rich.text import Text

from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t
from necli.core.models.usage import cache_read_part, usage_parts
from necli.interfaces.cli.ui.formatting import format_tokens as _fmt_tokens
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.text_layout import clip_visible

_FINISH_WORKED = "worked"
_FINISH_STOPPED = "stopped"
_FINISH_INTERRUPTED = "interrupted"


def _retry_reason(error: Exception | str | None) -> str:
    """Convert an exception into a localized concise retry explanation"""
    if error is None:
        return ""

    text = " ".join(str(error).split())

    if not text:
        return ""

    lowered = text.lower()

    for needle, key in (
        ("429", "working.retry_rate_limit"),
        ("rate limit", "working.retry_rate_limit"),
        ("resource_exhausted", "working.retry_rate_limit"),
        ("401", "working.retry_auth"),
        ("invalid_api_key", "working.retry_auth"),
        ("unauthorized", "working.retry_auth"),
        ("403", "working.retry_auth"),
        ("timeout", "working.retry_timeout"),
        ("timed out", "working.retry_timeout"),
        ("connection", "working.retry_connection"),
        ("peer closed", "working.retry_connection"),
        ("incomplete chunked read", "working.retry_dropped"),
        ("terminal event", "working.retry_dropped"),
    ):
        if needle in lowered:
            return tr(key=key)

    return clip_visible(s=text, width=80, tail="…")


def _finished_header(
    elapsed: float,
    outcome: str = _FINISH_WORKED,
    *,
    stopping: bool = False,
) -> Text:
    """Build the completed-turn header used by live rendering and replay"""
    if outcome == _FINISH_INTERRUPTED:
        color = _darken(color=t(role="error"), factor=0.70)

        if color is None:
            color = t(role="error")

        icon = "■ "
        label = "Interrupted"
    elif outcome == _FINISH_STOPPED:
        color = t(role="warning")
        icon = "■ "

        if stopping:
            label = "Stopping..."
        else:
            label = "Stopped"
    else:
        color = t(role="success")
        icon = "✓ "
        label = "Worked"

    header = Text()
    header.append(icon, style=f"bold {color}")
    header.append(label, style=f"bold {color}")
    header.append(f" {format_duration(seconds=elapsed)}", style="dim")
    return header


def _waiting_header(elapsed: float) -> Text:
    """Build the header for a turn awaiting background work"""
    header = Text()
    header.append("⧖ ", style=f"bold {t(role='dim_text')}")
    header.append("Waiting", style=f"bold {t(role='dim_text')}")
    header.append(f" {format_duration(seconds=elapsed)}", style="dim")
    return header


def _darken(color: str, factor: float) -> str | None:
    """Darken a hexadecimal color while preserving its hue"""
    raw = color.removeprefix("#")

    if len(raw) == 3:
        raw = "".join(char * 2 for char in raw)

    if len(raw) != 6:
        return None

    try:
        channels = [int(raw[index : index + 2], 16) for index in (0, 2, 4)]
    except ValueError:
        return None

    factor = max(0.0, min(1.0, factor))
    shaded = [round(channel * factor) for channel in channels]
    return "#" + "".join(f"{channel:02x}" for channel in shaded)


@dataclass
class WorkingRound:
    """Track model requests, tool calls, usage, and rendering for one user turn"""

    projection: Any
    model: str = ""
    index: int = 1
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    token_estimate: int = 0
    estimated_output_tokens: int = 0
    cache_read_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    subagent_input_tokens: int = 0
    subagent_output_tokens: int = 0
    subagent_cache_read_tokens: int = 0
    ai_requests: int = 0
    subagent_ai_requests: int = 0
    subagent_calls: int = 0
    _started_stream_indexes: set[int] = field(default_factory=set, repr=False)
    _usage_accounted_stream_indexes: set[int] = field(default_factory=set, repr=False)
    current: str = ""
    retry_status: str = ""
    declared_calls: int = 0
    calls: list[str] = field(default_factory=list)
    active_calls: list[str] = field(default_factory=list)
    active: bool = True
    waiting: bool = False
    outcome: str = _FINISH_WORKED

    def __post_init__(self) -> None:
        """Initialize the displayed state for the first model response"""
        self.start()
        self.begin_stream(model=self.model, index=self.index)

    def start(self) -> None:
        """Display the live status block"""
        self.current = tr(key="working.waiting")
        shell = get_shell()

        if shell is not None and not getattr(self.projection.context, "silent_console", False):
            shell.set_dynamic(key="working", renderable=self.render)

    def begin_stream(self, model: str = "", index: int = 1) -> None:
        """Record a distinct model response within the turn"""
        if not self.active:
            return

        if self.waiting:
            self._started_stream_indexes.clear()
            self._usage_accounted_stream_indexes.clear()

        self.waiting = False
        self.retry_status = ""

        if model:
            self.model = model

        self.index = index
        stream_index = int(index)

        if stream_index in self._started_stream_indexes:
            self.invalidate()
            return

        self._started_stream_indexes.add(stream_index)
        self.ai_requests += 1

        if self.token_estimate:
            self.estimated_output_tokens += self.token_estimate
            self.token_estimate = 0

        self.current = tr(key="working.waiting")
        self.invalidate()

    @property
    def elapsed(self) -> float:
        """Report the duration through completion or the current time"""
        finished_at = self.finished_at

        if finished_at is None:
            finished_at = time.monotonic()

        return max(0.0, finished_at - self.started_at)

    @property
    def call_count(self) -> int:
        """Report the larger declared or observed tool-call count"""
        return max(self.declared_calls, len(self.calls))

    def set_retry_status(self, attempt: int, total: int, error: Exception | str | None = None) -> None:
        """Display the active retry attempt and its explanation"""
        if not self.active:
            return

        self.retry_status = tr(key="working.retrying", attempt=attempt, total=total)
        reason = _retry_reason(error=error)

        if reason:
            self.retry_status += f" — {reason}"

        self.invalidate()

    def clear_retry_status(self) -> None:
        """Remove a completed retry notice"""
        if self.retry_status:
            self.retry_status = ""
            self.invalidate()

    def update_stream(self, text: str, *, current_call: str = "") -> None:
        """Record visible model or partial tool-call progress"""
        if not self.active:
            return

        self.retry_status = ""

        if text:
            self.token_estimate = max(self.token_estimate, len(text) // 4)

        if current_call:
            self.current = current_call
        else:
            self.current = tr(key="working.responding")

        self.invalidate()

    def set_usage(self, usage: dict | None, *, stream_index: int | None = None) -> None:
        """Account final provider usage once for a model response"""
        if stream_index is not None:
            key = int(stream_index)

            if key in self._usage_accounted_stream_indexes:
                return

            self._usage_accounted_stream_indexes.add(key)

        input_tokens, output_tokens = usage_parts(usage=usage)
        cache_read_tokens = cache_read_part(usage=usage)

        if cache_read_tokens or input_tokens or output_tokens:
            self.cache_read_tokens += cache_read_tokens
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
        else:
            self.estimated_output_tokens += self.token_estimate

        self.token_estimate = 0
        self.invalidate()

    def add_subagent_usage(self, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
        """Add billed tokens reported by a subagent response"""
        self.subagent_input_tokens += input_tokens
        self.subagent_output_tokens += output_tokens
        self.subagent_cache_read_tokens += cache_read_tokens
        self.invalidate()

    def observe_calls(self, names: list[str]) -> None:
        """Record declared native tool calls"""
        calls = [name for name in names if name]
        self.declared_calls = max(self.declared_calls, len(calls))

        if calls and not self.calls:
            self.current = calls[0]

        self.invalidate()

    def begin_call(self, name: str, detail: str = "") -> None:
        """Add a running tool call to the status block"""
        if not self.active:
            return

        self.waiting = False
        self.calls.append(name)
        active_call = name

        if detail:
            active_call = f"{name} · {detail}"

        self.active_calls.append(active_call)
        self.current = active_call
        self.invalidate()

    def finish_call(self, name: str = "") -> None:
        """Remove a completed tool call from the status block"""
        if not self.active:
            return

        for index in range(len(self.active_calls) - 1, -1, -1):
            if not name or self.active_calls[index].split(" · ", 1)[0] == name:
                self.active_calls.pop(index)
                break

        if self.active_calls:
            self.current = self.active_calls[-1]
        else:
            self.current = tr(key="working.processing")

        self.invalidate()

    def mark_waiting(self) -> None:
        """Show that background work will resume the turn"""
        if not self.active or self.waiting:
            return

        self.waiting = True
        self.invalidate()

    def invalidate(self) -> None:
        """Request a shell redraw"""
        shell = get_shell()

        if shell is not None:
            shell.invalidate()

    def _shimmer(self) -> Text:
        """Build the animated live status label"""
        label = "Working"
        result = Text()
        accent = t(role="accent")
        cycle = len(label) + 6
        position = ((time.monotonic() - self.started_at) / 0.275) % cycle - 3

        for index, character in enumerate(label):
            strength = max(0.0, 1.0 - abs(index - position) / 2.1)
            shade = _darken(color=accent, factor=1.0 - 0.75 * strength)

            if shade is not None:
                result.append(character, style=f"bold {shade}")
            else:
                style = f"bold {accent}"

                if strength > 0.45:
                    style = f"bold dim {accent}"

                result.append(character, style=style)

        return result

    def _interrupt_outcome(self) -> str:
        """Derive the current interrupt state from the context"""
        interrupt_level = int(getattr(self.projection.context, "interrupt_level", 0) or 0)

        if getattr(self.projection.context, "hard_interrupted", False) or interrupt_level >= 2:
            return _FINISH_INTERRUPTED

        if interrupt_level == 1:
            return _FINISH_STOPPED

        return _FINISH_WORKED

    def render(self, *, final: bool = False) -> Group:
        """Build the live or completed status rendering"""
        if final:
            header = _finished_header(elapsed=self.elapsed, outcome=self.outcome)
        else:
            live_outcome = self._interrupt_outcome()

            if live_outcome != _FINISH_WORKED:
                header = _finished_header(elapsed=self.elapsed, outcome=live_outcome, stopping=live_outcome == _FINISH_STOPPED)
            elif self.waiting:
                header = _waiting_header(elapsed=self.elapsed)
            else:
                header = Text()

                if self.retry_status:
                    header.append(self.retry_status, style=f"bold {t(role='warning')}")
                else:
                    header.append_text(self._shimmer())

                header.append(f" {format_duration(seconds=self.elapsed)}", style="dim")

        output_tokens = self.output_tokens + self.estimated_output_tokens + self.token_estimate
        output_prefix = ""

        if self.estimated_output_tokens or self.token_estimate:
            output_prefix = "~"

        has_subagents = bool(
            self.subagent_ai_requests or self.subagent_calls
            or self.subagent_input_tokens or self.subagent_output_tokens or self.subagent_cache_read_tokens
        )

        if has_subagents:
            details = Text("  ├ ", style=t(role="dim_text"))
            details.append("main ", style=t(role="fg_primary"))
        else:
            details = Text("  ⎿ ", style=t(role="dim_text"))

        details.append(f"{self.ai_requests} ⟳", style=t(role="fg_primary"))
        details.append(" · ", style="dim")
        details.append(f"{self.call_count} ⚒︎", style=t(role="fg_primary"))
        details.append(" · ", style="dim")

        details.append(f"c{_fmt_tokens(n=self.cache_read_tokens)}", style=t(role="fg_primary"))
        details.append(" ", style="dim")
        details.append(f"↑{_fmt_tokens(n=self.input_tokens)}", style=t(role="fg_primary"))
        details.append(" ", style="dim")
        details.append(f"↓{output_prefix}{_fmt_tokens(n=output_tokens)}", style=t(role="fg_primary"))

        if has_subagents:
            subagents = Text("  └ ", style=t(role="dim_text"))
            subagents.append(
                f"subagents {self.subagent_ai_requests} ⟳ · {self.subagent_calls} ⚒︎ · "
                f"c{_fmt_tokens(n=self.subagent_cache_read_tokens)} "
                f"↑{_fmt_tokens(n=self.subagent_input_tokens)} ↓{_fmt_tokens(n=self.subagent_output_tokens)}",
                style=t(role="fg_primary"),
            )
            return Group(header, details, subagents)

        return Group(header, details)

    def finish(self, outcome: str | None = None) -> None:
        """Finalize rendering and persist replay metadata"""
        if not self.active:
            return

        self.active = False
        self.waiting = False
        self.finished_at = time.monotonic()

        if outcome is None:
            outcome = self._interrupt_outcome()

        self.outcome = outcome

        if self.calls:
            self.current = self.calls[-1]
        elif self.current == tr(key="working.waiting"):
            self.current = tr(key="working.processing")

        shell = get_shell()

        if shell is not None and not getattr(self.projection.context, "silent_console", False):
            shell.clear_dynamic(key="working")
            shell.print_block(self.render(final=True))

        output_tokens = self.output_tokens + self.estimated_output_tokens + self.token_estimate
        output_estimated = bool(self.estimated_output_tokens or self.token_estimate)
        summary = {
            "elapsed": self.elapsed,
            "ai_requests": self.ai_requests,
            "calls": self.call_count,
            "cache_read_tokens": self.cache_read_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": output_tokens,
            "output_estimated": output_estimated,
            "subagent_input_tokens": self.subagent_input_tokens,
            "subagent_output_tokens": self.subagent_output_tokens,
            "subagent_cache_read_tokens": self.subagent_cache_read_tokens,
            "subagent_ai_requests": self.subagent_ai_requests,
            "subagent_calls": self.subagent_calls,
            "tokens": self.input_tokens + output_tokens + self.subagent_input_tokens + self.subagent_output_tokens,
            "current": self.current,
            "outcome": self.outcome,
        }
        self.projection.render_store.add(kind="working", payload=summary)

        if self.projection.session is not None:
            self.projection.session.add_worked_message(
                content=json.dumps(
                    {
                        key: summary[key]
                        for key in (
                            "elapsed", "ai_requests", "calls", "cache_read_tokens",
                            "input_tokens", "output_tokens", "output_estimated", "outcome",
                            "subagent_input_tokens", "subagent_output_tokens", "subagent_cache_read_tokens",
                            "subagent_ai_requests", "subagent_calls",
                        )
                    },
                    ensure_ascii=False,
                )
            )
