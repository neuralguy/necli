import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.methods import SendMessage

from necli.application.agent.stream import LiveStream
from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived, TurnCompleted
from necli.interfaces.telegram.bridge import split_html_for_telegram
from necli.interfaces.telegram.event_mirror import format_assistant
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.projection import TelegramProjection
from tests.telegram.test_transport_output import start_with_handler


class FakeBot:
    def __init__(self):
        self.messages = {}
        self.sends = []
        self.edits = []
        self.changed = asyncio.Event()
        self.session = SimpleNamespace(close=self.close)

    async def close(self):
        pass

    async def send_message(self, *, text, **kwargs):
        message_id = len(self.sends) + 1
        self.sends.append(text)
        self.messages[message_id] = text
        self.changed.set()
        return SimpleNamespace(message_id=message_id)

    async def edit_message_text(self, *, message_id, text, **kwargs):
        self.edits.append(text)
        self.messages[message_id] = text
        self.changed.set()

    async def delete_message(self, *, message_id, **kwargs):
        del self.messages[message_id]
        self.changed.set()


async def wait_for(bot, predicate):
    while not predicate():
        bot.changed.clear()
        await asyncio.wait_for(bot.changed.wait(), timeout=2)


def handler_for(bridge, settings):
    return TelegramEventHandler(bridge=bridge, settings=settings, localization=bridge.localization, projection=TelegramProjection(), on_subagent_run=lambda **kwargs: None)


