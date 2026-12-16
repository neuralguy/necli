import asyncio
from collections.abc import Awaitable, Callable
from itertools import count

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.background_views import BackgroundJobView
from necli.interfaces.telegram.subagent_views import SubagentView


class TelegramTaskPreview:
    """Own the content, navigation and edits of one task message"""

    page_size = 3

    def __init__(self, *, message_id: int, localization: Localization, edit: Callable[..., Awaitable[bool]], rich: bool, session_id: str | None = None) -> None:
        """Bind the task preview to its original Telegram message"""
        self.message_id = message_id
        self.localization = localization
        self.edit = edit
        self.rich = rich
        self.session_id = session_id
        self.entries: dict[int, SubagentView | BackgroundJobView] = {}
        self._entry_ids = count()
        self.summary: str | None = None
        self.changed = asyncio.Event()
        self.page = 0
        self.selection: int | None = None
        self.plan = ""
        self.showing_plan = False
        self.has_log = False
        self.showing_log = False
        self.action = ""
        self.stream_status = ""
        self.stop_action = ""
        self.stopped = False
        self._finished_selection: SubagentView | BackgroundJobView | None = None
        self._edit_lock = asyncio.Lock()
        self._last_render = None

    @property
    def running(self) -> bool:
        """Report whether this preview still needs live updates"""
        return self.summary is None or bool(self.entries)

    @property
    def closed(self) -> bool:
        """Report whether the final preview no longer offers any navigation"""
        return not self.running and self.selection is None and not self.plan and not self.has_log and self.session_id is None

    @property
    def last_page(self) -> int:
        """Return the last page of the task's linked runs"""
        return max(0, (len(self.entries) - 1) // self.page_size)

    def add(self, *, entry: SubagentView | BackgroundJobView) -> int:
        """Attach a run with a callback ID that is not reused by other runs"""
        entry_id = next(self._entry_ids)
        self.entries[entry_id] = entry
        self.changed.set()
        return entry_id

    def finish_entry(self, *, entry_id: int) -> None:
        """Remove a finished run from the list but retain its open details"""
        entry = self.entries.pop(entry_id)
        self.page = min(self.page, self.last_page)

        if self.selection == entry_id:
            self._finished_selection = entry

        self.changed.set()

    def clear_stream_status(self) -> None:
        """Remove the generation status and controls before the next request"""
        if self.stream_status or self.stop_action or self.stopped or self.action:
            self.action = ""
            self.stream_status = ""
            self.stop_action = ""
            self.stopped = False
            self.changed.set()

    def _preview_rows(self) -> list[list[tuple[str, str]]]:
        """Show up to three runs and paging controls in their own row"""
        start = self.page * self.page_size
        rows = [[(entry.label, f"taskv:run:{entry_id}")] for entry_id, entry in list(self.entries.items())[start:start + self.page_size]]

        if self.plan:
            rows.insert(0, [(self.localization.t(key="tgm.task_plan"), "taskv:plan")])

        if self.has_log:
            key = "tgm.task_log_show"
            action = "taskv:log:show"

            if self.showing_log:
                key = "tgm.task_log_hide"
                action = "taskv:log:hide"

            rows.insert(0, [(self.localization.t(key=key), action)])

        if self.last_page:
            controls = []

            if self.page:
                controls.append(("←", f"taskv:page:{self.page - 1}"))

            controls.append((f"{self.page + 1}/{self.last_page + 1}", "taskv:preview"))

            if self.page < self.last_page:
                controls.append(("→", f"taskv:page:{self.page + 1}"))

            rows.append(controls)

        if self.rich and (self.session_id is not None or self.stop_action):
            rows.append([])

        if self.session_id is not None:
            rows.append([(self.localization.t(key="tgm.btn_export"), "taskv:export")])

        if self.stop_action:
            rows.append([(self.localization.t(key="tgm.stop_interrupt"), self.stop_action)])

        return rows

    def navigate(self, *, action: str) -> bool:
        """Switch the visible details without changing the original message ID"""
        if action == "plan" and self.plan:
            self.showing_plan = True
            return True

        if action == "preview":
            self.showing_plan = False
            self.selection = None
            self._finished_selection = None
            return True

        if action in ("log:show", "log:hide") and self.has_log and self.selection is None and not self.showing_plan:
            self.showing_log = action == "log:show"
            return True

        target, _, value = action.partition(":")
        index_text, _, detail = value.partition(":")

        if not index_text.isascii() or not index_text.isdecimal():
            return False

        index = int(index_text)

        if target == "page" and not detail and index <= self.last_page:
            self.page = index
            self.showing_plan = False
            self.selection = None
            self._finished_selection = None
            return True

        entry = self.entries.get(index)

        if target == "run" and not detail and entry is not None:
            self.showing_plan = False
            self.selection = index
            self._finished_selection = None
            self.page = list(self.entries).index(index) // self.page_size

            if isinstance(entry, SubagentView):
                entry.navigate(action="overview")

            return True

        entry = self._finished_selection or entry
        return target == "detail" and self.selection == index and isinstance(entry, SubagentView) and entry.navigate(action=detail)

    async def refresh(self, *, live_summary: Callable[[], str]) -> bool:
        """Render the current card and remember successful edits"""
        async with self._edit_lock:
            if self.showing_plan:
                text = self.plan
                rows = [[(self.localization.t(key="tgm.task_preview_back"), "taskv:preview")]]
            elif self.selection is None:
                text = self.summary

                if text is None:
                    text = live_summary()

                if self.has_log and not self.showing_log:
                    sections = text.split("\n\n", 3)
                    text = "\n\n".join(sections[:2] + sections[3:])

                rows = self._preview_rows()

                if self.stream_status or (self.rich and self.has_log and self.showing_log):
                    sections = text.split("\n\n", 2)

                    if self.stream_status:
                        sections.insert(2, f"<i>{self.stream_status}</i>")

                    if self.rich:
                        sections.insert(2, "\u00a0")

                    text = "\n\n".join(sections)
            else:
                entry = self._finished_selection or self.entries[self.selection]
                text = entry.render()
                rows = [[(self.localization.t(key="tgm.task_preview_back"), "taskv:preview")]]

                if isinstance(entry, SubagentView):
                    rows.extend(entry.keyboard_rows(prefix=f"taskv:detail:{self.selection}:"))

            rendered = text, rows

            if rendered != self._last_render:
                if not await self.edit(message_id=self.message_id, text=text, rows=rows, rich=self.rich):
                    return False

                self._last_render = rendered

            return True
