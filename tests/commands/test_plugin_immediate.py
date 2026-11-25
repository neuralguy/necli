import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console

from necli.interfaces.cli.commands import command_dispatch
from necli.interfaces.cli.commands.agent_queue import AgentQueue
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_SLASH


@pytest.mark.parametrize(argnames="command", argvalues=["/plugin", "/plugin list"])
@pytest.mark.asyncio
async def test_plugin_commands_dispatch_immediately_without_changing_pending_input(command):
    """Route plugin management immediately without changing pending input"""
    submissions = asyncio.Queue()
    queue = SimpleNamespace(busy=True, pending=["waiting input"], submit_slash=Mock())
    immediate = AsyncMock()
    adapter = InteractiveAdapter(
        shell=SimpleNamespace(submissions=submissions),
        queue=queue,
        background_command="resume",
        run_immediate=immediate,
        interrupt=Mock(),
        mirror_user=Mock(),
        mark_working=Mock(),
        on_task_done=lambda task: task.result(),
        refresh_appearance=Mock(),
    )
    submissions.put_nowait(item=(SUBMIT_SLASH, command))
    submissions.put_nowait(item=(SUBMIT_EOF, None))
    await adapter.run()
    await asyncio.gather(*adapter.immediate_tasks)
    immediate.assert_awaited_once_with(text=command)
    queue.submit_slash.assert_not_called()
    assert queue.pending == ["waiting input"]


@pytest.mark.parametrize(argnames="busy", argvalues=[False, True])
@pytest.mark.asyncio
async def test_plugin_instruction_is_queued_without_running_an_agent_turn(monkeypatch, busy):
    """Queue expanded instructions through the immediate dispatch boundary"""
    run_turn = AsyncMock()
    queue = AgentQueue(
        run_turn=run_turn, run_slash=AsyncMock(),
        localization=Mock(), diagnostics=Mock(), is_waiting=lambda: False,
    )
    queue.busy = busy
    monkeypatch.setattr(
        target=command_dispatch, name="_handle_slash",
        value=AsyncMock(return_value=SlashResult(plugin_prompt="Review changed files")),
    )
    monkeypatch.setattr(target=command_dispatch, name="handle_slash_result", value=AsyncMock())
    monkeypatch.setattr(target=command_dispatch, name="_refresh_status", value=Mock())
    monkeypatch.setattr(target=command_dispatch, name="_queue_background_resume", value=Mock())
    state = SimpleNamespace(
        shell=Mock(), cur_model="test", session=object(), agent_queue=queue,
        agent_run=SimpleNamespace(context=SimpleNamespace(skills=object())),
        frontend_services=Mock(), insights_tasks=None, insights_generate=None,
        settings_action=None, telegram_bridge=None, projection=Mock(),
    )
    await command_dispatch._run_immediate_slash(
        state=state, text="/plugin run demo:review", slash_lock=asyncio.Lock(),
        console=Console(file=StringIO()),
    )
    run_turn.assert_not_awaited()
    batch = await queue._next_batch()
    assert [(item.kind, item.text) for item in batch] == [("user", "Review changed files")]
    state.frontend_services.diagnostics.record.assert_not_called()
