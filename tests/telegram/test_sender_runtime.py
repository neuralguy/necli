import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.stream import LiveStream
from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived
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
    handler.emit(event=ModelResponseReceived(text='private final'))
    await asyncio.sleep(0)
    assert bot.sends == []
    assert bot.edits == []
    assert 'private final' in bridge._silent_buffer[0][0]
    await bridge.stop()
    assert bot.sends == []
    assert any(event['event_name'] == 'telegram.silent_buffer.discarded' for event in bridge.diagnostics.events)
