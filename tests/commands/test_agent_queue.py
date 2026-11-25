import asyncio

import pytest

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
        run_slash=kwargs.pop("run_slash", no_op),
        is_waiting=kwargs.pop("is_waiting", lambda: False),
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


@pytest.mark.parametrize(argnames="source", argvalues=["user", "telegram"])
def test_waiting_preserves_backlog_until_background_continuation_finishes(source):
    """Retain FIFO messages while allowing fresh input and background continuations"""

    async def scenario():
        """Exercise waiting, direct input, repeated suspension and final queue draining"""
        waiting = False
        received = []
        idle = asyncio.Event()
        drained = asyncio.Event()

        def is_waiting():
            """Read the current turn suspension state"""
            return waiting

        def on_change():
            """Signal that the worker has settled into an idle wait"""

            if not queue.busy and queue.current_kind is None:
                idle.set()

        async def run_turn(texts, *, images=None):
            """Suspend the initial turn and record subsequent delivered input"""
            nonlocal waiting
            received.append((texts, images))

            if texts == ["start"]:
                waiting = True

            if texts == ["last"]:
                drained.set()

        async def run_slash(text):
            """Model an intermediate pause and a completed background continuation"""
            nonlocal waiting
            received.append(text)

            if text == "resume":
                waiting = False

        queue = make_queue(
            settings=Settings(language="en"), diagnostics=Diagnostics(),
            run_turn=run_turn, run_telegram_turn=run_turn, run_slash=run_slash,
            is_waiting=is_waiting, on_change=on_change,
        )
        queue.submit_user(text="start")
        queue.submit_user(text="older")
        queue.submit_telegram(text="photo", images=[b"photo"])
        queue.submit_user(text="last")
        queue.submit_slash(text="pause-again")
        queue.start()

        try:
            await asyncio.wait_for(fut=idle.wait(), timeout=1)
            assert received == [(["start"], None), "pause-again"]
            assert queue.pending_message_texts() == ["older", "photo", "last"]
            idle.clear()

            if source == "telegram":
                queue.submit_telegram(text="fresh", images=[b"fresh-photo"])
            else:
                queue.submit_user(text="fresh")

            await asyncio.wait_for(fut=idle.wait(), timeout=1)

            if source == "telegram":
                assert received[-1] == (["fresh"], [b"fresh-photo"])
            else:
                assert received[-1] == (["fresh"], None)

            assert queue.pending_message_texts() == ["older", "photo", "last"]
            queue.submit_slash(text="resume")
            await asyncio.wait_for(fut=drained.wait(), timeout=1)
            assert received[-4:] == [
                "resume", (["older"], None), (["photo"], [b"photo"]), (["last"], None),
            ]
            assert queue.pending_message_texts() == []
        finally:
            await queue.stop()

    asyncio.run(main=scenario())
