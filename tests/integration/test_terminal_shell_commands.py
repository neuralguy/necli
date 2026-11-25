import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console

from necli.core.ports.events import NullEventSink
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.infrastructure.tools.shell import shell_environment
from necli.interfaces.cli.commands import shell_command
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, reset_shell
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_TG, SUBMIT_USER
from necli.interfaces.shared.localization import Localization


@pytest.mark.parametrize("text", ["!pwd", "!  pwd | sort && pwd & wait\n", "hello !pwd"])
def test_submission_preserves_shell_text_and_input_history(text):
    """Keep direct shell syntax intact and available in input history"""
    history = Mock()
    history.resolve.side_effect = lambda *, string: string
    history.load_history_strings.return_value = []
    owner = SimpleNamespace(
        _notice_text="", submission_history_transform=None,
        submission_text_transform=None, submissions=asyncio.Queue(),
        input_buffer=SimpleNamespace(history=history, reset=Mock()),
        _mascot_complete=False, _set_mascot_hint=Mock(), _trim_history=Mock(),
    )
    Shell._submit_text(self=owner, text=text)
    assert owner.submissions.get_nowait() == (SUBMIT_USER, text)
    history.append_entry.assert_called_once_with(string=text, display=text, blocks={})


def test_shell_input_bypasses_agent_and_telegram_mirroring():
    """Route only terminal bang-prefix input to direct execution"""
    calls = []

    async def execute(*, command):
        """Record unchanged shell input"""
        calls.append(("shell", command))

    async def scenario():
        """Dispatch direct commands alongside ordinary and remote input"""
        submissions = asyncio.Queue()
        adapter = InteractiveAdapter(
            shell=SimpleNamespace(submissions=submissions),
            queue=SimpleNamespace(
                submit_user=lambda *, text: calls.append(("user", text)),
                submit_telegram=lambda *, text: calls.append(("telegram", text)),
            ),
            background_command="resume", run_immediate=None, run_shell=execute,
            interrupt=Mock(), mirror_user=lambda *, text: calls.append(("mirror", text)),
            mark_working=Mock(), on_task_done=lambda task: task.result(), refresh_appearance=Mock(),
        )

        for submission in [(SUBMIT_USER, "!"), (SUBMIT_USER, "! \n"),
                           (SUBMIT_USER, "!pwd | sort && pwd & wait\n"),
                           (SUBMIT_USER, "explain !pwd"), (SUBMIT_TG, "!pwd"), (SUBMIT_EOF, None)]:
            submissions.put_nowait(item=submission)

        await adapter.run()
        await asyncio.gather(*adapter.immediate_tasks)
        adapter.mark_working.assert_called_with()
        assert adapter.mark_working.call_count == 2

    asyncio.run(main=scenario())
    assert calls == [("mirror", "explain !pwd"), ("user", "explain !pwd"),
                     ("telegram", "!pwd"), ("shell", "pwd | sort && pwd & wait\n")]


@pytest.mark.parametrize(
    "command,output,exit_code",
    [("pwd", None, 0),
     ("printf 'hello world\\n' | tr ' ' '_' && printf 'done\\n' & wait\nprintf 'tail\\n'", "hello_world\ndone\ntail", 0),
     ("printf 'failure\\n' >&2\nexit 7", "[stderr] failure", 7)],
)
def test_direct_shell_runs_real_process_without_agent_notifications(tmp_path, monkeypatch, command, output, exit_code):
    """Execute workspace commands and retain failures without waking the model"""
    rendered = Mock()
    monkeypatch.setattr(shell_command, "show_tool_combined", rendered)
    processes = BackgroundSupervisor(event_sink=NullEventSink())
    shell = SimpleNamespace(attach_rows=Mock(), detach_rows=Mock(), print_block=Mock(), ensure_static_blank=Mock())

    try:
        asyncio.run(main=shell_command.run_shell_command(
            command=command, cwd=str(tmp_path), env=shell_environment(working_dir=str(tmp_path)),
            processes=processes, shell=shell,
        ))
        result = rendered.call_args.kwargs["result"]
        assert rendered.call_args.kwargs["lead_frame"] == "!"
        assert result.exit_code == exit_code

        if output is None:
            assert result.output.strip() == str(tmp_path)
        else:
            assert result.output.strip() == output

        assert processes.drain() == []
        assert not processes.running()
        shell.detach_rows.assert_called_once_with(key=shell.attach_rows.call_args.kwargs["key"])
    finally:
        processes.close()


