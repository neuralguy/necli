import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived
from necli.interfaces.cli.commands.agent_queue import AgentQueue
from necli.interfaces.telegram.event_mirror import format_assistant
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


@pytest.mark.asyncio
async def test_completion_preview_remains_buffered_in_silent_mode(*, monkeypatch):
    """Keep completion previews private while releasing the final answer after a silent turn"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    bridge.services.settings.silent = True
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)

    try:
        bridge.begin_turn()
        handler.emit(event=StreamChunkReceived(text="private preview", kind="finish"))
        handler.emit(event=ModelResponseReceived(text="final answer"))
        assert bridge._send_queue.empty()
        assert bot.sends == []
        assert bot.edits == []
        await bridge.end_turn()
        expected = format_assistant(text="final answer", cancelled=False, settings=bridge.services.settings)
        await wait_for(bot=bot, predicate=lambda: bot.sends == [expected])
        assert bot.messages == {1: expected}
    finally:
        await bridge.stop()
