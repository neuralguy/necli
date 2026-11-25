import asyncio

from necli.interfaces.telegram.commands import register_tg_menu


class RecordingBridge:
    is_running = True

    def __init__(self):
        self.commands = {}
        self.callback_handler = None
        self.text_listener = None
        self.aliases = None
        self.bot_commands = None
        self.answered = []
        self.sent = []

    def register_command(self, *, cmd, handler):
        self.commands[cmd] = handler

    def register_button_aliases(self, *, aliases):
        self.aliases = aliases

    def register_callback_handler(self, *, handler):
        self.callback_handler = handler

    def register_text_listener(self, *, handler):
        self.text_listener = handler

    def set_bot_commands_sync(self, *, commands):
        self.bot_commands = commands

    async def answer_callback(self, *, callback_query, text=None, show_alert=False):
        self.answered.append((callback_query, text, show_alert))


class RecordingRemote:
    def __init__(self):
        self.registered = 0

    def register(self):
        self.registered += 1


class RecordingLocalization:
    def t(self, *, key, **values):
        return key


class RecordingState:
    projection = object()
    task = None

    def spawn(self, *, coro):
        self.task = asyncio.create_task(coro)
        return self.task


class RecordingPoll:
    def __init__(self):
        self.callbacks = []

    async def handle_callback(self, *, data, callback_query):
        self.callbacks.append((data, callback_query))


class RecordingSubagentViews:
    async def handle_callback(self, *, data, callback_query):
        raise AssertionError((data, callback_query))


class RecordingDiagnostics:
    def __init__(self):
        self.records = []

    def record(self, *, level, event_name, message, values):
        self.records.append((level, event_name, message, values))


class RecordingServices:
    class Settings:
        def get(self, *, key):
            return False

    settings = Settings()


def test_registration_registers_callbacks_bound_to_frontend_dependencies():
    bridge = RecordingBridge()
    remote = RecordingRemote()
    poll = RecordingPoll()
    localization = RecordingLocalization()
    state = RecordingState()
    diagnostics = RecordingDiagnostics()
    services = RecordingServices()

    register_tg_menu(
        bridge=bridge,
        state=state,
        services=services,
        localization=localization,
        subagent_views=RecordingSubagentViews(),
        poll=poll,
        remote=remote,
        user_prompts=object(),
        diagnostics=diagnostics,
    )

    assert set(bridge.commands) == {
        "/start",
        "/new",
        "/status",
        "/plan",
        "/stop",
        "/compress",
        "/settings",
        "/menu",
        "/mode",
        "/silent",
    }
    assert bridge.callback_handler is not None
    assert bridge.text_listener is not None
    assert bridge.aliases is not None
    assert dict(bridge.bot_commands)["start"] == "tgm.cmd_start"
    assert dict(bridge.bot_commands)["plan"] == "tgm.cmd_plan"
    assert remote.registered == 1

    async def verify_bound_poll_dependencies():
        callback_query = object()
        await bridge.callback_handler(f"poll:{'choice'}", callback_query)
        await asyncio.sleep(0)
        assert poll.callbacks == [(f"poll:{'choice'}", callback_query)]
        assert bridge.answered[0] == (callback_query, None, False)

    asyncio.run(verify_bound_poll_dependencies())