@pytest.mark.asyncio
async def test_sender_fifo_and_shutdown_drains(monkeypatch):
    bridge, _ = await start_with_handler(monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    for index in range(1500):
        bridge.send(text=str(index))
    await bridge.stop()
    assert bot.sends == [str(index) for index in range(1500)]
    assert not any(event['event_name'] == 'telegram.send_queue.drain_failed' for event in bridge.diagnostics.events)


@pytest.mark.asyncio
@pytest.mark.parametrize('cancelled', [False, True])
async def test_sender_stream_snapshots_and_long_final(monkeypatch, cancelled):
    bridge, _ = await start_with_handler(monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    bridge.begin_turn()
    handler = handler_for(bridge, bridge.services.settings)
    handler.emit(event=StreamChunkReceived(text='first'))
    await wait_for(bot, lambda: len(bot.sends) == 1)
    handler.emit(event=StreamChunkReceived(text='first second'))
    await wait_for(bot, lambda: len(bot.edits) == 1)
    assert bot.edits[0] == 'first second'
    text = ('alpha & beta < gamma > delta\n' * 600)
    handler.emit(event=ModelResponseReceived(text=text, cancelled=cancelled))
    await bridge.stop()
    formatted = format_assistant(text=text, cancelled=cancelled, settings=bridge.services.settings)
    assert formatted is not None
    chunks = list(bot.messages.values())
    assert chunks == split_html_for_telegram(text=formatted)
    assert ('[Interrupted]' in ''.join(chunks)) is cancelled
    assert 'first second' not in ''.join(chunks)
    assert len(bot.sends) > 1
    assert all(len(chunk) <= 4096 for chunk in bot.messages.values())
    assert not any(event['event_name'] == 'telegram.send_queue.drain_failed' for event in bridge.diagnostics.events)


@pytest.mark.parametrize("kind", ["text", "finish"])
async def test_reasoning_stream_keeps_its_place_before_answer_preview(monkeypatch, kind):
    """Commit the latest reasoning to the first message without duplicating it"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)
    first = "💭 <i>Thinking</i>\n<blockquote>Planning</blockquote>"
    complete = "💭 <i>Thinking</i>\n<blockquote>Planning &amp; checking</blockquote>"

    try:
        bridge.begin_turn()
        handler.emit(event=StreamChunkReceived(text="Planning", kind="reasoning"))
        handler.emit(event=StreamChunkReceived(text="Answer preview", kind=kind))
        await wait_for(bot=bot, predicate=lambda: len(bot.messages) == 2)
        assert list(bot.messages.values()) == [first, "Answer preview"]

        handler.emit(event=StreamChunkReceived(text="Planning & checking", kind="reasoning"))
        handler.emit(event=ModelResponseReceived(text="Final answer", reasoning="Planning & checking"))
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(2) == "Final answer")
        assert list(bot.messages.values()) == [complete, "Final answer"]
        assert bot.sends == [first, "Answer preview"]
    finally:
        await bridge.stop()


async def test_long_escaped_reasoning_stays_in_the_message_above_the_answer(monkeypatch):
    """Keep even heavily escaped reasoning in one editable Telegram message"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)
    reasoning = "Start " + "&" * 1500 + " end"

    try:
        bridge.begin_turn()
        handler.emit(event=StreamChunkReceived(text="Start", kind="reasoning"))
        handler.emit(event=StreamChunkReceived(text="Answer preview"))
        await wait_for(bot=bot, predicate=lambda: len(bot.messages) == 2)
        handler.emit(event=ModelResponseReceived(text="Final answer", reasoning=reasoning))
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(2) == "Final answer")
        assert len(bot.messages) == 2
        assert bot.messages[1].endswith(" end</blockquote>")
        assert "&amp;" in bot.messages[1]
    finally:
        await bridge.stop()


async def test_reasoning_first_available_at_completion_appears_above_answer(monkeypatch):
    """Reuse the preview slot for reasoning that was not streamed by the provider"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)

    try:
        bridge.begin_turn()
        handler.emit(event=StreamChunkReceived(text="Answer preview"))
        await wait_for(bot=bot, predicate=lambda: bot.sends == ["Answer preview"])
        handler.emit(event=ModelResponseReceived(text="Final answer", reasoning="Finalized thinking"))
        await wait_for(bot=bot, predicate=lambda: bot.messages.get(2) == "Final answer")
        assert list(bot.messages.values()) == ["💭 <i>Thinking</i>\n<blockquote>Finalized thinking</blockquote>", "Final answer"]
    finally:
        await bridge.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
async def test_sender_retries_rate_limited_answer_before_following_messages(monkeypatch, streamed):
    """Retain rejected answer chunks and preserve delivery order after rate limiting"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    bridge.begin_turn()
    handler = handler_for(bridge=bridge, settings=bridge.services.settings)

    if streamed:
        handler.emit(event=StreamChunkReceived(text="preview"))
        await wait_for(bot=bot, predicate=lambda: len(bot.sends) == 1)
        bot.edit_message_text = AsyncMock(side_effect=RuntimeError("message cannot be edited"))

    original_send = bot.send_message
    attempts = []
    delays = []
    original_sleep = asyncio.sleep

    async def send_message(*, text, **kwargs):
        """Reject the same chunk repeatedly before accepting it"""
        attempts.append(text)

        if len(attempts) <= 2:
            raise TelegramRetryAfter(
                method=SendMessage(chat_id=1, text=text),
                message="Too Many Requests",
                retry_after=3,
            )

        return await original_send(text=text, **kwargs)

    async def sleep(*, delay):
        """Record requested backoff without delaying the test"""
        delays.append(delay)
        await original_sleep(delay=0)

    bot.send_message = send_message
    monkeypatch.setattr("necli.interfaces.telegram.bridge.asyncio.sleep", sleep)
    text = "complete answer\n" * 600
    formatted = format_assistant(text=text, cancelled=False, settings=bridge.services.settings)
    expected = split_html_for_telegram(text=formatted)
    handler.emit(event=ModelResponseReceived(text=text))
    bridge.send(text="following message")
    await wait_for(bot=bot, predicate=lambda: bot.sends and bot.sends[-1] == "following message")
    await bridge.stop()
    delivered = bot.sends

    if streamed:
        delivered = delivered[1:]

    assert delivered == [*expected, "following message"]
    assert attempts == [expected[0], expected[0], *expected, "following message"]
    assert delays.count(3) == 2
    assert not any(event["event_name"] == "telegram.send.direct_failed" for event in bridge.diagnostics.events)


@pytest.mark.parametrize("error_type", [TelegramNetworkError, TelegramServerError])
@pytest.mark.parametrize("streamed", [False, True])
async def test_sender_retries_middle_chunk_after_transient_failure(monkeypatch, streamed, error_type):
    """Retry only the failed chunk and keep the following message behind the full answer"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    text = "".join(f"Line {index} of the complete answer\n" for index in range(600))
    chunks = split_html_for_telegram(text=text)
    attempts = []

    async def send(*, text, **kwargs):
        """Fail once on the second chunk of the final answer"""
        attempts.append(text)

        if text == chunks[1] and attempts.count(text) == 1:
            raise error_type(method=SendMessage(chat_id=1, text=text), message="Temporary failure")

        return await original_send(text=text, **kwargs)

    original_send = bot.send_message

    try:
        if streamed:
            bridge.stream_text(text="preview")
            await wait_for(bot=bot, predicate=lambda: bool(bot.sends))

        bot.send_message = send

        if streamed:
            assert bridge.finish_stream(text=text)
        else:
            bridge.send(text=text)

        bridge.send(text="next")
        await wait_for(bot=bot, predicate=lambda: bot.sends[-1:] == ["next"])
        final = list(bot.messages.values())
        assert final == [*chunks, "next"]
        expected_attempts = chunks.copy()

        if streamed:
            expected_attempts.pop(0)

        expected_attempts.insert(expected_attempts.index(chunks[1]), chunks[1])
        assert attempts == [*expected_attempts, "next"]
    finally:
        await bridge.stop()


async def test_unformattable_stream_does_not_stop_sender(monkeypatch):
    """Permit later messages after a stream preview cannot be formatted"""
    bridge, _ = await start_with_handler(monkeypatch=monkeypatch)
    bot = FakeBot()
    bridge._bot = bot

    def split(*, text):
        """Reject only the preview"""
        if text == "unformattable":
            raise ValueError("Malformed preview")

        return split_html_for_telegram(text=text)

    monkeypatch.setattr("necli.interfaces.telegram.bridge.split_html_for_telegram", split)

    try:
        bridge.stream_text(text="unformattable")
        bridge.send(text="next")
        await wait_for(bot=bot, predicate=lambda: bool(bot.sends))
        assert bot.sends == ["next"]
        assert any(event["event_name"] == "telegram.send.item_failed" for event in bridge.diagnostics.events)
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_producer_emits_cumulative_text_snapshots():
    events = []
    context = SimpleNamespace(event_handler=SimpleNamespace(emit=lambda *, event: events.append(event)), diagnostics=SimpleNamespace(record=lambda **kwargs: None))
    stream = LiveStream(model='test', ctx=context)
    await stream.on_text_update(text='first')
    await stream.on_text_update(text='first second')
    assert [event.text for event in events if isinstance(event, StreamChunkReceived)] == ['first', 'first second']


@pytest.mark.asyncio
async def test_sender_silent_turn_does_not_leak(monkeypatch):
    bridge, _ = await start_with_handler(monkeypatch)
    bot = FakeBot()
    bridge._bot = bot
    bridge.services.settings.silent = True
    bridge.begin_turn()
    handler = handler_for(bridge, bridge.services.settings)
    handler.emit(event=StreamChunkReceived(text='private preview'))
    handler.emit(event=TurnCompleted(text="private final", interrupted=False))
    await asyncio.sleep(0)
    assert bot.sends == []
    assert bot.edits == []
    await bridge.stop()
    assert bot.sends == []
    assert any(event['event_name'] == 'telegram.silent_buffer.discarded' for event in bridge.diagnostics.events)
