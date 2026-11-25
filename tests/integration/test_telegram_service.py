import asyncio
import io
import json
import os
import signal
import sys
from types import SimpleNamespace

import pytest
from aiohttp import web
from PIL import Image

try:
    import pty
except ImportError:
    pty = None

from necli.application.telegram_pool import TelegramPoolService
from necli.bootstrap.session import create_session_service
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter


@pytest.fixture
async def telegram_service_api():
    """Serve the Bot API and model wire protocol while observing live requests"""
    state = SimpleNamespace(
        updates=[], requests=asyncio.Queue(), outgoing=asyncio.Queue(), polling=asyncio.Event(),
        preview_sent=asyncio.Event(), next_message=100, seen=[], files={}, uploads=asyncio.Queue(),
    )

    async def telegram(request):
        """Accept only protocol requests and retain their outgoing messages"""
        method = request.match_info["method"]
        body = dict(await request.post())

        if method == "getMe":
            result = {"id": 123, "is_bot": True, "first_name": "Bot", "username": "fixture_bot"}
        elif method == "deleteWebhook":
            assert body == {"drop_pending_updates": "true"}
            state.updates.clear()
            result = True
        elif method == "getUpdates":
            offset = int(body.get("offset", 0))
            state.updates[:] = [item for item in state.updates if item["update_id"] >= offset]
            state.polling.set()
            await asyncio.sleep(delay=0.01)
            result = list(state.updates)
        elif method == "getFile":
            file_id = body["file_id"]
            result = {"file_id": file_id, "file_unique_id": file_id, "file_path": file_id}
        elif method in {"sendMessage", "editMessageText"}:
            state.next_message += 1
            identifier = int(body.get("message_id", state.next_message))
            result = {"message_id": identifier, "date": 1, "chat": {"id": 9, "type": "private"}, "text": body["text"]}
            state.outgoing.put_nowait((method, identifier, body))

            if body["text"] == "Live preview":
                state.preview_sent.set()
        elif method == "sendMediaGroup":
            photos = []
            result = []

            for item in json.loads(body["media"]):
                upload = body[item["media"].removeprefix("attach://")]
                photos.append((item["type"], upload.filename, upload.file.read()))
                state.next_message += 1
                result.append({"message_id": state.next_message, "date": 1, "chat": {"id": 9, "type": "private"}})

            state.uploads.put_nowait((method, int(body["chat_id"]), photos))
        elif method in {"sendPhoto", "sendDocument"}:
            field = {"sendPhoto": "photo", "sendDocument": "document"}[method]
            upload = body[body[field].removeprefix("attach://")]
            state.uploads.put_nowait((method, int(body["chat_id"]), upload.filename, upload.file.read()))

            if upload.filename == "rejected.txt":
                return web.json_response(data={"ok": False, "error_code": 400, "description": "Bad Request: rejected fixture"}, status=400)

            state.next_message += 1
            result = {"message_id": state.next_message, "date": 1, "chat": {"id": 9, "type": "private"}}
        else:
            result = True

        return web.json_response(data={"ok": True, "result": result})

    async def download(request):
        """Serve uploaded document bytes through the Telegram file endpoint"""
        return web.Response(body=state.files[request.match_info["file_id"]])

    async def model(request):
        """Deliver one model response chosen by the test"""
        body = await request.json()
        answer = asyncio.get_running_loop().create_future()
        state.seen.append(body)
        state.requests.put_nowait((body, answer))
        delta, wait_for_preview = await answer
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request=request)

        async def send(*, content, reason=None):
            """Send one structured response chunk"""
            data = {"id": "service-test", "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": content, "finish_reason": reason},
            ]}
            await stream.write(data=f"data: {json.dumps(data)}\n\n".encode())

        await send(content={"role": "assistant", **delta})

        if wait_for_preview:
            await asyncio.wait_for(fut=state.preview_sent.wait(), timeout=5)
            await send(content={"content": " and final"})

        reason = "stop"

        if "tool_calls" in delta:
            reason = "tool_calls"

        await send(content={}, reason=reason)
        await stream.write(data=b"data: [DONE]\n\n")
        return stream

    app = web.Application()
    app.router.add_post(path="/bot{token}/{method}", handler=telegram)
    app.router.add_get(path="/file/bot{token}/{file_id}", handler=download)
    app.router.add_post(path="/v1/chat/completions", handler=model)
    runner = web.AppRunner(app=app)
    await runner.setup()
    site = web.TCPSite(runner=runner, host="127.0.0.1", port=0)
    await site.start()
    state.url = f"http://127.0.0.1:{runner.addresses[0][1]}"

    try:
        yield state
    finally:
        await runner.cleanup()


