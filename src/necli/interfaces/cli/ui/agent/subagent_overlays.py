import asyncio
import shutil

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from necli.core.models.archive import ArchivedMapping
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.text_layout import clip_visible


class TasksOverlay(Overlay):
    """Restore and display compact archived execution logs"""

    expand_height = True
    restore_input_to_bottom = True

    def __init__(self, *, session, render_execution):
        """Store archived runs and injected execution rendering"""
        super().__init__()
        self._runs = session.subagent_runs
        self.render_execution = render_execution
        self._run_index = 0
        self._agent_index = 0
        self._offset = 0
        self._page = 1
        self._total = 0
        # Cache only the currently selected archive, never every agent's log.
        self._buffer_key = None
        self._buffer = None
        self._lines_key = None
        self._lines = []
        self._prepare_task: asyncio.Task | None = None
        self._pending_key = None
        self._load_revision = 0
        self._load_error = ""

    def _source_buffers(self):
        """Return raw archives without deserializing all of them for navigation."""
        if not self._runs:
            return []
        return self._runs[self._run_index].get("buffers", [])

    def _selected_buffer(self):
        """Deserialize just the selected, immutable archived subagent once."""
        buffers = self._source_buffers()
        if not buffers:
            return None
        self._agent_index = max(0, min(self._agent_index, len(buffers) - 1))
        data = buffers[self._agent_index]
        key = (id(self._runs[self._run_index]), self._agent_index, id(data))
        if self._buffer_key != key:
            if self._prepare_task is not None and not self._prepare_task.done():
                self._prepare_task.cancel()
            self._pending_key = None
            self._load_error = ""
            self._buffer_key = key
            if isinstance(data, ArchivedMapping):
                data = data.materialize()

            self._buffer = SubagentBuffer.from_dict(data=data)
            self._lines_key = None
            self._lines = []
        return self._buffer

    def _release_selection(self) -> None:
        """Release the previous worker and prepared rows immediately on navigation"""
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()

        self._pending_key = None
        self._buffer = None
        self._buffer_key = None
        self._lines_key = None
        self._lines = []

    def version(self):
        """Return navigation state used for invalidation"""
        return self._run_index, self._agent_index, self._offset, self._load_revision

    def _prepare_in_background(self, *, key, buffer, width: int) -> bool:
        """Keep the terminal responsive while formatting a large archive."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if self._pending_key == key and self._prepare_task is not None and not self._prepare_task.done():
            return True
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()

        async def prepare():
            try:
                lines = await asyncio.to_thread(
                    self.render_execution, buffer=buffer, width=max(20, width - 6), full=False
                )
                if self._pending_key == key:
                    self._lines = lines
                    self._lines_key = key
                    self._load_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._pending_key == key:
                    self._lines = []
                    self._lines_key = key
                    self._load_error = str(exc)
            finally:
                if self._prepare_task is asyncio.current_task():
                    self._prepare_task = None
                    self._pending_key = None
                    self._load_revision += 1
                    self.invalidate()

        self._pending_key = key
        self._prepare_task = loop.create_task(prepare(), name="tasks-archive-format")
        return True

    def finish(self, result) -> None:
        """Cancel orphaned archive work when the panel closes."""
        if self._prepare_task is not None and not self._prepare_task.done():
            self._prepare_task.cancel()

        self._buffer = None
        self._buffer_key = None
        self._lines = []
        self._lines_key = None
        self._pending_key = None
        super().finish(result=result)

    def render(self, width):
        """Render the current archive page"""
        if self.shell is not None:
            budget = self.shell.overlay_budget()
        else:
            budget = shutil.get_terminal_size(fallback=(80, 24)).lines - 3

        if not self._runs:
            return Panel(renderable=tr(key="tasks.empty"), box=getattr(box, ui_for_render().get(path="borders.subagent")), title=tr(key="tasks.title"), border_style=t(role="accent"), width=width, height=max(3, budget))

        run = self._runs[self._run_index]
        buffers = self._source_buffers()
        buffer = self._selected_buffer()
        lines = []

        if buffer is not None:
            settings = current_ui_settings()
            revision = getattr(settings, "appearance_revision", None)
            theme = revision() if callable(revision) else None
            key = (self._buffer_key, width, id(settings), theme)
            if key != self._lines_key:
                if self._prepare_in_background(key=key, buffer=buffer, width=width):
                    lines = [Text(tr(key="tasks.loading"))]
                else:
                    self._lines = self.render_execution(buffer=buffer, width=max(20, width - 6), full=False)
                    self._lines_key = key
                    lines = self._lines
            else:
                lines = self._lines if not self._load_error else [Text(self._load_error)]

        self._total = len(lines)
        self._page = max(1, budget - 4)
        self._offset = max(0, min(self._offset, max(0, self._total - self._page)))
        visible = lines[self._offset:self._offset + self._page]

        while len(visible) < self._page:
            visible.append(Text())

        agent_name = ""

        if buffer is not None:
            agent_name = buffer.label or tr(key="subagent.short_n", n=buffer.index + 1)

        title = (
            f" {tr(key='tasks.title')}{ui_for_render().get(path='symbols.separator')}"
            f"{run.get('name', 'subagents')}"
            f"{ui_for_render().get(path='symbols.separator')}{agent_name}"
        )
        subtitle = (
            f"{tr(key='tasks.position_run', run=self._run_index + 1, runs=len(self._runs))}"
            f"{ui_for_render().get(path='symbols.separator')}"
            f"{tr(key='tasks.position_agent', agent=self._agent_index + 1, agents=len(buffers))}"
        )
        return Panel(renderable=Group(*visible), box=getattr(box, ui_for_render().get(path="borders.subagent")), title=clip_visible(s=title, width=max(8, width - 2)), subtitle=f" {subtitle} ", subtitle_align="right", border_style=t(role="accent"), padding=tuple(ui_for_render().get(path="paddings.subagent_panel")), width=width, height=max(3, budget))

    def hint(self):
        """Return archive navigation hints"""
        separator = ui_for_render().get(path="symbols.separator")
        return separator.join(
            tr(key=key)
            for key in (
                "tasks.hint_runs", "tasks.hint_agents", "tasks.hint_scroll",
                "tasks.hint_edges", "tasks.hint_close",
            )
        )

    def handle_key(self, key, event):
        """Handle run, task, and page navigation"""
        if key in ("escape", "c-c", "q", "Q"):
            self.finish(result=None)
        elif key in ("left", "h") and self._runs:
            self._release_selection()
            self._run_index = max(0, self._run_index - 1)
            self._agent_index = 0
            self._offset = 0
        elif key in ("right", "l") and self._runs:
            self._release_selection()
            self._run_index = min(len(self._runs) - 1, self._run_index + 1)
            self._agent_index = 0
            self._offset = 0
        elif key in ("up", "k", "c-p") and self._runs:
            self._release_selection()
            self._agent_index = max(0, self._agent_index - 1)
            self._offset = 0
        elif key in ("down", "j", "c-n") and self._runs:
            self._release_selection()
            self._agent_index = min(max(0, len(self._source_buffers()) - 1), self._agent_index + 1)
            self._offset = 0
        elif key == "pageup":
            self._offset = max(0, self._offset - self._page)
        elif key == "pagedown":
            self._offset += self._page
        elif key == "home":
            self._offset = 0
        elif key == "end":
            self._offset = self._total

        return True
