import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import EditMessageReplyMarkup, SendMessage
from necli.core.models.telegram import IncomingMessage
from aiogram.types import Message

from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.cli.commands.event_queue import _tg_pump
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_TG
from necli.interfaces.telegram.session import TelegramSession
from tests.telegram.test_transport_output import make_bridge
from necli.interfaces.telegram.bridge import TelegramBridge


@pytest.mark.parametrize("cancel_id", [2, 3, 4])
def test_cancel_waiting_message_preserves_neighbors_and_clears_controls(*, monkeypatch, cancel_id):
    """Route input through the dispatcher and cancel any position without losing adjacent turns"""
    monkeypatch.setattr(target=Bot, name="get_me", value=AsyncMock(return_value=SimpleNamespace(id=123, username="test")))
    monkeypatch.setattr(target=Bot, name="delete_webhook", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="_run_polling", value=AsyncMock())
    monkeypatch.setattr(target=TelegramBridge, name="_run_sender", value=AsyncMock())
    send = AsyncMock()
    edit = AsyncMock()
    monkeypatch.setattr(target=Bot, name="send_message", value=send)
    monkeypatch.setattr(target=Bot, name="edit_message_reply_markup", value=edit)

    async def scenario():
        """Exercise actual input routing, callback dispatch, and serialized execution"""
        bridge = TelegramBridge(services=MagicMock(), localization=MagicMock(), diagnostics=MagicMock())
        bridge.localization.t.side_effect = lambda *, key: {
            "tgm.message_queued": "Message queued",
            "tgm.queue_cancel": "cancel",
            "tgm.message_cancelled": "Message removed from the queue",
            "tgm.message_not_pending": "Message is no longer queued",
        }[key]
        started, _ = await bridge.start(token="123:token", chat_id=7)
        assert started
        send.side_effect = [SimpleNamespace(message_id=value) for value in (102, 103, 104, 200)]
        received = []
        done = asyncio.Event()

        async def run_turn(texts):
            """Record executable messages and signal when the remaining backlog finishes"""
            received.extend(texts)

            if len(received) == 3:
                done.set()

        queue = AgentQueue(
            run_turn=run_turn, run_slash=AsyncMock(), run_telegram_turn=run_turn,
            localization=MagicMock(), diagnostics=MagicMock(), is_waiting=lambda: False,
            on_telegram_start=bridge.clear_queued_message,
        )
        bridge.is_message_pending = queue.is_telegram_pending
        bridge.cancel_pending_message = queue.cancel_telegram
        shell = SimpleNamespace(submissions=asyncio.Queue())
        state = SimpleNamespace(shell=shell, agent_queue=queue)
        adapter = InteractiveAdapter(
            shell=shell, queue=queue, background_command="background", run_immediate=AsyncMock(),
            interrupt=MagicMock(), mirror_user=MagicMock(), mark_working=MagicMock(),
            on_task_done=MagicMock(), refresh_appearance=MagicMock(),
            on_telegram_queued=bridge.show_queued_message,
        )
        pump = asyncio.create_task(coro=_tg_pump(state=state, tg_bridge=bridge))

        try:
            for message_id in (1, 2, 3, 4):
                message = Message.model_validate(obj={
                    "message_id": message_id, "date": 1,
                    "chat": {"id": 7, "type": "private"},
                    "from": {"id": 3, "is_bot": False, "first_name": "User"},
                    "text": f"task {message_id}",
                })
                await bridge._dp.message.handlers[0].callback(message=message)

            for _ in range(100):
                if shell.submissions.qsize() == 4:
                    break

                await asyncio.sleep(delay=0.001)

            assert shell.submissions.qsize() == 4
            shell.submissions.put_nowait(item=(SUBMIT_EOF, None))
            await adapter.run()
            assert send.await_count == 3

            for source_id, call in zip((2, 3, 4), send.await_args_list, strict=True):
                assert call.kwargs["reply_parameters"].message_id == source_id
                assert call.kwargs["text"] == "Message queued"
                button = call.kwargs["reply_markup"].inline_keyboard[0][0]
                assert button.text == "Cancel"
                assert button.callback_data == f"queue:cancel:{source_id}"

            callback = SimpleNamespace(
                data=f"queue:cancel:{cancel_id}", answer=AsyncMock(),
                message=SimpleNamespace(message_id=cancel_id + 100, edit_reply_markup=AsyncMock()),
            )
            await bridge._dp.callback_query.handlers[0].callback(cb=callback)
            assert [item.telegram_message_id for item in queue.pending] == [value for value in (2, 3, 4) if value != cancel_id]
            callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
            assert send.await_args.kwargs["text"] == "Message removed from the queue"
            assert send.await_args.kwargs["reply_parameters"].message_id == cancel_id
            await bridge._dp.callback_query.handlers[0].callback(cb=callback)
            assert send.await_count == 4
            callback.answer.assert_awaited_with(text="Message is no longer queued")
            assert not queue.cancel_telegram(message_id=1)
            queue.start()
            await asyncio.wait_for(fut=done.wait(), timeout=1)
            assert received == [f"task {value}" for value in (1, 2, 3, 4) if value != cancel_id]
            assert bridge._queue_notices == {}
            assert [call.kwargs["message_id"] for call in edit.await_args_list] == [value + 100 for value in (2, 3, 4) if value != cancel_id]
            assert not queue.cancel_telegram(message_id=4)
            queue._diagnostics.record.assert_not_called()
        finally:
            pump.cancel()

            with pytest.raises(asyncio.CancelledError):
                await pump

            await queue.stop()
            await bridge.stop()

    asyncio.run(main=scenario())


