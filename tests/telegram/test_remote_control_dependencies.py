import asyncio
from types import SimpleNamespace

from necli.core.models.desktop import DesktopScreenshot
from necli.infrastructure.desktop import DesktopAdapter
from necli.interfaces.telegram.remote_control import TelegramRemoteControl


class FakeBridge:
    """Record registered handlers and sent Telegram content"""

    def __init__(self):
        """Initialize recorded bridge state"""
        self.commands = {}
        self.aliases = {}
        self.photos = []
        self.reply_markup = None
        self.photo_handler = None

    def register_command(self, *, cmd, handler):
        """Store one command handler"""
        self.commands[cmd] = handler

    def register_button_aliases(self, *, aliases):
        """Record control aliases"""
        self.aliases.update(aliases)

    def register_photo_handler(self, *, handler):
        """Store the photo handler"""
        self.photo_handler = handler

    async def send_immediate(self, *, text, reply_markup=None):
        """Record the active reply keyboard"""
        self.reply_markup = reply_markup

    async def send_photo(self, *, image, caption=None):
        """Record photo content"""
        self.photos.append((image, caption))
        return len(self.photos)

    async def download_photo(self, *, message):
        """Return marked photo bytes"""
        return b"marked"

    def send(self, *, text, reply_markup=None):
        """Accept queued Telegram content"""


class FakeDesktop:
    """Record desktop operations without controlling a real display"""

    def __init__(self):
        """Initialize screenshot and click records"""
        self.screenshot = DesktopScreenshot(png=b"original", width=10, height=10)
        self.clicks = []

    def capture(self):
        """Return a canonical screenshot"""
        return self.screenshot

    def locate_mark(self, *, original, marked_png):
        """Return a deterministic marked point"""
        assert original is self.screenshot
        assert marked_png == b"marked"
        return 4, 5

    def click(self, *, x, y, button):
        """Record one desktop click"""
        self.clicks.append((x, y, button))

    def press_keys(self, *, text):
        """Accept a key combination"""

    def type_text(self, *, text):
        """Accept typed text"""

    def close(self):
        """Accept desktop cleanup"""


class FakeLocalization:
    """Return localization keys for handler calls"""

    def t(self, *, key):
        """Return the requested key"""
        return key


def make_remote():
    """Build one isolated fake remote-control owner"""
    bridge = FakeBridge()
    desktop = FakeDesktop()
    remote = TelegramRemoteControl(
        bridge=bridge,
        state=SimpleNamespace(),
        localization=FakeLocalization(),
        desktop=desktop,
        diagnostics=SimpleNamespace(),
    )
    return bridge, desktop, remote


def test_remote_handlers_use_instance_desktop_and_pending_state(monkeypatch):
    """Verify registered handlers act only on their owning desktop"""

    async def run():
        """Execute two independent remote-control lifecycles"""
        bridge_one, desktop_one, remote_one = make_remote()
        bridge_two, desktop_two, remote_two = make_remote()
        remote_one.register()
        remote_two.register()
        assert set(bridge_one.commands) == {
            "/control",
            "/screen",
            "/lclick",
            "/lclick2",
            "/rclick",
            "/type",
            "/control_back",
        }
        assert bridge_one.photo_handler == remote_one.on_photo
        await bridge_one.commands["/lclick"]("", None)
        await bridge_two.commands["/screen"]("", None)
        assert len(bridge_one.photos) == 1
        assert len(bridge_two.photos) == 1
        assert await remote_two.on_photo(None) is False

        async def no_screen():
            """Skip post-click capture in the unit test"""

        monkeypatch.setattr(remote_one, "_send_screen", no_screen)
        await remote_one.on_photo(None)
        assert desktop_one.clicks == [(4, 5, 1)]
        assert desktop_two.clicks == []

    asyncio.run(run())


async def test_double_left_click_button_clicks_the_mark_twice_before_refresh(monkeypatch):
    """Verify the keyboard and the timed marked-photo click sequence"""
    bridge, desktop, remote = make_remote()
    delays = []

    async def record_delay(delay):
        """Record click and photo state at each requested delay"""
        delays.append((delay, list(desktop.clicks), len(bridge.photos)))

    monkeypatch.setattr(asyncio, "sleep", record_delay)
    remote.register()
    await bridge.commands["/control"](arg="", message=None)
    row = next(row for row in bridge.reply_markup.keyboard if any(button.text == "tgm.btn_type" for button in row))
    assert [button.text for button in row] == ["tgm.btn_lclick2", "tgm.btn_type"]
    command = bridge.aliases[row[0].text]
    assert command == "/lclick2"
    await bridge.commands[command](arg="", message=None)
    assert desktop.clicks == []
    assert bridge.photos == [(b"original", "tgm.rc_mark_point")]
    assert await bridge.photo_handler(message=None) is True
    assert desktop.clicks == [(4, 5, 1), (4, 5, 1)]
    assert delays == [(0.5, [(4, 5, 1)], 1), (3, [(4, 5, 1), (4, 5, 1)], 1)]
    assert bridge.photos == [(b"original", "tgm.rc_mark_point"), (b"original", None)]
    assert await bridge.photo_handler(message=None) is False


async def test_failed_screenshot_delivery_reports_error_and_clears_pending_click():
    """Report photo delivery failures and do not await an unseen marked image"""
    bridge, _desktop, remote = make_remote()
    errors = []

    async def fail_photo(*, image, caption=None):
        """Simulate an unsuccessful Telegram upload"""
        return None

    async def record_error(*, text, reply_markup=None):
        """Record the error sent to the user"""
        errors.append(text)

    bridge.send_photo = fail_photo
    bridge.send_immediate = record_error
    remote.register()
    await bridge.commands["/screen"]("", None)
    await bridge.commands["/lclick"]("", None)
    assert len(errors) == 2
    assert all("screen photo could not be sent" in error for error in errors)
    assert await remote.on_photo(None) is False


def test_desktop_adapter_construction_does_not_acquire_display():
    """Verify adapter construction leaves X11 unopened"""
    adapter = DesktopAdapter()
    assert adapter._controller is None


def test_remote_control_passes_its_localization_to_keyboard_factories(monkeypatch):
    from necli.interfaces.telegram import remote_control

    async def run():
        bridge, _desktop, remote = make_remote()
        observed = []
        monkeypatch.setattr(
            remote_control,
            "build_control_keyboard",
            lambda *, localization: (
                observed.append(("control", localization)) or "control_keyboard"
            ),
        )
        monkeypatch.setattr(
            remote_control,
            "build_reply_keyboard",
            lambda *, localization: observed.append(("reply", localization)) or "reply_keyboard",
        )
        sent = []

        async def send_immediate(*, text, reply_markup=None):
            sent.append(reply_markup)

        def send(*, text, reply_markup=None):
            sent.append(reply_markup)

        bridge.send_immediate = send_immediate
        bridge.send = send
        await remote.cmd_control("", None)
        await remote.cmd_control_back("", None)
        assert sent == ["control_keyboard", "reply_keyboard"]
        assert observed == [("control", remote.localization), ("reply", remote.localization)]

    asyncio.run(run())


def test_remote_type_prompt_receives_the_owning_telegram_dependencies(monkeypatch):
    from necli.interfaces.telegram import remote_control

    async def run():
        bridge, _desktop, remote = make_remote()
        observed = []

        async def ask(*, hint_html, bridge, state, localization):
            observed.append((bridge, state, localization))
            return "Hello"

        monkeypatch.setattr(remote_control, "ask_value", ask)
        await remote.cmd_type("", None)
        assert observed == [(bridge, remote.state, remote.localization)]

    asyncio.run(run())
