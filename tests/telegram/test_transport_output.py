import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Message

from necli.core.models.agent_events import ModelResponseReceived, StreamChunkReceived, TurnCompleted
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.projection import TelegramProjection


class Settings:
    def __init__(self, silent=False):
        self.silent = silent
        self.tool_dump = True

    def get(self, *, key, default=None):
        """Return the transport settings used by the scenario"""
        if key == "telegram_silent_mode":
            return self.silent
        elif key == "telegram_silent_tool_dump":
            return self.tool_dump

        return default


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, **kwargs):
        self.events.append(kwargs)


def make_bridge(silent=False):
    settings = Settings(silent)
    bridge = TelegramBridge(services=SimpleNamespace(settings=settings, background=SimpleNamespace(running=lambda: False)), localization=SimpleNamespace(t=lambda **kw: kw['key']), diagnostics=Diagnostics())
    bridge._running = True
    bridge._chat_id = 1
    bridge._send_queue = asyncio.Queue()
    bridge._bot = SimpleNamespace(send_message=AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=1)), edit_message_text=AsyncMock(), delete_message=AsyncMock())
    return bridge, settings


@pytest.mark.asyncio
@pytest.mark.parametrize('cancelled,silent', [(False, False), (True, False), (False, True)])
async def test_stream_final_updates_message_or_buffers_in_silent_mode(cancelled, silent):
    bridge, settings = make_bridge(silent)
    bridge.begin_turn()
    handler = TelegramEventHandler(bridge=bridge, settings=settings, localization=bridge.localization, projection=TelegramProjection(), on_subagent_run=lambda **kw: None)
    handler.emit(StreamChunkReceived(text='partial'))
    if not silent:
        await bridge._deliver_stream(bridge._send_queue.get_nowait())
        assert bridge._bot.send_message.await_args.kwargs['text'] == 'partial'
    handler.emit(ModelResponseReceived(text='complete', cancelled=cancelled))
    if silent:
        assert bridge._bot.send_message.await_count == 0
        assert bridge._send_queue.empty()
        handler.emit(event=TurnCompleted(text="complete", interrupted=False))
        await bridge.end_turn()
        assert bridge._send_queue.get_nowait() == ("complete", None)
    else:
        await bridge._deliver_stream(bridge._send_queue.get_nowait())
        assert 'complete' in bridge._bot.edit_message_text.await_args.kwargs['text']
        assert ('Interrupted' in bridge._bot.edit_message_text.await_args.kwargs['text']) == cancelled


@pytest.mark.asyncio
async def test_approval_sends_every_chunk_with_buttons_last(monkeypatch):
    import necli.interfaces.telegram.bridge as module
    bridge, _ = make_bridge()
    monkeypatch.setattr(module, 'split_html_for_telegram', lambda **kw: ['first', 'last'])
    monkeypatch.setattr(module, '_SEND_INTERVAL', 0)
    assert await bridge._send_approval_message('long', '1') == 1
    calls = bridge._bot.send_message.await_args_list
    assert [call.kwargs['text'] for call in calls] == ['first', 'last']
    assert calls[0].kwargs['reply_markup'] is None
    assert calls[1].kwargs['reply_markup'] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('attachment,caption', [('voice', ''), ('audio', 'caption')])
async def test_incoming_attachment_is_rejected_even_with_caption(monkeypatch, attachment, caption):
    bridge, callback = await start_with_handler(monkeypatch)
    message = Message.model_validate(obj={
        "message_id": 1, "date": 1, "chat": {"id": 1, "type": "private"}, "caption": caption,
        attachment: {"file_id": "file", "file_unique_id": "file", "duration": 1},
    })
    await callback(message)
    assert bridge._bot.send_message.await_args.kwargs['text'] == 'tgm.attachment_unsupported'
    assert bridge.incoming_queue.empty()
    await bridge.stop()


@pytest.mark.asyncio
async def test_photo_download_failure_is_safe_and_diagnostic(monkeypatch):
    bridge, callback = await start_with_handler(monkeypatch)
    bridge._bot.download.side_effect = RuntimeError('secret token')
    await callback(Message.model_validate(obj={
        "message_id": 1, "date": 1, "chat": {"id": 1, "type": "private"}, "caption": "caption",
        "photo": [{"file_id": "file", "file_unique_id": "file", "width": 1, "height": 1}],
    }))
    assert bridge._bot.send_message.await_args.kwargs['text'] == 'tgm.photo_download_failed'
    assert any(e['event_name'] == 'telegram.photo.download_failed' and 'secret token' in str(e['values']['exception']) for e in bridge.diagnostics.events)
    assert bridge.incoming_queue.empty()
    await bridge.stop()


async def start_with_handler(monkeypatch):
    import necli.interfaces.telegram.bridge as module
    bridge, _ = make_bridge()
    bridge._running = False
    bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(id=1, username='bot')), delete_webhook=AsyncMock(), send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)), download=AsyncMock(), session=SimpleNamespace(close=AsyncMock()))
    class Dispatcher:
        def __init__(self):
            self._handle_update_tasks = set()
        def message(self, *args):
            def register(fn):
                self.callback = fn
                return fn
            return register
        def callback_query(self, *args):
            return lambda fn: fn
        async def start_polling(self, *args, **kwargs):
            await asyncio.Event().wait()
        async def stop_polling(self):
            pass
    monkeypatch.setattr(module, 'Bot', lambda **kwargs: bot)
    monkeypatch.setattr(module, 'Dispatcher', Dispatcher)
    monkeypatch.setattr(module, '_SEND_INTERVAL', 0)
    assert (await bridge.start(token='token', chat_id=1))[0]
    return bridge, bridge._dp.callback