@pytest.mark.parametrize("standalone", [False, True])
async def test_queue_notices_cannot_break_input_or_skip_turns(standalone):
    """Run queued messages even when posting or clearing a cancel button fails"""
    bridge, _ = make_bridge()
    bridge._bot.send_message.side_effect = [
        TelegramRetryAfter(method=SendMessage(chat_id=1, text="Queued"), message="Rate limited", retry_after=60),
        SimpleNamespace(message_id=30),
    ]
    bridge._bot.edit_message_reply_markup = AsyncMock(side_effect=TelegramRetryAfter(
        method=EditMessageReplyMarkup(chat_id=1, message_id=30), message="Rate limited", retry_after=60,
    ))
    received = []
    done = asyncio.Event()

    async def run_turn(texts):
        """Collect every scheduled turn"""
        received.extend(texts)

        if len(received) == 3:
            done.set()

    queue = AgentQueue(
        run_turn=run_turn, run_slash=AsyncMock(), localization=bridge.localization,
        diagnostics=bridge.diagnostics, is_waiting=lambda: False,
        on_telegram_start=bridge.clear_queued_message,
    )
    bridge.is_message_pending = queue.is_telegram_pending
    submissions = asyncio.Queue()
    incoming = asyncio.Queue()

    for identifier in range(1, 4):
        message = IncomingMessage(text=f"task {identifier}", chat_id=1, user_id=1, username="user", message_id=identifier)
        incoming.put_nowait(item=message)
        submissions.put_nowait(item=(SUBMIT_TG, message))

    reader = None

    try:
        if standalone:
            sent = asyncio.Event()

            async def show_notice(*, message_id):
                """Observe when standalone has handled the last inbound message"""
                await show(message_id=message_id)

                if message_id == 3:
                    sent.set()

            show = bridge.show_queued_message
            bridge.show_queued_message = show_notice
            reader = asyncio.create_task(coro=TelegramSession._read_messages(
                self=SimpleNamespace(queue=queue, bridge=bridge), incoming=incoming,
            ))
            await asyncio.wait_for(fut=sent.wait(), timeout=1)
        else:
            submissions.put_nowait(item=(SUBMIT_EOF, None))
            adapter = InteractiveAdapter(
                shell=SimpleNamespace(submissions=submissions), queue=queue, background_command="background",
                run_immediate=AsyncMock(), interrupt=MagicMock(), mirror_user=MagicMock(), mark_working=MagicMock(),
                on_task_done=MagicMock(), refresh_appearance=MagicMock(), on_telegram_queued=bridge.show_queued_message,
            )
            await adapter.run()

        queue.start()
        await asyncio.wait_for(fut=done.wait(), timeout=1)
        assert received == ["task 1", "task 2", "task 3"]
        bridge._bot.edit_message_reply_markup.assert_awaited_once_with(chat_id=1, message_id=30, reply_markup=None)
        assert [event["event_name"] for event in bridge.diagnostics.events] == [
            "telegram.queue.notice_failed", "telegram.queue.clear_failed",
        ]
    finally:
        if reader is not None:
            reader.cancel()

            with pytest.raises(asyncio.CancelledError):
                await reader

        await queue.stop()
