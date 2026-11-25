import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.shell import shell_environment
from necli.interfaces.cli.commands.shell_command import run_shell_command


def test_terminal_shutdown_cancels_direct_shell_process(tmp_path):
    """Release the managed process when terminal cleanup cancels its task"""
    processes = BackgroundSupervisor(event_sink=NullEventSink())
    attached = asyncio.Event()
    shell = SimpleNamespace(attach_rows=lambda **kwargs: attached.set(), detach_rows=Mock(), print_block=Mock())

    async def scenario():
        """Cancel the terminal coroutine after the child process starts producing output"""
        task = asyncio.create_task(coro=run_shell_command(
            command="printf 'ready\\n'; sleep 30", cwd=str(tmp_path),
            env=shell_environment(working_dir=str(tmp_path)), processes=processes, shell=shell,
        ))
        await attached.wait()

        for _attempt in range(500):
            if processes.snapshot_job_output(job_id="bg-1"):
                break

            await asyncio.sleep(delay=0.01)
        else:
            raise AssertionError("Shell command did not produce output")

        task.cancel()

        try:
            await asyncio.wait_for(fut=task, timeout=5)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Terminal shell task did not propagate cancellation")

        assert processes.snapshot(job_id="bg-1") is None
        assert processes.drain() == []
        shell.detach_rows.assert_called_once_with(key="terminal-shell-bg-1")

    try:
        asyncio.run(main=scenario())
    finally:
        processes.close()
