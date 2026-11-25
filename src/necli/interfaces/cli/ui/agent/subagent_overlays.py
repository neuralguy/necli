import shutil

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.text_layout import clip_visible


class TasksOverlay(Overlay):
    """Restore and display complete archived execution logs"""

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

    def _buffers(self):
        """Restore buffers for the selected archived run"""
        if not self._runs:
            return []

        return [SubagentBuffer.from_dict(data=data) for data in self._runs[self._run_index].get("buffers", [])]

    def version(self):
        """Return navigation state used for invalidation"""
        return self._run_index, self._agent_index, self._offset

    def render(self, width):
        """Render the current archive page"""
        if self.shell is not None:
            budget = self.shell.overlay_budget()
        else:
            budget = shutil.get_terminal_size(fallback=(80, 24)).lines - 3

        if not self._runs:
            return Panel(renderable=tr(key="tasks.empty"), box=getattr(box, ui_for_render().get(path="borders.subagent")), title=tr(key="tasks.title"), border_style=t(role="accent"), width=width, height=max(3, budget))

        run = self._runs[self._run_index]
        buffers = self._buffers()
        buffer = None

        if buffers:
            self._agent_index = min(self._agent_index, len(buffers) - 1)
            buffer = buffers[self._agent_index]

        lines = []

        if buffer is not None:
            lines = self.render_execution(buffer=buffer, width=max(20, width - 6), full=True)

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
            self._run_index = max(0, self._run_index - 1)
            self._agent_index = 0
            self._offset = 0
        elif key in ("right", "l") and self._runs:
            self._run_index = min(len(self._runs) - 1, self._run_index + 1)
            self._agent_index = 0
            self._offset = 0
        elif key in ("up", "k", "c-p") and self._runs:
            self._agent_index = max(0, self._agent_index - 1)
            self._offset = 0
        elif key in ("down", "j", "c-n") and self._runs:
            self._agent_index = min(max(0, len(self._buffers()) - 1), self._agent_index + 1)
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
