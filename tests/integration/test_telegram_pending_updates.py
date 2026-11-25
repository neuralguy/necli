import asyncio
from types import SimpleNamespace

import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web

from necli.application.telegram_pool import TelegramPoolService
from necli.bootstrap.telegram_frontend import create_telegram_frontend
from necli.core.models.agent_events import RoundProgressEvent
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.interfaces.telegram import bridge as transport


@pytest.fixture
async def pending_api(monkeypatch):
    """Serve retained updates and record actual transport requests"""
    state = SimpleNamespace(pending=[], calls=[], sent=asyncio.Queue(), reject_drop=False)

    async def handle(request):
        """Apply update acknowledgements and webhook queue deletion"""
        method = request.match_info["method"]
        fields = dict(await request.post())
        state.calls.append((method, fields))

        if method == "getMe":
            result = {"id": 123, "is_bot": True, "first_name": "Bot", "username": "test_bot"}
        elif method == "deleteWebhook":
            if state.reject_drop:
                return web.json_response(data={"ok": False, "error_code": 400, "description": "Queue cleanup failed"}, status=400)

            if fields.get("drop_pending_updates") == "true":
                state.pending.clear()

            result = True
        elif method == "getUpdates":
            offset = int(fields.get("offset", 0))
            state.pending[:] = [update for update in state.pending if update["update_id"] >= offset]
            await asyncio.sleep(delay=0.01)
            result = list(state.pending)
        elif method == "sendMessage":
            await state.sent.put(item=fields["text"])
            result = {"message_id": 1, "date": 1, "chat": {"id": 9, "type": "private"}, "text": fields["text"]}
        else:
            result = True

        return web.json_response(data={"ok": True, "result": result})

    app = web.Application()
    app.router.add_post(path="/bot{token}/{method}", handler=handle)
    runner = web.AppRunner(app=app)
    await runner.setup()
    site = web.TCPSite(runner=runner, host="127.0.0.1", port=0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    api = TelegramAPIServer.from_base(base=f"http://127.0.0.1:{port}")

    def bot_factory(*, token, **kwargs):
        """Send production transport requests to the local API"""
        return Bot(token=token, session=AiohttpSession(api=api), **kwargs)

    monkeypatch.setattr(target=transport, name="Bot", value=bot_factory)
    monkeypatch.setattr(target=transport, name="_SEND_INTERVAL", value=0)

    try:
        yield state
    finally:
        await runner.cleanup()


def update(*, identifier, text):
    """Build an authorized incoming message with a stable protocol identifier"""
    return {"update_id": identifier, "message": {
        "message_id": identifier, "date": 1, "chat": {"id": 9, "type": "private"},
        "from": {"id": 7, "is_bot": False, "first_name": "User"}, "text": text,
    }}


def frontend(*, directory, silent=False):
    """Compose real Telegram menu routing with an isolated bot reservation"""
    values = {"language": "ru", "telegram_silent_mode": silent}
    settings = SimpleNamespace(get=lambda *, key, default=None: values.get(key, default))
    diagnostics = SimpleNamespace(events=[])
    diagnostics.record = lambda **kwargs: diagnostics.events.append(kwargs)
    service = TelegramPoolService(
        repository=SqliteTelegramPool(directory=directory),
        instance_id="pending-updates", pid=1, workdir="/test",
    )
    service.save(token="123:secret", name="Test bot", chat_id="9")
    return create_telegram_frontend(
        services=SimpleNamespace(
            settings=settings, runtime=SimpleNamespace(session=None), background=SimpleNamespace(running=lambda: False),
            permissions=SimpleNamespace(get_decision=lambda *, tool: "ask"),
        ),
        diagnostics=diagnostics, user_prompts=object(), pool=service,
    )


@pytest.mark.parametrize("silent", [False, True])
async def test_reconnect_discards_offline_updates_and_routes_repeated_status(tmp_path, pending_api, silent):
    """Drop offline tasks on every connection and keep live status out of agent input"""
    instance = frontend(directory=tmp_path, silent=silent)
    bridge = instance.bridge
    label = instance.localization.t(key="tgm.btn_status")
    next_id = 1

    try:
        for connection in range(2):
            pending_api.pending.extend([
                update(identifier=next_id, text="offline task"),
                update(identifier=next_id + 1, text=label),
            ])
            next_id += 2
            assert (await bridge.connect_pool())[0] is True
            assert pending_api.pending == []
            assert bridge.incoming_queue.empty()

            if silent:
                bridge.begin_turn()

            for text in (label, label, "/status", "статус", f"live task {connection}"):
                pending_api.pending.append(update(identifier=next_id, text=text))
                next_id += 1

            received = []

            for _ in range(2):
                message = await asyncio.wait_for(fut=bridge.incoming_queue.get(), timeout=3)
                received.append(message.text)

            assert received == ["статус", f"live task {connection}"]
            statuses = []

            for _ in range(3):
                statuses.append(await asyncio.wait_for(fut=pending_api.sent.get(), timeout=3))

            assert statuses == [instance.localization.t(key="tgm.stop_none")] * 3
            assert bridge.incoming_queue.empty()
            assert pending_api.sent.empty()
            await bridge.stop()

        drops = [fields for method, fields in pending_api.calls if method == "deleteWebhook"]
        assert drops == [{"drop_pending_updates": "true"}, {"drop_pending_updates": "true"}]
        methods = [method for method, _ in pending_api.calls]
        assert methods.index("deleteWebhook") < methods.index("getUpdates")
    finally:
        await instance.close()


async def test_status_button_drops_previous_round_when_new_chat_is_requested(tmp_path, pending_api):
    """Report only current-chat metrics before and after the queued session change"""
    instance = frontend(directory=tmp_path)
    runtime = instance.services.runtime
    runtime.session = SimpleNamespace(
        id="old", context_tokens=10, message_count=3, total_cost=0.01,
        messages=[SimpleNamespace(role="assistant"), SimpleNamespace(role="tool_call", tool_calls=[{"name": "read"}])],
    )
    runtime.agent_run = SimpleNamespace(model=SimpleNamespace(provider_id="provider", model_id="model"))
    runtime.mode = "agent"
    runtime.model_label = "model"
    runtime.working_directory = "/test"
    runtime.hard_stop = lambda: None
    instance.services.providers = SimpleNamespace(get_provider=lambda *, provider_id: None)
    localization = instance.localization
    status_button = localization.t(key="tgm.btn_status")
    projection = instance.presenter.projection
    projection.emit(event=RoundProgressEvent(kind="start"))
    projection.emit(event=RoundProgressEvent(kind="calls", names=("read",)))
    projection.emit(event=RoundProgressEvent(kind="usage", usage={"input_tokens": 90, "output_tokens": 7}))
    projection.emit(event=RoundProgressEvent(kind="finish"))

    try:
        assert (await instance.bridge.connect_pool())[0] is True
        pending_api.pending.append(update(identifier=1, text=status_button))
        before = await asyncio.wait_for(fut=pending_api.sent.get(), timeout=3)
        assert "запросы: 1" in before.splitlines()
        assert "инструменты: 1" in before.splitlines()
        assert "вход: 90 · выход: 7" in before

        pending_api.pending.extend([
            update(identifier=2, text=localization.t(key="tgm.btn_new")),
            update(identifier=3, text=status_button),
        ])
        action = await asyncio.wait_for(fut=instance.bridge.incoming_queue.get(), timeout=3)
        assert action.text == "__tg_action__:new_chat"
        queued = await asyncio.wait_for(fut=pending_api.sent.get(), timeout=3)
        assert not any(line.startswith("запросы:") for line in queued.splitlines())
        assert "запросов за сессию: 1" in queued.splitlines()

        runtime.session = SimpleNamespace(id="new", context_tokens=0, message_count=0, total_cost=0, messages=[])
        pending_api.pending.append(update(identifier=4, text=status_button))
        after = await asyncio.wait_for(fut=pending_api.sent.get(), timeout=3)
        assert not any(line.startswith("запросы:") for line in after.splitlines())
        assert "сообщений: 0" in after.splitlines()
        assert "запросов за сессию: 0" in after.splitlines()
        assert "стоимость: ≈$0.0000" in after.splitlines()

        projection.emit(event=RoundProgressEvent(kind="start"))
        projection.emit(event=RoundProgressEvent(kind="usage", usage={"input_tokens": 12, "output_tokens": 4}))
        pending_api.pending.append(update(identifier=5, text=status_button))
        next_round = await asyncio.wait_for(fut=pending_api.sent.get(), timeout=3)
        assert "запросы: 1" in next_round.splitlines()
        assert "инструменты: 0" in next_round.splitlines()
        assert "вход: 12 · выход: 4" in next_round
    finally:
        await instance.close()


async def test_failed_queue_cleanup_prevents_polling_and_releases_reservation(tmp_path, pending_api):
    """Fail connection rather than processing offline messages after a cleanup error"""
    instance = frontend(directory=tmp_path)
    pending_api.pending.append(update(identifier=1, text="offline task"))
    pending_api.reject_drop = True

    try:
        started, info = await instance.bridge.connect_pool()
        assert started is False
        assert "Queue cleanup failed" in info
        assert instance.bridge.is_running is False
        assert instance.bridge.incoming_queue is None
        assert instance.bridge.active_bot_id is None
        assert instance.bridge.pool.list_bots()[0].occupied is False
        assert [method for method, _ in pending_api.calls] == ["getMe", "getMe", "deleteWebhook"]
        assert pending_api.pending == [update(identifier=1, text="offline task")]
        assert any(event["event_name"] == "telegram.bot.init_failed" for event in instance.diagnostics.events)
    finally:
        await instance.close()