def service_config(*, home, base_url):
    """Configure a real provider and bot pool in a test-only runtime home"""
    home.mkdir()
    (home / "config.json").write_text(data=json.dumps({
        "active_api": "fixture", "active_api_model": "fixture-model", "language": "en",
        "telegram_enabled": False, "tool_permissions": {"read": "ask", "shell": "allow"},
    }), encoding="utf-8")
    (home / "apis.json").write_text(data=json.dumps({"providers": [{
        "id": "fixture", "name": "Fixture", "type": "openai_compatible",
        "base_url": f"{base_url}/v1", "api_format": "openai", "enabled": True,
        "streaming": True, "default_model": "fixture-model",
        "models": [{"id": "fixture-model", "name": "Fixture model"}],
    }], "keys": {"fixture": ["test-key"]}}), encoding="utf-8")
    owner = TelegramPoolService(
        repository=SqliteTelegramPool(directory=home / "telegram"),
        instance_id="test-observer", pid=os.getpid(), workdir=str(home),
    )
    owner.save(token="123:fixture", name="Fixture bot", chat_id="9")
    return owner


def user_update(*, state, identifier, text, chat_id=9):
    """Submit a user message for polling"""
    state.updates.append({"update_id": identifier, "message": {
        "message_id": identifier, "date": 1, "chat": {"id": chat_id, "type": "private"},
        "from": {"id": 7, "is_bot": False, "first_name": "User"}, "text": text,
    }})


def document_update(*, state, identifier, filename, data, caption=None, group=None):
    """Submit a file that can be retrieved through the mock Bot API"""
    file_id = f"document-{identifier}"
    state.files[file_id] = data
    state.updates.append({"update_id": identifier, "message": {
        "message_id": identifier, "date": 1, "chat": {"id": 9, "type": "private"},
        "from": {"id": 7, "is_bot": False, "first_name": "User"}, "caption": caption,
        "media_group_id": group, "document": {"file_id": file_id, "file_unique_id": file_id, "file_name": filename},
    }})


def click_button(*, state, identifier, message_id, callback):
    """Submit one button click from the authorized chat"""
    state.updates.append({"update_id": identifier, "callback_query": {
        "id": str(identifier), "data": callback, "chat_instance": "fixture",
        "from": {"id": 7, "is_bot": False, "first_name": "User"},
        "message": {"message_id": message_id, "date": 1, "chat": {"id": 9, "type": "private"}},
    }})


def tool_delta(*, name, identifier, arguments):
    """Build the provider's native function-call payload"""
    return {"tool_calls": [{"index": 0, "id": identifier, "type": "function", "function": {
        "name": name, "arguments": json.dumps(arguments),
    }}]}


async def output_matching(*, state, match):
    """Wait for an outgoing Telegram request with the desired protocol fields"""
    async def find():
        """Consume unrelated transport requests before the expected one"""
        while True:
            method, identifier, fields = await state.outgoing.get()

            if match(method, fields):
                return identifier, fields

    return await asyncio.wait_for(fut=find(), timeout=10)


