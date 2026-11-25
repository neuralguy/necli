import asyncio
import logging
import multiprocessing
import os
from types import SimpleNamespace

import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiohttp import web

from necli.application.telegram_pool import TelegramPoolService
from necli.bootstrap.telegram_frontend import create_telegram_frontend
from necli.core.models.tools import ToolResult
from necli.core.ports.events import NullEventSink
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.infrastructure.tools.runtime.background import BackgroundSupervisor
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram import bridge as transport
from necli.interfaces.telegram.bridge import TelegramBridge


def test_telegram_polling_network_retry_logs_are_silent(caplog):
    with caplog.at_level(level=logging.ERROR, logger="aiogram.dispatcher"):
        transport.loggers.dispatcher.error("Failed to fetch updates - TelegramNetworkError")

    assert not caplog.records


class Settings:
    """Keep explicit per-instance preferences in integration scenarios"""

    def __init__(self):
        """Start with a disabled Telegram preference"""
        self.values = {"language": "en", "telegram_enabled": False}

    def get(self, *, key, default=None):
        """Read a preference without ambient configuration"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Record one instance preference"""
        self.values[key] = value


class Diagnostics:
    """Collect integration lifecycle events"""

    def __init__(self):
        """Initialize an empty event list"""
        self.events = []

    def record(self, **kwargs):
        """Retain one diagnostic event"""
        self.events.append(kwargs)


def pool(*, directory, instance_id):
    """Create an independent catalog reader and process identity"""
    return TelegramPoolService(
        repository=SqliteTelegramPool(directory=directory),
        instance_id=instance_id, pid=os.getpid(), workdir=f"/work/{instance_id}",
    )


def reserve_worker(directory, instance_id, start, connection):
    """Compete for one bot and hold any successful kernel reservation"""
    service = pool(directory=directory, instance_id=instance_id)
    start.wait(timeout=10)
    lease = service.acquire(bot_id=123)
    connection.send((instance_id, lease is not None))
    connection.recv()

    if lease is not None:
        lease.release()


def catalog_worker(directory, bot_id, start):
    """Migrate and add a distinct entry from an independent process"""
    service = pool(directory=directory, instance_id=str(bot_id))
    start.wait(timeout=10)
    service.migrate(token="123:legacy", chat_id="-9")
    service.save(token=f"{bot_id}:secret", name=str(bot_id), chat_id="7")


def test_simultaneous_claim_and_crash_release(tmp_path):
    """Prove only one process owns a bot and termination frees it"""
    service = pool(directory=tmp_path, instance_id="observer")
    service.save(token="123:secret", name="one", chat_id="-9")
    context = multiprocessing.get_context(method="spawn")
    start = context.Event()
    pipes = [context.Pipe() for _ in range(2)]
    processes = [context.Process(target=reserve_worker, args=(tmp_path, str(index), start, pipes[index][1])) for index in range(2)]

    try:
        for process in processes:
            process.start()

        start.set()
        outcomes = []

        for parent, child in pipes:
            child.close()
            assert parent.poll(timeout=15)
            outcomes.append(parent.recv())
        assert sum(acquired for _, acquired in outcomes) == 1
        winner_id = next(instance_id for instance_id, acquired in outcomes if acquired)
        entry = service.list_bots()[0]
        assert entry.occupied
        assert entry.owner.instance_id == winner_id
        assert service.acquire(bot_id=123) is None

        with pytest.raises(RuntimeError, match="owned"):
            service.delete(bot_id=123)

        with pytest.raises(RuntimeError, match="owned"):
            service.save(token="123:new", name="changed", chat_id="8")

        winner = processes[int(winner_id)]
        winner.kill()
        winner.join(timeout=10)
        assert not winner.is_alive()
        assert not service.list_bots()[0].occupied
        lease = service.acquire(bot_id=123)
        assert lease is not None
        lease.release()
        assert (tmp_path / "123.lock").exists()
    finally:
        for index, process in enumerate(processes):
            if process.is_alive():
                pipes[index][0].send("stop")

            process.join(timeout=10)

            if process.is_alive():
                process.kill()
                process.join(timeout=10)

        for parent, child in pipes:
            parent.close()
            child.close()


