import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from necli.core.models.agent_events import ModelResponseReceived, StatusChanged, StreamChunkReceived, ToolFinished, TurnCompleted
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.telegram.event_mirror import format_assistant, format_tool_result
from tests.telegram.test_sender_runtime import FakeBot, handler_for, wait_for
from tests.telegram.test_transport_output import start_with_handler


@pytest.mark.asyncio
async def test_terminal_queue_streams_next_completion_before_turn_finishes(*, monkeypatch):
    """Deliver completion previews for consecutive terminal turns through the real sender"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    second_started = asyncio.Event()

    async def run_turn(texts):
        """Hold each queued turn open after publishing its completion preview"""
        bridge.begin_turn()
        handler.emit(event=StreamChunkReceived(text=f"{texts[0]} preview", kind="finish"))

        if texts == ["first"]:
            await release_first.wait()
        else:
            second_started.set()
            await release_second.wait()

        handler.emit(event=ModelResponseReceived(text=f"{texts[0]} final"))
        await bridge.end_turn()

    queue = AgentQueue(
        run_turn=run_turn, run_slash=AsyncMock(), localization=MagicMock(),
        diagnostics=MagicMock(), is_waiting=lambda: False,
    )

    try:
        queue.submit_user(text="first")
        queue.submit_user(text="second")
        queue.start()
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(1) == "first preview")
        assert not release_first.is_set()
        release_first.set()
        await asyncio.wait_for(fut=second_started.wait(), timeout=2)
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(2) == "second preview")
        assert not release_second.is_set()
        assert bot.messages[1] == format_assistant(text="first final", cancelled=False, settings=bridge.services.settings)
        handler.emit(event=StreamChunkReceived(text="second updated preview", kind="finish"))
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(2) == "second updated preview")
        assert bot.messages[1] == format_assistant(text="first final", cancelled=False, settings=bridge.services.settings)
        release_second.set()
        await wait_for(
            bot=bot,
            predicate=lambda: bot.messages.get(2) == format_assistant(text="second final", cancelled=False, settings=bridge.services.settings),
        )
        queue._diagnostics.record.assert_not_called()
    finally:
        await queue.stop()
        await bridge.stop()


@pytest.mark.parametrize("tool_dump", [False, True])
async def test_silent_turn_delivers_tools_by_preference_and_only_the_final_answer(*, monkeypatch, tool_dump):
    """Check real sender output, including the final task card update before delivery"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    bridge.pin_message_by_id = AsyncMock(return_value=True)
    settings = bridge.services.settings
    settings.silent = True
    settings.tool_dump = tool_dump
    handler = handler_for(bridge=bridge, settings=settings)
    call = ToolCall(command="read", tool_name="read", args={"path": "a.txt"})
    result = ToolResult(name="read", status="ok", output="contents")
    second_call = ToolCall(command="read", tool_name="read", args={"path": "b.txt"})
    second_result = ToolResult(name="read", status="error", output="missing", exit_code=1)

    try:
        bridge.begin_turn()
        await bridge.begin_task_status(text="Task card")
        handler.emit(event=StreamChunkReceived(text="private reasoning", kind="reasoning"))
        handler.emit(event=StreamChunkReceived(text="private preview", kind="finish"))
        handler.emit(event=ModelResponseReceived(text="intermediate reply", reasoning="private reasoning"))
        handler.emit(event=ToolFinished(call=call, result=result))
        await bridge.end_turn(waiting=True)
        handler.emit(event=StatusChanged(message="background progress"))
        handler.emit(event=ToolFinished(call=second_call, result=second_result))
        assert bridge._send_queue.empty()
        assert bot.sends == ["Task card"]
        assert bot.edits == []

        bridge.begin_turn()
        handler.emit(event=ModelResponseReceived(text="another intermediate reply"))
        handler.emit(event=TurnCompleted(text="final answer", interrupted=False))
        await bridge.end_turn()
        assert len(bot.edits) == 1
        expected = ["Task card"]

        if tool_dump:
            for tool_call, outcome in ((call, result), (second_call, second_result)):
                expected.append(format_tool_result(call=tool_call, result=outcome, settings=settings, localization=bridge.localization))

        answer = format_assistant(text="final answer", cancelled=False, settings=settings)
        expected.append(answer)
        await wait_for(bot=bot, predicate=lambda: answer in bot.sends)
        assert bot.sends == expected
    finally:
        await bridge.stop()
