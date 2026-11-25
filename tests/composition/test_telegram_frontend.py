import asyncio
from types import SimpleNamespace

from necli.bootstrap import telegram_frontend as composition


class Settings:
    def get(self, *, key, default=None):
        return default


class Diagnostics:
    def __init__(self):
        self.records = []

    def record(self, **kwargs):
        self.records.append(kwargs)


def make_frontend():
    services = SimpleNamespace(
        settings=Settings(), runtime=object(),
        permissions=SimpleNamespace(get_decision=lambda *, tool: "ask"),
    )
    diagnostics = Diagnostics()
    frontend = composition.create_telegram_frontend(
        services=services,
        diagnostics=diagnostics,
        user_prompts=object(),
    )
    return frontend, diagnostics


def test_frontends_have_isolated_transports_and_shared_per_frontend_collaborators():
    first, _ = make_frontend()
    second, _ = make_frontend()

    assert first.bridge is not second.bridge
    assert first.menu is not second.menu
    assert first.menu.runtime is first.services.runtime
    assert first.menu.projection is first.presenter.projection
    assert second.menu.projection is second.presenter.projection
    assert first.menu.projection is not second.menu.projection
    assert first.presenter.bridge is first.bridge
    assert second.presenter.bridge is second.bridge
    assert first.poll._bridge is first.bridge
    assert second.poll._bridge is second.bridge
    assert first.permission_policy is not second.permission_policy
    assert first.remote.bridge is first.bridge
    assert second.remote.bridge is second.bridge
    assert first.subagents.bridge is first.bridge
    assert second.subagents.bridge is second.bridge
    asyncio.run(first.close())
    asyncio.run(second.close())


def test_registration_occurs_through_owned_frontend_on_connected(monkeypatch):
    frontend, _ = make_frontend()
    captured = []
    monkeypatch.setattr(composition, "register_tg_menu", lambda **kwargs: captured.append(kwargs))

    async def scenario():
        await frontend.connected()
        await frontend.close()

    asyncio.run(scenario())
    assert len(captured) == 1
    assert captured[0]["bridge"] is frontend.bridge
    assert captured[0]["state"] is frontend.menu
    assert captured[0]["services"] is frontend.services
    assert captured[0]["poll"] is frontend.poll
    assert captured[0]["remote"] is frontend.remote
    assert captured[0]["subagent_views"] is frontend.subagents
    assert captured[0]["localization"] is frontend.localization


def test_closing_one_frontend_cancels_its_tasks_without_taking_down_other():
    async def scenario():
        first, _ = make_frontend()
        second, _ = make_frontend()
        ready = asyncio.Event()

        async def pending():
            ready.set()
            await asyncio.Future()

        task = first.menu.spawn(coro=pending())
        await ready.wait()
        await first.close()
        assert task.cancelled()
        assert first.menu._closing is True
        assert second.menu._closing is False
        await second.close()

    asyncio.run(scenario())


def test_missing_transport_dependency_fails_cleanly_through_diagnostics(monkeypatch):
    from necli.interfaces.telegram import bridge as transport

    frontend, diagnostics = make_frontend()
    monkeypatch.setattr(transport, "Bot", None)

    async def scenario():
        result = await frontend.bridge.start(token="fake", chat_id=123)
        await frontend.close()
        return result

    ok, _ = asyncio.run(scenario())
    assert ok is False
    assert any(item["event_name"] == "telegram.bot.init_failed" for item in diagnostics.records)