def test_concurrent_catalog_migration_and_writes(tmp_path):
    """Prove migration runs once and independent additions are not lost"""
    context = multiprocessing.get_context(method="spawn")
    start = context.Event()
    processes = [context.Process(target=catalog_worker, args=(tmp_path, bot_id, start)) for bot_id in (456, 789)]

    try:
        for process in processes:
            process.start()

        start.set()

        for process in processes:
            process.join(timeout=15)
            assert process.exitcode == 0

        service = pool(directory=tmp_path, instance_id="observer")
        assert [entry.bot.bot_id for entry in service.list_bots()] == [123, 456, 789]
        service.delete(bot_id=123)
        service.migrate(token="123:legacy", chat_id="-9")
        assert [entry.bot.bot_id for entry in service.list_bots()] == [456, 789]
    finally:
        for process in processes:
            if process.is_alive():
                process.kill()
                process.join(timeout=10)


def test_reserved_chat_update_and_fresh_read(tmp_path):
    """Save discovered authorization under a held reservation"""
    first = pool(directory=tmp_path, instance_id="first")
    second = pool(directory=tmp_path, instance_id="second")
    first.save(token="123:secret", name="one", chat_id="")
    lease = first.acquire(bot_id=123)
    lease.set_chat_id(chat_id=-42)
    lease.set_state(state="running")
    entry = second.list_bots()[0]
    assert entry.bot.chat_id == -42
    assert entry.owner.state == "running"
    lease.release()
    assert not second.list_bots()[0].occupied
    assert "secret" not in repr(entry)


@pytest.mark.parametrize("token,chat_id", [("bad", "1"), ("123:", "1"), ("0:secret", "1"), ("123:secret", "0"), ("123:secret", "bad")])
def test_invalid_catalog_input_does_not_persist(tmp_path, token, chat_id):
    """Reject invalid manual credentials before catalog persistence"""
    service = pool(directory=tmp_path, instance_id="one")

    with pytest.raises(ValueError):
        service.save(token=token, name="one", chat_id=chat_id)

    assert service.list_bots() == []


