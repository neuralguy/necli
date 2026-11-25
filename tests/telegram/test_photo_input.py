import asyncio
import io
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.methods import SendPhoto
from aiogram.types import Message
from PIL import Image

from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.providers import ProviderCapabilities, UsageSnapshot
from necli.core.models.telegram import IncomingMessage
from necli.interfaces.cli.commands import turn_execution
from necli.interfaces.cli.commands.activity_display import _mirror_user_to_tg
from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.commands.event_queue import _tg_pump
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_USER
from necli.interfaces.telegram.bridge import TelegramBridge


def photo_bytes():
    """Create a small JPEG payload for the inbound transport"""
    buffer = io.BytesIO()
    Image.new(mode="RGB", size=(2, 2), color="red").save(fp=buffer, format="JPEG")
    return buffer.getvalue()


async def start_bridge(*, monkeypatch, payload, download_error=False):
    """Start the real dispatcher with mocked external network operations"""
    monkeypatch.setattr(Bot, "get_me", AsyncMock(return_value=SimpleNamespace(id=123, username="test")))
    monkeypatch.setattr(target=Bot, name="delete_webhook", value=AsyncMock())

    async def download(self, *, file, destination):
        """Write the requested photo or simulate a transport failure"""
        if download_error:
            raise OSError("download unavailable")

        assert self.token == "123:token"
        assert file.file_id == "large"
        destination.write(payload)

    monkeypatch.setattr(Bot, "download", download)
    monkeypatch.setattr(TelegramBridge, "_run_polling", AsyncMock())
    monkeypatch.setattr(TelegramBridge, "_run_sender", AsyncMock())
    bridge = TelegramBridge(services=MagicMock(), localization=MagicMock(), diagnostics=MagicMock())
    started, _ = await bridge.start(token="123:token", chat_id=7)
    assert started
    return bridge


