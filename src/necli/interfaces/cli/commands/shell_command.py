import asyncio
from contextlib import suppress

from necli.core.models.tools import ToolCall
from necli.core.ports.background import BackgroundProcessControl
from necli.interfaces.cli.ui.agent.background_view import BackgroundTaskView
from necli.interfaces.cli.ui.agent.tool_view import show_tool_combined
from necli.interfaces.cli.ui.rows import RowGroup


async def run_shell_command(*, command: str, cwd: str, env: dict[str, str], processes: BackgroundProcessControl, shell) -> None:
    """Execute direct terminal input without adding it to the model conversation"""
    job_id = processes.start_background(command=command, cwd=cwd, env=env, visible=False, deliver_result=False)
    key = f"terminal-shell-{job_id}"
    view = BackgroundTaskView(
        job=processes.snapshot_job_state(job_id=job_id),
        cancel_job=processes.cancel_background,
        snapshot_output=processes.snapshot_job_output,
        snapshot_job=processes.snapshot_job_state,
    )
    view.shell = shell
    shell.attach_rows(
        key=key,
        group=RowGroup(
            label_fn=lambda: f"!{' '.join(command.split())}",
            open_fn=view.open,
            kind="task",
            cancel_fn=lambda: processes.cancel_background(job_id=job_id),
        ),
    )
    waiter = asyncio.create_task(coro=asyncio.to_thread(processes.wait_background_result, job_id=job_id))

    try:
        result = await asyncio.shield(arg=waiter)
    except asyncio.CancelledError:
        processes.cancel_background(job_id=job_id)
        await waiter
        raise
    finally:
        shell.detach_rows(key=key)
        view.shell = None

        if view.overlay_task is not None:
            view.overlay_task.cancel()

            with suppress(asyncio.CancelledError):
                await view.overlay_task

    show_tool_combined(
        call=ToolCall(command=command, tool_name="shell", args={"command": command, "background": False}),
        result=result,
        lead_frame="!",
    )
    shell.ensure_static_blank()
