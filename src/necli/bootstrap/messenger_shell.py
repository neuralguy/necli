import asyncio

from necli.application.frontend.dependencies import FrontendServices
from necli.core.models.tools import ToolResult
from necli.core.ports.background import BackgroundProcessControl
from necli.infrastructure.tools.shell import shell_environment


async def run_owned_shell(command: str, *, services: FrontendServices, processes: BackgroundProcessControl) -> ToolResult:
    """Run a local operator command outside the agent queue and retain its output"""
    cwd = str(services.runtime.working_directory)
    job_id = processes.start_background(
        command=command, cwd=cwd, env=shell_environment(working_dir=cwd),
        visible=False, deliver_result=False, retain_full_output=True,
    )
    waiter = asyncio.create_task(coro=asyncio.to_thread(processes.wait_background_result, job_id=job_id))

    try:
        return await asyncio.shield(arg=waiter)
    except asyncio.CancelledError:
        processes.cancel_background(job_id=job_id)
        await waiter
        raise