@pytest.mark.parametrize("command", ["printf 'result\\n'", "exit 0", "printf 'failure\\n' >&2; exit 7"])
def test_direct_shell_output_ends_with_one_blank_row(tmp_path, bound_ui_settings, command):
    """Separate completed direct commands from the dynamic area in terminal output"""
    output = StringIO()
    shell = ShellOutputMixin()
    shell.app = None
    shell.term = Console(file=output, width=80, color_system=None)
    shell.ui = UiDependencies(
        settings=bound_ui_settings, localization=Localization(settings=bound_ui_settings), display=None,
    )
    shell._static_tail_blank = True
    shell.attach_rows = Mock()
    shell.detach_rows = Mock()
    processes = BackgroundSupervisor(event_sink=NullEventSink())
    token = bind_shell(shell=shell)

    try:
        asyncio.run(main=shell_command.run_shell_command(
            command=command, cwd=str(tmp_path), env=shell_environment(working_dir=str(tmp_path)),
            processes=processes, shell=shell,
        ))
        text = output.getvalue()
        assert text.strip()
        assert text.endswith("\n\n")
        assert not text.endswith("\n\n\n")
        assert shell.static_tail_blank()
    finally:
        reset_shell(token=token)
        processes.close()


@pytest.mark.parametrize("command,output", [("sleep 30", ""), ("printf 'ready\\n'; sleep 30", "ready\n")])
def test_direct_shell_row_opens_live_menu_and_cancels_real_process(tmp_path, monkeypatch, bound_ui_settings, command, output):
    """Open live output without printing static text and stop the managed process"""
    rendered = Mock()
    monkeypatch.setattr(shell_command, "show_tool_combined", rendered)
    processes = BackgroundSupervisor(event_sink=NullEventSink())
    rows = {}
    started = asyncio.Event()

    def attach(*, key, group):
        """Expose the running command row"""
        rows[key] = group
        started.set()

    async def scenario():
        """Open the running command menu and cancel through its key handler"""
        shell = SimpleNamespace(
            attach_rows=attach, detach_rows=Mock(), print_block=Mock(),
            ensure_static_blank=Mock(), run_overlay=AsyncMock(), invalidate=Mock(),
        )
        task = asyncio.create_task(coro=shell_command.run_shell_command(
            command=command, cwd=str(tmp_path),
            env=shell_environment(working_dir=str(tmp_path)), processes=processes, shell=shell,
        ))
        await started.wait()

        for _attempt in range(500):
            if processes.snapshot_job_output(job_id="bg-1") == output:
                break

            await asyncio.sleep(delay=0.01)
        else:
            raise AssertionError("Shell command did not produce output")

        group = next(iter(rows.values()))
        group.open()
        await asyncio.sleep(delay=0)
        shell.run_overlay.assert_awaited_once()
        overlay = shell.run_overlay.call_args.kwargs["overlay"]
        overlay.version()
        assert overlay.job.command == command
        assert overlay.job.revision == processes.snapshot(job_id="bg-1").revision
        assert overlay.snapshot_output(job_id=overlay.job.id) == output
        lines = [line.plain for line in overlay._lines(width=80)]
        assert f"  {command}" in lines

        if output:
            assert "  ready" in lines
        else:
            assert f"  {Localization(settings=bound_ui_settings).t(key='background.no_output')}" in lines

        shell.print_block.assert_not_called()
        overlay.handle_key(key="c-x", event=None)

        await asyncio.wait_for(fut=task, timeout=5)
        assert rendered.call_args.kwargs["result"].status == "error"
        assert processes.drain() == []
        assert processes.consume_interruptions() == ()

    try:
        asyncio.run(main=scenario())
    finally:
        processes.close()