@pytest.mark.skipif(condition=os.name != "posix", reason="Bot reservations and SIGTERM require POSIX")
async def test_standalone_telegram_streams_requests_and_releases_bot(tmp_path, telegram_service_api):
    """Exercise the real runtime, workspace, tools, transport and shutdown without a TTY"""
    state = telegram_service_api
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "sample.txt").write_text(data="workspace fixture content\n", encoding="utf-8")
    release = workspace / "release-background"
    pool = service_config(home=home, base_url=state.url)
    sessions = create_session_service(root=home / "sessions", pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter())
    saved = sessions.create(working_dir=str(workspace))
    for index in range(5):
        saved.add_user_message(content=f"Archived question {index}")
        saved.add_assistant_message(content=f"Archived answer {index}", usage={"input": 150, "output": 25, "cache_read": 50})

    saved.add_user_message(content="Remember the archived project")
    saved.add_assistant_message(content="The archived project is Violet", usage={"input": 150, "output": 25, "cache_read": 50})
    sessions.rename(session=saved, user_text="Remember the archived project")
    sessions.save(session=saved)
    env = {**os.environ, "NECLI_HOME": str(home), "NECLI_LOG_DIR": str(tmp_path / "logs")}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        """
import importlib.abc
import os
import sys

class NoTerminal(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == 'prompt_toolkit' or fullname.startswith(('necli.interfaces.cli.ui.shell', 'necli.interfaces.cli.ui.agent', 'necli.bootstrap.terminal_root')):
            raise AssertionError(f'Terminal renderer loaded: {fullname}')

sys.meta_path.insert(0, NoTerminal())
assert not sys.stdin.isatty() and not sys.stdout.isatty()
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from necli.interfaces.telegram import bridge
from necli.runtime import main
api = TelegramAPIServer.from_base(base=os.environ['FIXTURE_BOT_API'])
bridge.Bot = lambda **kwargs: Bot(session=AiohttpSession(api=api), **kwargs)
bridge._SEND_INTERVAL = 0
main()
""",
        "tg", "--workdir", str(workspace), env={**env, "FIXTURE_BOT_API": state.url},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )

    try:
        await asyncio.wait_for(fut=state.polling.wait(), timeout=45)
        entry = pool.list_bots()[0]
        assert entry.owner.pid == process.pid
        assert entry.owner.workdir == str(workspace)
        other = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "necli", "tg", "--workdir", str(workspace), env=env,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, busy_error = await asyncio.wait_for(fut=other.communicate(), timeout=45)
        except asyncio.TimeoutError:
            other.kill()
            await other.wait()
            raise

        assert other.returncode == 1, busy_error.decode()
        assert busy_error.decode().strip() == "Error: Telegram could not connect: No free configured bots"

        user_update(state=state, identifier=1, text="ignore unauthorized", chat_id=55)
        document_update(state=state, identifier=2, filename="archive.zip", data=b"unsupported", caption="do not submit")
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Could not read the file. Check that it is readable and supported by read")
        assert state.requests.empty()
        document_update(
            state=state, identifier=3, filename="example.py", data=b"print('attached')\n",
            caption="Read the workspace fixture", group="uploads",
        )
        raster = io.BytesIO()
        Image.new(mode="RGB", size=(2, 2)).save(fp=raster, format="PNG")
        document_update(state=state, identifier=4, filename="pixel.png", data=raster.getvalue(), group="uploads")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["model"] == "fixture-model"
        assert request["stream"] is True
        parts = request["messages"][-1]["content"]
        assert parts[0]["text"].endswith(
            'Read the workspace fixture\n\n<attachment name="example.py">\n1: print(\'attached\')\n</attachment>'
            '\n\n<attachment name="pixel.png" type="image" />'
        )
        assert parts[1]["type"] == "image_url"
        assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
        respond.set_result((tool_delta(name="read", identifier="read-fixture", arguments={"path": "sample.txt"}), False))
        message_id, approval = await output_matching(state=state, match=lambda method, fields: "approve:" in fields.get("reply_markup", ""))
        assert approval["text"] == "Allow read on sample.txt? Risk: read_only\nReads filesystem content"
        callback = json.loads(approval["reply_markup"])["inline_keyboard"][0][0]["callback_data"]
        assert callback.split(":", 1)[0] == "approve"
        assert len(state.seen) == 1
        click_button(state=state, identifier=5, message_id=message_id, callback=callback)
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "read-fixture"
        assert "workspace fixture content" in request["messages"][-1]["content"]
        respond.set_result((tool_delta(name="poll", identifier="poll-fixture", arguments={"steps": [{"question": "Choose a fixture", "options": ["Alpha", "Beta"]}]}), False))
        message_id, question = await output_matching(state=state, match=lambda method, fields: "<b>Choose a fixture</b>" in fields["text"])
        option = json.loads(question["reply_markup"])["inline_keyboard"][0][0]["callback_data"]
        click_button(state=state, identifier=6, message_id=message_id, callback=option)
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "poll-fixture"
        assert request["messages"][-1]["content"] == "Q: Choose a fixture\nA: Alpha"
        assert "telegram_send" in {tool["function"]["name"] for tool in request["tools"]}
        photo_names = [f"pixel-{index}.png" for index in range(11)]

        for name in photo_names:
            (workspace / name).write_bytes(data=raster.getvalue())

        (workspace / "rejected.txt").write_bytes(data=b"reject this upload")
        outside = tmp_path / "outside.txt"
        outside.write_bytes(data=b"outside workspace")
        respond.set_result((tool_delta(name="telegram_send", identifier="send-fixture", arguments={"files": [
            *({"path": name, "as": "photo"} for name in photo_names[:1]),
            {"path": "missing.png", "as": "photo"},
            *({"path": name, "as": "photo"} for name in photo_names[1:]),
            {"path": "rejected.txt"}, {"path": str(outside)},
        ]}), False))
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == (
            "sendMediaGroup", 9, [("photo", name, raster.getvalue()) for name in photo_names[:10]],
        )
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == ("sendPhoto", 9, photo_names[10], raster.getvalue())
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == ("sendDocument", 9, "rejected.txt", b"reject this upload")
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == ("sendDocument", 9, "outside.txt", b"outside workspace")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "send-fixture"
        first, missing, *photos, failure, document, status = request["messages"][-1]["content"].splitlines()
        assert [line.partition(" (message ID: ")[0] for line in [first, *photos]] == [f"Sent {name!r}" for name in photo_names]
        assert missing.partition(": ")[0] == "Failed 'missing.png'"
        assert failure == "Failed 'rejected.txt': Bad Request: rejected fixture"
        assert document.partition(" (message ID: ")[0] == f"Sent {str(outside)!r}"
        assert status == "[exit 1]"
        respond.set_result((tool_delta(name="finish", identifier="finish-fixture", arguments={"text": "Fixture read and poll completed"}), False))
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Fixture read and poll completed")

        user_update(state=state, identifier=7, text="Run the background fixture")
        _, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        respond.set_result((tool_delta(name="shell", identifier="background-fixture", arguments={
            "command": "while [ ! -f release-background ]; do sleep 0.05; done; printf background-finished",
            "background": True,
        }), False))
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "background-fixture"
        assert json.loads(request["messages"][-1]["content"])["status"] == "running"
        respond.set_result((tool_delta(name="finish", identifier="finish-background", arguments={"text": "Background fixture started"}), False))
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Background fixture started")
        release.touch()
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert any("background-finished" in str(message.get("content", "")) for message in request["messages"])
        thinking = "💭 <i>Thinking</i>\n<blockquote>Inspect the background result</blockquote>"
        respond.set_result(({"reasoning_content": "Inspect the background result", "content": "Live preview"}, True))
        answer_preview = "Live preview"
        _, first = await output_matching(state=state, match=lambda method, fields: fields["text"] in (thinking, answer_preview))
        assert first["text"] == thinking
        preview_id, _ = await output_matching(state=state, match=lambda method, fields: method == "sendMessage" and fields["text"] == answer_preview)
        answer_id, _ = await output_matching(state=state, match=lambda method, fields: fields["text"] == "Live preview and final")
        assert answer_id == preview_id

        user_update(state=state, identifier=8, text="/start")
        _, controls = await output_matching(state=state, match=lambda method, fields: method == "sendMessage" and "keyboard" in json.loads(fields.get("reply_markup", "{}")))
        keyboard = json.loads(controls["reply_markup"])["keyboard"]
        button = keyboard[-1][0]["text"]
        user_update(state=state, identifier=9, text=button)
        message_id, catalog = await output_matching(state=state, match=lambda method, fields: method == "sendMessage" and fields["text"] == "<b>Saved sessions</b> · 1/1")
        rows = json.loads(catalog["reply_markup"])["inline_keyboard"]
        callback, = [button["callback_data"] for row in rows for button in row if button["callback_data"].split(":")[2:3] == ["open"] and "Archived question 0" in button["text"]]
        click_button(state=state, identifier=10, message_id=message_id, callback=callback)
        _, details = await output_matching(state=state, match=lambda method, fields: method == "editMessageText" and ":continue:" in fields.get("reply_markup", ""))
        actions = json.loads(details["reply_markup"])["inline_keyboard"][0]
        click_button(state=state, identifier=11, message_id=message_id, callback=actions[1]["callback_data"])
        replay = []

        for _ in range(10):
            _, message = await output_matching(state=state, match=lambda method, fields: method == "sendMessage")
            replay.append(message["text"])

        summary = "\n\n<b>Requests:</b> 1\n<b>Tokens:</b> ♻️50 · ⬆️100 · ⬇️25"
        assert replay == [
            text for index in range(1, 5) for text in (f"📨 <i>task — Archived question {index}</i>{summary}", f"Archived answer {index}")
        ] + [f"📨 <i>task — Remember the archived project</i>{summary}", "The archived project is Violet"]

        user_update(state=state, identifier=12, text="Continue the archived project")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert [(message["role"], message["content"]) for message in request["messages"][-3:]] == [
            ("user", "Remember the archived project"),
            ("assistant", "The archived project is Violet"),
            ("user", "Continue the archived project"),
        ]
        respond.set_result(({"content": "Continuing Violet"}, False))
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Continuing Violet")
    finally:
        if process.returncode is None:
            process.send_signal(signal.SIGTERM)

        stdout, stderr = await asyncio.wait_for(fut=process.communicate(), timeout=15)
        if process.returncode != 0:
            pytest.fail(f"Process exit {process.returncode}\n{stdout.decode()}\n{stderr.decode()}", pytrace=False)

    assert pool.list_bots()[0].occupied is False
    histories = {path.parent.name: path.read_text(encoding="utf-8") for path in (home / "sessions").rglob("history.json")}
    assert "Continuing Violet" in histories.pop(saved.id)
    original, = histories.values()
    assert "Live preview and final" in original
    assert "example.py" in original
    assert "pixel.png" in original
    assert "Continuing Violet" not in original
    assert not (home / "ui.toml").exists()