@pytest.fixture
async def telegram_api(monkeypatch):
    """Exercise real aiogram HTTP requests against a local Telegram API server"""
    calls = []
    rejected = set()
    delivered = set()

    async def handle(request):
        """Serve transport identity, polling and message delivery requests"""
        token = request.match_info["token"]
        method = request.match_info["method"]
        calls.append((token, method))
        bot_id = int(token.partition(":")[0])

        if token in rejected:
            return web.json_response(data={"ok": False, "error_code": 401, "description": "Unauthorized"}, status=401)

        if method == "getMe":
            return web.json_response(data={"ok": True, "result": {"id": bot_id, "is_bot": True, "first_name": "Test", "username": f"test_{bot_id}"}})

        if method == "getUpdates":
            await asyncio.sleep(delay=0.03)
            updates = []

            if token not in delivered:
                delivered.add(token)
                updates.append({"update_id": bot_id, "message": {
                    "message_id": 1, "date": 1, "chat": {"id": 9, "type": "private"},
                    "from": {"id": 7, "is_bot": False, "first_name": "User", "username": "user"},
                    "text": f"hello {bot_id}",
                }})

            return web.json_response(data={"ok": True, "result": updates})

        if method == "sendMessage":
            fields = await request.post()
            return web.json_response(data={"ok": True, "result": {"message_id": 1, "date": 1, "chat": {"id": int(fields["chat_id"]), "type": "private"}, "text": fields["text"]}})

        return web.json_response(data={"ok": True, "result": True})

    app = web.Application()
    app.router.add_post(path="/bot{token}/{method}", handler=handle)
    runner = web.AppRunner(app=app)
    await runner.setup()
    site = web.TCPSite(runner=runner, host="127.0.0.1", port=0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    api = TelegramAPIServer.from_base(base=f"http://127.0.0.1:{port}")

    def bot_factory(*, token, **kwargs):
        """Use the production Bot implementation with a local HTTP endpoint"""
        return Bot(token=token, session=AiohttpSession(api=api), **kwargs)

    monkeypatch.setattr(target=transport, name="Bot", value=bot_factory)

    try:
        yield calls, rejected
    finally:
        await runner.cleanup()


def make_bridge(*, service):
    """Create a transport with the real shared catalog and explicit settings"""
    settings = Settings()
    return TelegramBridge(
        pool=service, services=SimpleNamespace(settings=settings),
        localization=Localization(settings=settings), diagnostics=Diagnostics(),
    )


async def test_real_http_assignment_switch_contention_and_failure(tmp_path, telegram_api):
    """Run two transports through actual HTTP and verify exclusive assignment"""
    calls, rejected = telegram_api
    first_service = pool(directory=tmp_path, instance_id="first")
    second_service = pool(directory=tmp_path, instance_id="second")

    for bot_id in (123, 456):
        first_service.save(token=f"{bot_id}:secret", name=str(bot_id), chat_id="9")

    first = make_bridge(service=first_service)
    second = make_bridge(service=second_service)
    third = make_bridge(service=pool(directory=tmp_path, instance_id="third"))

    try:
        results = await asyncio.gather(first.set_enabled(enabled=True), second.set_enabled(enabled=True))
        assert all(started for started, _ in results)
        assert {first.active_bot_id, second.active_bot_id} == {123, 456}
        assert all(entry.occupied for entry in first_service.list_bots())
        first_message = await asyncio.wait_for(fut=first.incoming_queue.get(), timeout=3)
        second_message = await asyncio.wait_for(fut=second.incoming_queue.get(), timeout=3)
        assert first_message.text == f"hello {first.active_bot_id}"
        assert second_message.text == f"hello {second.active_bot_id}"
        before = len(calls)
        assert not (await third.set_enabled(enabled=True))[0]
        assert len(calls) == before
        assert third.active_bot_id is None
        old_id = first.active_bot_id
        target_id = second.active_bot_id
        assert not (await first.connect_pool(bot_id=target_id))[0]
        assert first.active_bot_id == old_id
        assert first.is_running
        await second.set_enabled(enabled=False)
        assert first.is_running
        rejected.add(f"{target_id}:secret")

        with pytest.raises(Exception, match="Unauthorized"):
            await first.connect_pool(bot_id=target_id)

        assert first.active_bot_id == old_id
        assert first.is_running
        assert not next(entry for entry in first_service.list_bots() if entry.bot.bot_id == target_id).occupied
        rejected.clear()
        old_queue = first.incoming_queue
        first._send_queue.put_nowait(("old queued message", None))
        assert (await first.connect_pool(bot_id=target_id))[0]
        assert first.active_bot_id == target_id
        assert first.incoming_queue is not old_queue
        assert not next(entry for entry in first_service.list_bots() if entry.bot.bot_id == old_id).occupied
        message_id = await first.send_immediate(text="new bot message")
        assert message_id == 1
        assert (f"{target_id}:secret", "sendMessage") in calls
        await asyncio.sleep(delay=0.1)
        assert (f"{target_id}:secret", "getUpdates") in calls
        await asyncio.wait_for(fut=first.stop(), timeout=3)
        assert all(not entry.occupied for entry in first_service.list_bots())
    finally:
        await asyncio.gather(first.stop(), second.stop(), third.stop())


async def test_competing_switches_keep_loser_connected(tmp_path, telegram_api):
    """Keep the losing instance on its original bot during a target claim race"""
    service = pool(directory=tmp_path, instance_id="first")

    for bot_id in (123, 456, 789):
        service.save(token=f"{bot_id}:secret", name=str(bot_id), chat_id="9")

    first = make_bridge(service=service)
    second = make_bridge(service=pool(directory=tmp_path, instance_id="second"))

    try:
        assert (await first.connect_pool(bot_id=123))[0]
        assert (await second.connect_pool(bot_id=456))[0]
        outcomes = await asyncio.gather(first.connect_pool(bot_id=789), second.connect_pool(bot_id=789))
        assert sum(started for started, _ in outcomes) == 1
        assert first.is_running and second.is_running

        if outcomes[0][0]:
            assert first.active_bot_id == 789
            assert second.active_bot_id == 456
        else:
            assert second.active_bot_id == 789
            assert first.active_bot_id == 123
    finally:
        await asyncio.gather(first.stop(), second.stop())


async def test_http_polling_exit_and_cancelled_preflight_release(tmp_path, telegram_api, monkeypatch):
    """Release ownership after polling failure and cancelled connection checks"""
    service = pool(directory=tmp_path, instance_id="one")
    service.save(token="123:secret", name="one", chat_id="9")
    bridge = make_bridge(service=service)

    async def crashed_polling(self, *bots, **kwargs):
        """Fail the dispatcher after the transport starts"""
        raise RuntimeError("dispatcher crashed")

    monkeypatch.setattr(target=transport.Dispatcher, name="start_polling", value=crashed_polling)
    assert (await bridge.connect_pool())[0]
    polling_task = bridge._polling_task
    await asyncio.wait_for(fut=polling_task, timeout=3)
    assert not bridge.is_running
    assert bridge.active_bot_id is None
    assert not service.list_bots()[0].occupied
    entered = asyncio.Event()

    async def suspended_get_me(self):
        """Suspend preflight until cancellation"""
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(target=Bot, name="get_me", value=suspended_get_me)
    task = asyncio.create_task(coro=bridge.connect_pool())
    await entered.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert not service.list_bots()[0].occupied


async def test_reset_failure_releases_completed_transport(tmp_path, telegram_api):
    """Free the bot after transport shutdown even if frontend reset raises"""
    service = pool(directory=tmp_path, instance_id="one")
    service.save(token="123:secret", name="one", chat_id="9")
    bridge = make_bridge(service=service)
    assert (await bridge.connect_pool())[0]

    async def failed_reset():
        """Report a frontend lifecycle failure without hiding it"""
        raise RuntimeError("reset failed")

    bridge.on_disconnect = failed_reset

    with pytest.raises(RuntimeError, match="reset failed"):
        await bridge.stop()

    assert bridge.active_bot_id is None
    assert not bridge.is_running
    assert not service.list_bots()[0].occupied


async def test_frontend_switch_resets_owned_tasks_and_registers_handlers(tmp_path, telegram_api):
    """Exercise the composed frontend reset through real transport switching"""
    service = pool(directory=tmp_path, instance_id="one")

    for bot_id in (123, 456):
        service.save(token=f"{bot_id}:secret", name=str(bot_id), chat_id="9")

    settings = Settings()
    background = BackgroundSupervisor(event_sink=NullEventSink())
    frontend = create_telegram_frontend(
        pool=service, services=SimpleNamespace(
            settings=settings, runtime=object(), background=background,
            permissions=SimpleNamespace(get_decision=lambda *, tool: "ask"),
        ),
        diagnostics=Diagnostics(), user_prompts=object(),
    )

    async def pending_work():
        """Hold a previous frontend task until reset cancels it"""
        await asyncio.Future()

    try:
        assert (await frontend.bridge.connect_pool(bot_id=123))[0]
        background.register_external_work()

        with pytest.raises(RuntimeError, match="Finish active work"):
            await frontend.bridge.connect_pool(bot_id=456)

        assert frontend.bridge.active_bot_id == 123
        assert not service.list_bots()[1].occupied
        background.publish_external_result(result=ToolResult(name="subagent", status="ok", output="done"))

        with pytest.raises(RuntimeError, match="Finish active work"):
            await frontend.bridge.connect_pool(bot_id=456)

        assert frontend.bridge.active_bot_id == 123
        assert not service.list_bots()[1].occupied
        assert len(background.drain()) == 1
        old_menu = frontend.menu
        old_poll = frontend.poll
        menu_task = old_menu.spawn(coro=pending_work())
        update_task = asyncio.create_task(coro=pending_work())
        frontend.bridge._dp._handle_update_tasks.add(update_task)
        assert (await frontend.bridge.connect_pool(bot_id=456))[0]
        assert menu_task.cancelled()
        assert update_task.cancelled()
        assert old_menu._closing
        assert old_poll._closed
        assert frontend.menu is not old_menu
        assert not frontend.menu._closing
        assert frontend.interactions()[0] is not old_poll
        assert frontend.poll._state is frontend.menu
        assert frontend.presenter.on_subagent_run.__self__ is frontend.subagents
        assert "/start" in frontend.bridge._command_handlers
    finally:
        await frontend.close()
        background.close()


async def test_busy_switch_and_unconfigured_pool(tmp_path, telegram_api):
    """Skip incomplete entries and leave active bot unchanged during work"""
    service = pool(directory=tmp_path, instance_id="one")
    service.save(token="123:secret", name="one", chat_id="")
    bridge = make_bridge(service=service)
    assert not (await bridge.connect_pool())[0]
    assert telegram_api[0] == []
    service.save(token="123:secret", name="one", chat_id="9")
    assert (await bridge.connect_pool())[0]
    service.save(token="456:secret", name="two", chat_id="9")
    bridge.begin_turn()

    try:
        with pytest.raises(RuntimeError, match="Finish active work"):
            await bridge.connect_pool(bot_id=456)

        assert bridge.active_bot_id == 123
        assert not service.list_bots()[1].occupied
    finally:
        await bridge.stop()
