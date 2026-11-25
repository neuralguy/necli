import asyncio

from necli.interfaces.cli.commands.agent_queue import AgentQueue
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language):
        self.values = {"language": language}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, *, level, event_name, message, values):
        self.events.append((level, event_name, values))


async def no_op(_):
    return None


def make_queue(settings, diagnostics, **kwargs):
    return AgentQueue(
        run_turn=kwargs.pop("run_turn", no_op),
        run_slash=no_op,
        localization=Localization(settings=settings),
        diagnostics=diagnostics,
        **kwargs,
    )


def test_independent_queue_localization_tracks_owned_settings():
    ru = Settings("ru")
    en = Settings("en")
    russian = make_queue(ru, Diagnostics())
    english = make_queue(en, Diagnostics())

    for queue in (russian, english):
        queue.submit_user("first")
        queue.submit_user("second")

    russian_status = russian.status_text()
    english_status = english.status_text()
    assert russian_status and english_status
    assert russian_status != english_status
    ru.set_value(key="language", value="en")
    assert russian.status_text() == english_status
    assert english.status_text() == english_status


def test_failing_change_callback_records_diagnostics_without_crashing_queue():
    diagnostics = Diagnostics()

    def broken_change():
        raise ValueError("callback")

    queue = make_queue(Settings("en"), diagnostics, on_change=broken_change)
    queue.submit_user("hello")
    assert queue.current_kind == "user"
    assert diagnostics.events == [
        ("debug", "queue.on_change_failed", {"error": "ValueError('callback')"})
    ]


def test_worker_failure_is_reported_and_queue_can_continue():
    diagnostics = Diagnostics()
    received = []

    async def run_turn(texts):
        received.extend(texts)
        if texts == ["first"]:
            raise RuntimeError("turn")

    async def scenario():
        queue = make_queue(Settings("en"), diagnostics, run_turn=run_turn)
        queue.submit_user("first")
        queue.submit_user("second")
        queue.start()
        try:
            for _ in range(50):
                if received == ["first", "second"]:
                    break
                await asyncio.sleep(0.001)
            assert received == ["first", "second"]
        finally:
            await queue.stop()

    asyncio.run(scenario())
    assert any(
        event[1] == "queue.turn_failed" and event[2]["error"] == "RuntimeError('turn')"
        for event in diagnostics.events
    )


def test_queue_displays_worker_errors_and_keeps_processing():
    diagnostics = Diagnostics()
    shown = []
    seen = []

    async def run_turn(texts):
        seen.extend(texts)
        if texts == ["broken"]:
            raise RuntimeError("example failure")

    async def scenario():
        queue = make_queue(Settings("en"), diagnostics, run_turn=run_turn, on_error=shown.append)
        queue.submit_user("broken")
        queue.submit_user("next")
        queue.start()
        try:
            for _ in range(100):
                if len(seen) == 2:
                    break
                await asyncio.sleep(0.001)
        finally:
            await queue.stop()

    asyncio.run(scenario())
    assert seen == ["broken", "next"]
    assert len(shown) == 1
    assert str(shown[0]) == "example failure"