@pytest.mark.skipif(condition=pty is None, reason="Terminal bridge requires a PTY")
async def test_terminal_bridge_routes_tool_interactions_to_telegram(tmp_path, telegram_service_api):
    """Route interactions to the chat and expose identical tool schemas from both inputs"""
    state = telegram_service_api
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "sample.txt").write_text(data="local fixture content\n", encoding="utf-8")
    service_config(home=home, base_url=state.url)
    config_file = home / "config.json"
    config = json.loads(config_file.read_text(encoding="utf-8"))
    config.update(onboarded=True, telegram_enabled=True, update_check_enabled=False, telegram_silent_mode=True)
    config_file.write_text(data=json.dumps(config), encoding="utf-8")
    master, slave = pty.openpty()
    loop = asyncio.get_running_loop()
    output = bytearray()

    def drain_terminal():
        """Keep the terminal writable and retain output for failure diagnostics"""
        try:
            output.extend(os.read(master, 65536))
        except OSError:
            loop.remove_reader(master)

    loop.add_reader(master, drain_terminal)
    process = None

    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c",
            """
import os
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from necli.interfaces.telegram import bridge
from necli.runtime import main
api = TelegramAPIServer.from_base(base=os.environ['FIXTURE_BOT_API'])
bridge.Bot = lambda **kwargs: Bot(session=AiohttpSession(api=api), **kwargs)
bridge._SEND_INTERVAL = 0
main()
""",
            "cli", "--workdir", str(workspace), stdin=slave, stdout=slave, stderr=slave,
            env={**os.environ, "NECLI_HOME": str(home), "NECLI_LOG_DIR": str(tmp_path / "logs"), "FIXTURE_BOT_API": state.url, "TERM": "xterm-256color"},
        )
        await asyncio.wait_for(fut=state.polling.wait(), timeout=45)
        document_update(state=state, identifier=1, filename="drawing.svg", data=b"<svg><rect /></svg>\n")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["content"] == (
            '<attachment name="drawing.svg">\n1: <svg><rect /></svg>\n</attachment>'
        )
        telegram_tools = request["tools"]
        respond.set_result((tool_delta(name="read", identifier="read-fixture", arguments={"path": "sample.txt"}), False))
        message_id, approval = await output_matching(state=state, match=lambda method, fields: "approve:" in fields.get("reply_markup", ""))
        assert approval["text"] == "Allow read on sample.txt? Risk: read_only\nReads filesystem content"
        allow, deny = json.loads(approval["reply_markup"])["inline_keyboard"][0]
        assert allow["callback_data"].partition(":")[0] == "approve"
        assert deny["callback_data"].partition(":")[0] == "deny"
        assert len(state.seen) == 1
        click_button(state=state, identifier=2, message_id=message_id, callback=deny["callback_data"])
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "read-fixture"
        assert request["messages"][-1]["content"] == "[permission denied] telegram approval\n[exit 1]"
        respond.set_result((tool_delta(name="poll", identifier="poll-fixture", arguments={"steps": [{"question": "Which color?", "options": ["Red", "Blue"]}]}), False))
        message_id, question = await output_matching(state=state, match=lambda method, fields: fields["text"].startswith("📊 <b>Which color?</b>"))
        option = json.loads(question["reply_markup"])["inline_keyboard"][1][0]["callback_data"]
        click_button(state=state, identifier=3, message_id=message_id, callback=option)
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "poll-fixture"
        assert request["messages"][-1]["content"] == "Q: Which color?\nA: Blue"
        assert "telegram_send" in {tool["function"]["name"] for tool in request["tools"]}
        respond.set_result((tool_delta(name="telegram_send", identifier="bridge-send", arguments={"files": [{"path": "sample.txt"}]}), False))
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == ("sendDocument", 9, "sample.txt", b"local fixture content\n")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "bridge-send"
        respond.set_result((tool_delta(name="finish", identifier="finish-fixture", arguments={"text": "Telegram interaction done"}), False))
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Telegram interaction done")
        os.write(master, b"Send sample.txt to Telegram\r")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["content"] == "Send sample.txt to Telegram"
        assert request["tools"] == telegram_tools
        respond.set_result((tool_delta(name="telegram_send", identifier="terminal-send", arguments={"files": [{"path": "sample.txt"}]}), False))
        assert await asyncio.wait_for(fut=state.uploads.get(), timeout=10) == ("sendDocument", 9, "sample.txt", b"local fixture content\n")
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "terminal-send"
        respond.set_result((tool_delta(name="finish", identifier="terminal-finish", arguments={"text": "Terminal upload done"}), False))
        await output_matching(state=state, match=lambda method, fields: fields["text"] == "Terminal upload done")
    except (AssertionError, TimeoutError, asyncio.TimeoutError) as error:
        pytest.fail(f"{error!r}\n{output.decode(errors='replace')[-3000:]}", pytrace=False)
    finally:
        try:
            if process is not None and process.returncode is None:
                process.terminate()

                try:
                    await asyncio.wait_for(fut=process.wait(), timeout=10)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
        finally:
            loop.remove_reader(master)
            os.close(master)
            os.close(slave)


