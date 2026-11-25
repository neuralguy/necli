import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.interaction import PollRequest, PollStep
from necli.interfaces.telegram.input import ask_value, text_listener
from necli.interfaces.telegram.poll import TelegramPollInteraction


async def wait_for(predicate):
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.001)
    raise AssertionError('condition was not reached')


def dependencies():
    bridge = AsyncMock()
    bridge.send = Mock()
    bridge.send_immediate.return_value = 1
    state = SimpleNamespace(pending=None)
    localization = SimpleNamespace(t=lambda *, key, **kwargs: key)
    return bridge, state, localization


@pytest.mark.parametrize('finish', ['timeout', 'option', 'cancel', 'close', 'task_cancel'])
def test_poll_custom_input_is_released(monkeypatch, finish):
    monkeypatch.setattr('necli.interfaces.telegram.poll.build_inline_keyboard', lambda *, rows: rows)
    monkeypatch.setattr('necli.interfaces.telegram.poll._STEP_TIMEOUT', 0.05 if finish == 'timeout' else 10)

    async def scenario():
        bridge, state, localization = dependencies()
        poll = TelegramPollInteraction(bridge=bridge, state=state, localization=localization, diagnostics=Mock())
        task = asyncio.create_task(poll.poll(request=PollRequest(steps=(PollStep(question='Q', options=('A',)),))))
        await wait_for(lambda: bool(poll._pending))
        poll_id = next(iter(poll._pending))
        custom = asyncio.create_task(poll.handle_callback(data=f'poll:{poll_id}:custom', callback_query=None))
        await wait_for(lambda: state.pending is not None)
        if finish in ('option', 'cancel'):
            action = 'opt:0' if finish == 'option' else 'cancel'
            await poll.handle_callback(data=f'poll:{poll_id}:{action}', callback_query=None)
        elif finish == 'close':
            await poll.close()
        elif finish == 'task_cancel':
            task.cancel()
        await asyncio.gather(task, custom, return_exceptions=True)
        assert state.pending is None
        assert not await text_listener('ordinary task', bridge=bridge, state=state, localization=localization)
        await poll.close()

    asyncio.run(scenario())


def test_replaced_input_is_not_cleared_by_old_owner():
    async def scenario():
        bridge, state, localization = dependencies()
        first = asyncio.create_task(ask_value('first', bridge=bridge, state=state, localization=localization))
        await wait_for(lambda: state.pending is not None)
        old = state.pending
        second = asyncio.create_task(ask_value('second', bridge=bridge, state=state, localization=localization))
        await wait_for(lambda: state.pending is not old)
        assert await first is None
        assert state.pending is not None
        assert await text_listener('new value', bridge=bridge, state=state, localization=localization)
        assert await second == 'new value'
        assert state.pending is None

    asyncio.run(scenario())


def test_poll_cleanup_does_not_cancel_replacement_input(monkeypatch):
    monkeypatch.setattr('necli.interfaces.telegram.poll.build_inline_keyboard', lambda *, rows: rows)

    async def scenario():
        bridge, state, localization = dependencies()
        poll = TelegramPollInteraction(bridge=bridge, state=state, localization=localization, diagnostics=Mock())
        task = asyncio.create_task(poll.poll(request=PollRequest(steps=(PollStep(question='Q', options=('A',)),))))
        await wait_for(lambda: bool(poll._pending))
        poll_id = next(iter(poll._pending))
        custom = asyncio.create_task(poll.handle_callback(data=f'poll:{poll_id}:custom', callback_query=None))
        await wait_for(lambda: state.pending is not None)
        old = state.pending
        replacement = asyncio.create_task(ask_value('new', bridge=bridge, state=state, localization=localization))
        await wait_for(lambda: state.pending is not old)
        await poll.close()
        await asyncio.gather(task, custom, return_exceptions=True)
        assert state.pending is not None
        assert await text_listener('answer', bridge=bridge, state=state, localization=localization)
        assert await replacement == 'answer'

    asyncio.run(scenario())