def message(*, caption):
    """Build an incoming Telegram photo with multiple available sizes"""
    return Message.model_validate(obj={
        "message_id": 1,
        "date": 1,
        "chat": {"id": 7, "type": "private"},
        "from": {"id": 3, "is_bot": False, "first_name": "User"},
        "caption": caption,
        "photo": [
            {"file_id": "small", "file_unique_id": "small", "width": 1, "height": 1},
            {"file_id": "large", "file_unique_id": "large", "width": 2, "height": 2},
        ],
    })


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("source", ["photo", "telegram", "cli"])
@pytest.mark.parametrize("caption", [None, "What is shown?", "<task> &\n" + "я" * 210])
def test_frontend_input_reaches_agent_with_telegram_mirroring_and_status(
    *, monkeypatch, tmp_path, caption, source, silent
):
    """Exercise frontend input, task status, silent buffering, and attachment persistence"""
    payload = photo_bytes()
    state = MagicMock()
    state.shell = SimpleNamespace(submissions=asyncio.Queue())
    state.msg_num = 0
    state.mascot_hooks = None
    telegram_poll, telegram_permissions = object(), object()
    state.telegram_interactions.return_value = (telegram_poll, telegram_permissions)
    state.mentor_task = ""
    state.pending_context = None
    state.mode_state = {"mode": next(iter(AgentMode)).value, "changed": False}
    state.cur_model = "test"
    state.frontend_services.settings.get.return_value = False
    state.frontend_services.sessions.location.return_value = tmp_path
    state.agent_run.model = ModelSelection(provider_id="test", model_id="test")
    state.agent_run.runtime.background.has_pending_finished.return_value = False
    state.agent_run.context.waiting_for_background = False
    state.agent_run.conversation.session = None
    state.agent_run.execute = AsyncMock()
    state.session.message_count = 1
    state.prompt_input.get_and_clear_images.return_value = [tmp_path / "local.png"]
    state.projection = MagicMock()

    for name in (
        "_maybe_launch_recap", "build_status_line", "set_current_context",
        "set_session_terminal_title", "_set_activity_status", "_refresh_status",
        "create_run_presenter", "_notify_turn_done", "_print_response_separator",
        "_schedule_recap_output",
    ):
        monkeypatch.setattr(turn_execution, name, MagicMock())

    for name in ("_apply_pending_round_compress", "_maybe_auto_compress", "_evaluate_completed_mentor"):
        monkeypatch.setattr(turn_execution, name, AsyncMock())

    monkeypatch.setattr(turn_execution, "expand_at_references", MagicMock(return_value=("", "", [])))
    monkeypatch.setattr(turn_execution, "use_cli_projection", lambda **kwargs: nullcontext())

    async def execute(*, coroutine, **kwargs):
        """Run the real turn's agent coroutine without terminal input"""
        await coroutine
        return 0, False

    monkeypatch.setattr(turn_execution, "_run_with_interrupt", execute)

    async def scenario():
        """Deliver the photo while preserving per-message queue ownership"""
        bridge = await start_bridge(monkeypatch=monkeypatch, payload=payload)
        values = {"telegram_silent_mode": silent}
        bridge.services.settings.get.side_effect = lambda *, key, default=None: values.get(key, default)
        bridge.services.background.running.return_value = False
        provider = bridge.services.providers.get_provider.return_value
        provider.descriptor.capabilities = ProviderCapabilities()
        provider.can_refresh_authenticated_usage = False
        bridge.services.providers.usage.return_value = UsageSnapshot(provider_id="test", values={"balance": 4.25})
        monkeypatch.setattr(target=bridge, name="_bot_send", value=AsyncMock(return_value=42))
        monkeypatch.setattr(target=bridge, name="pin_message_by_id", value=AsyncMock())
        monkeypatch.setattr(target=bridge, name="edit_message_text_by_id", value=AsyncMock(return_value=True))
        bridge.localization.t.side_effect = Localization(settings=bridge.services.settings).t
        agent_started = asyncio.Event()
        finish_agent = asyncio.Event()

        async def execute_agent(*, request):
            """Keep the turn active while inspecting real transport queues and status ownership"""
            assert request.request.text
            assert request.file_delivery is bridge

            if source == "cli":
                assert state.agent_run.interaction_port is state.interaction_port
                assert state.agent_run.context.permission_policy is state.permission_policy
            else:
                assert state.agent_run.interaction_port is telegram_poll
                assert state.agent_run.context.permission_policy is telegram_permissions

            assert bridge._task_status_message_id == 42
            expected = " ".join(request.request.text[:200].split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            assert bridge._task_status_text == f"📨 <i>task — {expected}</i>"
            bridge.services.providers.usage.assert_called_once_with(provider_id="test")
            assert bridge._bot_send.await_args.kwargs["text"].splitlines()[1:] == ["<b>Balance:</b> 4.25$"]
            assert bridge._task_status_task is not None
            assert not bridge._task_status_task.done()
            bridge.send(text="tool output", tool_result=True)
            agent_started.set()
            await finish_agent.wait()

        state.agent_run.execute.side_effect = execute_agent

        async def run_turn(texts, *, images=None):
            """Forward either frontend through the same production turn"""
            await turn_execution._run_turn(
                state=state, texts=texts, tg_bridge=bridge, images=images, from_telegram=source != "cli"
            )

        queue = AgentQueue(
            run_turn=run_turn, run_slash=AsyncMock(), run_telegram_turn=run_turn,
            localization=MagicMock(), diagnostics=MagicMock(), is_waiting=lambda: False,
        )
        state.agent_queue = queue
        adapter = InteractiveAdapter(
            shell=state.shell, queue=queue, background_command="background",
            run_immediate=AsyncMock(), interrupt=MagicMock(),
            mirror_user=lambda *, text: _mirror_user_to_tg(text=text, tg_bridge=bridge, state=state),
            mark_working=MagicMock(), on_task_done=MagicMock(),
            refresh_appearance=MagicMock(),
        )
        pump = None

        try:
            if source == "cli":
                state.shell.submissions.put_nowait(item=(SUBMIT_USER, caption or "hello"))
            else:
                if source == "photo":
                    await bridge._dp.message.handlers[0].callback(message=message(caption=caption))
                else:
                    bridge.incoming_queue.put_nowait(item=IncomingMessage(
                        text=caption or "hello", chat_id=7, user_id=3, username=""
                    ))

                pump = asyncio.create_task(coro=_tg_pump(state=state, tg_bridge=bridge))
                submitted = await asyncio.wait_for(fut=state.shell.submissions.get(), timeout=1)
                state.shell.submissions.put_nowait(item=submitted)
            state.shell.submissions.put_nowait(item=(SUBMIT_EOF, None))
            await adapter.run()
            worker = queue.start()
            await asyncio.wait_for(fut=agent_started.wait(), timeout=1)
            bridge._bot_send.assert_awaited_once()

            if source == "cli":
                mirrored, markup = bridge._send_queue.get_nowait()
                assert mirrored.endswith((caption or "hello").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
                assert markup is None

            if silent:
                assert bridge._send_queue.empty()
                assert bridge._silent_buffer == [("tool output", None)]
            else:
                assert bridge._send_queue.get_nowait() == ("tool output", None)
                assert bridge._silent_buffer == []

            finish_agent.set()

            for _ in range(100):
                if not queue.busy:
                    break

                await asyncio.sleep(delay=0.001)

            assert not queue.busy
            assert not worker.done()
            assert bridge._task_status_task is None
            assert bridge._silent_buffer == []

            if silent:
                assert bridge._send_queue.get_nowait() == ("tool output", None)

            assert bridge._send_queue.empty()
            queue._diagnostics.record.assert_not_called()
        finally:
            if pump is not None:
                pump.cancel()

                with pytest.raises(asyncio.CancelledError):
                    await pump

            await queue.stop()
            await bridge.stop()

    asyncio.run(main=scenario())
    if source != "photo":
        state.prompt_input.get_and_clear_images.assert_called_once_with()
        assert state.agent_run.execute.call_args.kwargs["request"].request.text == (caption or "hello")
        return

    state.prompt_input.get_and_clear_images.assert_not_called()
    request = state.agent_run.execute.call_args.kwargs["request"].request
    assert request.text == (caption or "[image]")
    assert len(request.images) == 1
    path = request.images[0]
    assert path.parent == tmp_path / "telegram_images"
    assert path.read_bytes() == payload
    attachment = state.session.add_user_message.call_args.kwargs["attachments"][0]
    assert attachment["path"] == str(path)
    assert attachment["mime"] == "image/jpeg"


async def test_remote_screen_photo_uses_telegram_upload_contract(*, monkeypatch):
    """Send screenshot bytes through the real aiogram method validation"""
    bridge = await start_bridge(monkeypatch=monkeypatch, payload=b"")
    calls = []

    async def send_photo(self, **kwargs):
        """Validate and record the outgoing Telegram method"""
        calls.append(SendPhoto(**kwargs))
        return SimpleNamespace(message_id=42)

    monkeypatch.setattr(Bot, "send_photo", send_photo)

    try:
        assert await bridge.send_photo(image=b"screen", caption="mark") == 42
        assert calls[0].chat_id == 7
        assert calls[0].caption == "mark"
        assert b"".join([chunk async for chunk in calls[0].photo.read(bot=bridge._bot)]) == b"screen"
    finally:
        await bridge.stop()


def test_photo_download_error_is_reported_without_submission(*, monkeypatch):
    """Reject incomplete photo input and report the download failure"""
    async def scenario():
        """Invoke the production handler with a failing photo transport"""
        bridge = await start_bridge(monkeypatch=monkeypatch, payload=b"", download_error=True)
        bridge.localization.t.return_value = "Photo could not be downloaded"
        monkeypatch.setattr(bridge, "send_immediate", AsyncMock())

        try:
            await bridge._dp.message.handlers[0].callback(message=message(caption="Analyze"))
            assert bridge.incoming_queue.empty()
            bridge.localization.t.assert_called_with(key="tgm.photo_download_failed")
            bridge.send_immediate.assert_awaited_once_with(text="Photo could not be downloaded")
            diagnostic = bridge.diagnostics.record.call_args.kwargs
            assert diagnostic["event_name"] == "telegram.photo.download_failed"
            assert isinstance(diagnostic["values"]["exception"], OSError)
        finally:
            await bridge.stop()

    asyncio.run(main=scenario())


def test_pending_remote_control_consumes_photo(*, monkeypatch):
    """Keep remote-desktop marked photos out of the agent input queue"""
    async def scenario():
        """Deliver a photo to an active remote-control listener"""
        bridge = await start_bridge(monkeypatch=monkeypatch, payload=photo_bytes())
        handler = AsyncMock(return_value=True)
        bridge.register_photo_handler(handler=handler)
        monkeypatch.setattr(bridge, "download_photo", AsyncMock())

        try:
            await bridge._dp.message.handlers[0].callback(message=message(caption=None))
            handler.assert_awaited_once()
            bridge.download_photo.assert_not_awaited()
            assert bridge.incoming_queue.empty()
        finally:
            await bridge.stop()

    asyncio.run(main=scenario())


def test_photo_payload_defaults_are_isolated():
    """Keep image lists independent for text-only incoming messages"""
    first = IncomingMessage(text="one", chat_id=7, user_id=3, username="")
    second = IncomingMessage(text="two", chat_id=7, user_id=3, username="")
    first.images.append(b"photo")
    assert second.images == []