@pytest.mark.skipif(condition=os.name != "posix", reason="Signal delivery requires POSIX")
async def test_standalone_telegram_saves_silent_settings_and_sends_only_final_answer(tmp_path, telegram_service_api):
    """Exercise settings callbacks, persisted preferences and completion through both wire protocols"""
    state = telegram_service_api
    home = tmp_path / "home"
    service_config(home=home, base_url=state.url)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c",
        """
import os
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from necli.interfaces.telegram import bridge
from necli.runtime import main
api = TelegramAPIServer.from_base(base=os.environ['FIXTURE_BOT_API'])
bridge.Bot = lambda **kwargs: Bot(session=AiohttpSession(api=api), **kwargs)
bridge._SEND_INTERVAL = 0
main()
""",
        "tg", "--workdir", str(tmp_path),
        env={**os.environ, "NECLI_HOME": str(home), "NECLI_LOG_DIR": str(tmp_path / "logs"), "FIXTURE_BOT_API": state.url},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )

    try:
        await asyncio.wait_for(fut=state.polling.wait(), timeout=45)
        method, _, fields = await asyncio.wait_for(fut=state.outgoing.get(), timeout=10)
        assert (method, fields["text"].split(maxsplit=1)[1]) == ("sendMessage", "Agent started")
        user_update(state=state, identifier=1, text="/settings")
        message_id, settings = await output_matching(state=state, match=lambda method, fields: "settings:silent" in fields.get("reply_markup", ""))
        silent_button = json.loads(settings["reply_markup"])["inline_keyboard"][-1][0]
        click_button(state=state, identifier=2, message_id=message_id, callback=silent_button["callback_data"])
        _, silent_menu = await output_matching(state=state, match=lambda method, fields: "silent:toggle" in fields.get("reply_markup", ""))
        silent_rows = json.loads(silent_menu["reply_markup"])["inline_keyboard"]
        click_button(state=state, identifier=3, message_id=message_id, callback=silent_rows[1][1]["callback_data"])
        await output_matching(state=state, match=lambda method, fields: "silent:answer" in fields.get("reply_markup", ""))
        click_button(state=state, identifier=4, message_id=message_id, callback=silent_rows[0][0]["callback_data"])
        await output_matching(state=state, match=lambda method, fields: fields["text"].split("\n", 1)[0] == "<b>Silent mode enabled</b>")
        persisted = json.loads((home / "config.json").read_text(encoding="utf-8"))
        assert persisted["telegram_silent_mode"] is True
        assert persisted["telegram_silent_tool_dump"] is False

        user_update(state=state, identifier=5, text="Silent calculation")
        task_id, _ = await output_matching(
            state=state,
            match=lambda method, fields: method == "sendMessage" and fields["text"].splitlines()[0] == "📨 <i>task — Silent calculation</i>",
        )
        _, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        respond.set_result(({"content": "Intermediate calculation", **tool_delta(name="shell", identifier="silent-shell", arguments={"command": "printf 42"})}, False))
        request, respond = await asyncio.wait_for(fut=state.requests.get(), timeout=10)
        assert request["messages"][-1]["tool_call_id"] == "silent-shell"
        respond.set_result((tool_delta(name="finish", identifier="silent-finish", arguments={"text": "The result is 42"}), False))
        delivery = []

        while not delivery or delivery[-1][2] != "The result is 42":
            method, identifier, fields = await asyncio.wait_for(fut=state.outgoing.get(), timeout=10)
            delivery.append((method, identifier, fields["text"]))

        assert [text for method, _, text in delivery if method == "sendMessage"] == ["The result is 42"]
        assert delivery[-2][:2] == ("editMessageText", task_id)
    finally:
        if process.returncode is None:
            process.send_signal(signal.SIGTERM)

        stdout, stderr = await asyncio.wait_for(fut=process.communicate(), timeout=45)
        assert process.returncode == 0, f"{stdout.decode()}\n{stderr.decode()}"

    await output_matching(state=state, match=lambda method, fields: method == "sendMessage" and fields["text"].split(maxsplit=1)[-1] == "Agent stopped")


async def test_telegram_rejects_invalid_workspace_before_provider_start(tmp_path):
    """Validate only the requested workspace option before entering the runtime"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "necli", "tg", "--workdir", str(tmp_path / "absent"),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await asyncio.wait_for(fut=process.communicate(), timeout=10)
    assert process.returncode == 2
    assert stderr.decode().splitlines()[-1] == (
        f"Error: Invalid value for '--workdir': Directory '{tmp_path / 'absent'}' does not exist."
    )
