from __future__ import annotations

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.event_mirror import format_task_status
from necli.interfaces.telegram.projection import TelegramSubagentBuffer, TelegramSubagentRun
from necli.interfaces.telegram.view_helpers import clip, escape_html


def _excerpt(*, text: str, limit: int) -> str:
    """Bound the escaped HTML even if every input character needs escaping"""
    text = clip(text=text, limit=limit)
    escaped = escape_html(value=text)

    if len(escaped) <= limit:
        return escaped

    size = 0

    for index, character in enumerate(text):
        size += len(escape_html(value=character))

        if size >= limit:
            return f"{escape_html(value=text[:index])}…"

    return escaped


def _buffer_response(*, buffer: TelegramSubagentBuffer) -> str:
    """Return the latest non-empty response for a subagent"""
    text = buffer.streaming_text.strip()

    if text:
        return text

    return next((text for text in reversed(buffer.response_history.values()) if text.strip()), "")


class SubagentView:
    """Render the selected delegation overview or worker"""

    columns = 4
    rows_per_page = 3

    def __init__(self, *, localization: Localization, tracker: TelegramSubagentRun) -> None:
        """Start on the overview or the standalone worker"""
        self.localization = localization
        self.tracker = tracker
        self.agent_index: int | None = None
        self.page = 0

    @property
    def label(self) -> str:
        """Describe this delegation on the task preview keyboard"""
        name = self.tracker.name or ", ".join(buffer.label for buffer in self.tracker.buffers)
        return f"🤖 {clip(text=name, limit=42)}"

    @property
    def overview_available(self) -> bool:
        """Return whether the run shows navigation and an overview"""
        return self.tracker.phased or len(self.tracker.buffers) != 1

    @property
    def page_size(self) -> int:
        """Return the number of workers per keyboard page"""
        return self.rows_per_page * self.columns

    @property
    def last_page(self) -> int:
        """Return the last page index, including for runs without workers"""
        return max(0, (len(self.tracker.buffers) - 1) // self.page_size)

    def _render_worker(self, *, buffer: TelegramSubagentBuffer) -> str:
        """Use the task preview format for a worker's live or final state"""
        localization = self.localization
        label = _excerpt(text=buffer.label, limit=80)

        if self.overview_available:
            label = f"{buffer.index + 1}. {label}"

        status = localization.t(key=f"tgm.sub_status_{buffer.status}")
        duration = localization.format_duration(seconds=buffer.duration)
        header = f"<b>{localization.t(key='tgm.sub_title')}: {label}</b>\n{status} · {duration}"

        if buffer.model_label:
            header += f" · {_excerpt(text=buffer.model_label, limit=80)}"

        if buffer.phase:
            header += f"\n{localization.t(key='tgm.sub_phase')}: {_excerpt(text=buffer.phase, limit=80)}"

        if buffer.prompt:
            header += f"\n<blockquote>{_excerpt(text=buffer.prompt, limit=240)}</blockquote>"

        tools = buffer.tool_events[-8:]
        summary = format_task_status(
            header=header, requests=buffer.requests, tool_count=buffer.call_count, input_tokens=buffer.input_tokens,
            cache_tokens=buffer.cache_read_tokens, output_tokens=buffer.output_tokens,
            history=[clip(text=event.entry, limit=50) for event in tools], history_offset=buffer.call_count - len(tools),
            localization=localization, failed_tools=buffer.failed_calls,
        )

        if buffer.error:
            summary += f"\n<b>{_excerpt(text=buffer.error, limit=240)}</b>"

        response = _buffer_response(buffer=buffer)

        if response:
            summary += f"\n<blockquote>{_excerpt(text=response, limit=600)}</blockquote>"

        return summary

    def _render_overview(self) -> str:
        """Render run-wide metrics and the workers on the current page"""
        run = self.tracker
        buffers = run.buffers
        localization = self.localization
        title_key = "tgm.sub_group"

        if run.phased:
            title_key = "tgm.sub_workflow"

        header = f"<b>{localization.t(key=title_key)}</b>"

        if run.name:
            header += f" · {_excerpt(text=run.name, limit=100)}"

        header += f"\n{localization.t(key=f'tgm.sub_run_{run.status}')} · {localization.format_duration(seconds=run.elapsed)}"
        completed = sum(buffer.terminal for buffer in buffers)
        failed = sum(buffer.status == "error" for buffer in buffers)
        header += f"\n{localization.t(key='tgm.sub_workers', done=completed, total=len(buffers))}"

        if failed:
            header += f" · {localization.t(key='tgm.sub_failed', count=failed)}"

        if run.phased:
            header += f"\n{localization.t(key='tgm.sub_phases', count=len(run.phases))}"

            for index in list(run.phases)[-5:]:
                phase = [buffer for buffer in buffers if buffer.phase_index == index]
                phase_label = f"{localization.t(key='tgm.sub_phase')} {index}"

                if index == run.active_phase:
                    phase_label = f"<b>{phase_label}</b>"

                header += (
                    f"\n{phase_label}: {_excerpt(text=run.phases[index], limit=75)}"
                    f" · {sum(buffer.terminal for buffer in phase)}/{len(phase)}"
                    f" · {localization.t(key='tgm.st_calls')}: {sum(buffer.call_count for buffer in phase)}"
                )

        if run.error:
            header += f"\n<b>{_excerpt(text=run.error, limit=240)}</b>"

        lines = [format_task_status(
            header=header, requests=sum(buffer.requests for buffer in buffers),
            tool_count=sum(buffer.call_count for buffer in buffers), input_tokens=sum(buffer.input_tokens for buffer in buffers),
            cache_tokens=sum(buffer.cache_read_tokens for buffer in buffers),
            output_tokens=sum(buffer.output_tokens for buffer in buffers), history=[], localization=localization,
            failed_tools=sum(buffer.failed_calls for buffer in buffers),
        )]

        if self.last_page:
            lines.extend(("", localization.t(key="tgm.sub_page", page=self.page + 1, total=self.last_page + 1)))
        elif buffers:
            lines.append("")

        start = self.page * self.page_size

        for buffer in buffers[start:start + self.page_size]:
            label = _excerpt(text=buffer.label, limit=45)
            status = localization.t(key=f"tgm.sub_status_{buffer.status}")
            lines.append(
                f"{buffer.index + 1}. <b>{label}</b> · {status} · "
                f"{localization.format_duration(seconds=buffer.duration)} · "
                f"{buffer.total_tokens} tok · {localization.t(key='tgm.st_calls')}: {buffer.call_count}"
            )

        return "\n".join(lines)

    def render(self) -> str:
        """Render the selected worker or the run overview"""
        if not self.overview_available:
            return self._render_worker(buffer=self.tracker.buffers[0])

        if self.agent_index is not None:
            return self._render_worker(buffer=self.tracker.buffers[self.agent_index])

        return self._render_overview()

    def keyboard_rows(self, *, prefix: str) -> list[list[tuple[str, str]]]:
        """Build numbered worker controls and a separate navigation row"""
        if not self.overview_available:
            return []

        start = self.page * self.page_size
        buttons = [(str(index + 1), f"{prefix}agent:{index}") for index in range(start, min(start + self.page_size, len(self.tracker.buffers)))]
        rows = [buttons[index:index + self.columns] for index in range(0, len(buttons), self.columns)]
        overview = (self.localization.t(key="tgm.sub_overview"), f"{prefix}overview")

        if self.last_page:
            previous = max(0, self.page - 1)
            following = min(self.last_page, self.page + 1)
            rows.append([("←", f"{prefix}page:{previous}"), overview, ("→", f"{prefix}page:{following}")])
        elif self.agent_index is not None:
            rows.append([overview])

        return rows

    def navigate(self, *, action: str) -> bool:
        """Select the overview, a page of workers or an individual worker"""
        target, _, value = action.partition(":")

        if target == "overview" and not value:
            self.agent_index = None
            return True

        if not self.overview_available or not value.isascii() or not value.isdecimal():
            return False

        index = int(value)

        if target == "agent" and index < len(self.tracker.buffers):
            self.agent_index = index
            self.page = index // self.page_size
        elif target == "page" and index <= self.last_page:
            self.page = index
            self.agent_index = None
        else:
            return False

        return True
