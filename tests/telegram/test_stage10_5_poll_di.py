import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.core.models.interaction import PollAnswer, PollRequest, PollStep
from necli.interfaces.telegram.poll import TelegramPollInteraction


@pytest.fixture(autouse=True)
def inert_keyboard(monkeypatch):
    """Exercise poll state without requiring the optional aiogram renderer."""
    monkeypatch.setattr(
        "necli.interfaces.telegram.poll.build_inline_keyboard", lambda *, rows: rows
    )


async def wait_pending(*interactions):
    """Fail promptly instead of spinning forever if a poll setup task crashes."""
    for _ in range(200):
        if all(interaction._pending for interaction in interactions):
            return
        await asyncio.sleep(0)
    raise AssertionError("Telegram poll did not register a pending request")


def make_interaction() -> tuple[TelegramPollInteraction, AsyncMock]:
    """Create an interaction with minimal injected Telegram dependencies"""
    bridge = AsyncMock()
    bridge.send_immediate.return_value = 17
    interaction = TelegramPollInteraction(
        bridge=bridge,
        state=object(),
        localization=SimpleNamespace(t=lambda *, key, **kwargs: key),
        diagnostics=AsyncMock(),
    )
    return interaction, bridge


def test_poll_option_resolves_request() -> None:
    """Check one callback returns the selected option"""

    async def scenario() -> None:
        interaction, bridge = make_interaction()
        task = asyncio.create_task(
            interaction.poll(
                request=PollRequest(steps=(PollStep(question="Color", options=("Red", "Blue")),))
            )
        )
        await wait_pending(interaction)
        poll_id = next(iter(interaction._pending))
        await interaction.handle_callback(data=f"poll:{poll_id}:opt:1", callback_query=object())
        assert await task == (PollAnswer(question="Color", selections=("Blue",)),)
        bridge.answer_callback.assert_awaited_once()
        assert not interaction._pending

    asyncio.run(scenario())


def test_close_cancels_active_poll() -> None:
    """Check close cancels active work and clears callback state"""

    async def scenario() -> None:
        interaction, _ = make_interaction()
        task = asyncio.create_task(
            interaction.poll(
                request=PollRequest(steps=(PollStep(question="Color", options=("Red",)),))
            )
        )
        await wait_pending(interaction)
        await interaction.close()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("close did not cancel the poll task")
        assert not interaction._pending

    asyncio.run(scenario())


def test_poll_ids_are_isolated_between_instances() -> None:
    """Check matching ids on separate interactions settle only their owner"""

    async def scenario() -> None:
        first, _ = make_interaction()
        second, _ = make_interaction()
        first_task = asyncio.create_task(
            first.poll(request=PollRequest(steps=(PollStep(question="First", options=("A",)),)))
        )
        second_task = asyncio.create_task(
            second.poll(request=PollRequest(steps=(PollStep(question="Second", options=("B",)),)))
        )
        await wait_pending(first, second)
        first_id = next(iter(first._pending))
        second_id = next(iter(second._pending))
        assert first_id == second_id
        await first.handle_callback(data=f"poll:{first_id}:opt:0", callback_query=object())
        assert await first_task == (PollAnswer(question="First", selections=("A",)),)
        assert not second_task.done()
        await second.handle_callback(data=f"poll:{second_id}:cancel", callback_query=object())
        assert await second_task == (PollAnswer(question="Second", selections=("(отменено)",)),)

    asyncio.run(scenario())
