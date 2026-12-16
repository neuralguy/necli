import time
from dataclasses import replace

from necli.core.models.background import BackgroundJobSnapshot
from necli.core.ports.background import BackgroundProcessControl
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.constants import VIEW_OUTPUT_BUDGET
from necli.interfaces.telegram.view_helpers import clip, escape_html


class BackgroundJobView:
    """Render a running command and its output"""

    def __init__(self, *, localization: Localization, processes: BackgroundProcessControl, snapshot: BackgroundJobSnapshot) -> None:
        """Bind the process to its originating task preview"""
        self.localization = localization
        self.processes = processes
        self.snapshot = snapshot

    @property
    def label(self) -> str:
        """Describe this process on the task preview keyboard"""
        return f"⏳ {clip(text=self.snapshot.command, limit=42)}"

    def finish(self, *, snapshot: BackgroundJobSnapshot) -> None:
        """Retain bounded output after the process is removed from the supervisor"""
        self.snapshot = replace(snapshot, output=snapshot.output[-VIEW_OUTPUT_BUDGET:])

    def render(self) -> str:
        """Show the command, status, elapsed time and live output"""
        snapshot = self.snapshot
        status = self.localization.t(key=f"tgm.job_{snapshot.status}")

        if snapshot.status == "running":
            ended_at = time.monotonic()
            output = self.processes.snapshot_job_output(job_id=snapshot.id, max_chars=VIEW_OUTPUT_BUDGET)
        else:
            ended_at = snapshot.finished_at
            output = snapshot.output

        duration = self.localization.format_duration(seconds=max(0.0, ended_at - snapshot.started_at))

        lines = [
            f"<b>{self.localization.t(key='tgm.bg_title')}</b> · <code>{escape_html(value=snapshot.id)}</code>",
            f"<pre>${escape_html(value=clip(text=snapshot.command, limit=400))}</pre>",
            f"{status} · {duration}",
        ]

        if output.strip() and output.strip() != "(no output)":
            lines.append(f"<pre>{escape_html(value=output)}</pre>")

        return "\n".join(lines)
