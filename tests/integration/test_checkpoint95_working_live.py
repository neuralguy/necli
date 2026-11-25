from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

from necli.interfaces.cli.ui.shell import Shell
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig

_ANSI_STYLE = re.compile(rb"\x1b\[[0-9;]*m")
_WORKING_SECONDS = re.compile(rb"Working(?:\s+\([^)]*\))?\s+(\d+)s")


def _observed_working_seconds(data: bytearray) -> set[int]:
    """Read full timer headers and timer-specific cursor redraws from terminal output."""
    output = bytes(data)
    headers = _ANSI_STYLE.sub(b"", output).replace(b"\x1b[C", b" ")
    seconds = {int(value) for value in _WORKING_SECONDS.findall(headers)}

    if not seconds:
        return seconds

    for fragment in output.split(b"\x1b[4A\x1b[5C\x1b[0m")[1:]:
        value, separator, _ = fragment.partition(b"\x1b[0m\r")

        if separator and value.isdigit():
            seconds.add(int(value))

    return seconds


def test_observed_working_seconds_only_accepts_timer_redraws():
    output = bytearray(
        b"Working (Mock) 1s\r\n"
        b"Working\x1b[C(Mock) 2s\r\n"
        b"\x1b[4A\x1b[5C\x1b[0m3\x1b[0m\r"
        b"\x1b[4A\x1b[5C\x1b[0m7\x1b[0m\r"
        b"\x1b[0;2m99\x1b[0m"
        b"\x1b[3A\x1b[5C\x1b[0m88\x1b[0m\r"
        b"\x1b[4A\x1b[6C\x1b[0m77\x1b[0m\r"
        b"\x1b[4A\x1b[5C\x1b[0m66\x1b[0m\n"
    )
    assert _observed_working_seconds(output) == {1, 2, 3, 7}
    assert _observed_working_seconds(bytearray(b"\x1b[4A\x1b[5C\x1b[0m9\x1b[0m\r")) == set()


def test_working_timer_advances_while_sse_chunks_are_delayed(tmp_path):
    allow_first = threading.Event()
    allow_second = threading.Event()
    first_sent = threading.Event()
    rig = TerminalRig(tmp_path, lambda _: ("unreachable", []))

    class PausedSseHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            rig.requests.append(payload)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def send_delta(delta, finish_reason=None):
                chunk = {
                    "id": "live95",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
                }
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()

            if not allow_first.wait(12):
                return
            send_delta({"role": "assistant", "content": "PART95"})
            first_sent.set()
            if not allow_second.wait(12):
                return
            send_delta({"content": "_COMPLETE95"})
            send_delta({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    rig.server.RequestHandlerClass = PausedSseHandler
    rig.start()
    try:
        rig.send("show your continuously updating working timer")
        rig.until(lambda: len(rig.requests) > 0, timeout=14)

        # The API connection is open, but it has sent *no* model event yet.
        rig.until(
            lambda: any(second >= 2 for second in _observed_working_seconds(rig.output)), timeout=7
        )
        assert not first_sent.is_set()

        allow_first.set()
        rig.until(first_sent.is_set, timeout=4)

        # A streamed response has started, but its second fragment is withheld.
        # Without the shell ticker, the header remains pinned to the last token.
        # prompt-toolkit redraws only changed character cells, so after the
        # initial full header its timer increments are ANSI cursor edits,
        # not repeated literal "Working 5s" strings.
        rig.until(
            lambda: any(second >= 5 for second in _observed_working_seconds(rig.output)),
            timeout=7,
        )
        assert not allow_second.is_set()

        allow_second.set()
        rig.until(lambda: b"PART95_COMPLETE95" in rig.output, timeout=10)
    finally:
        allow_first.set()
        allow_second.set()
        rig.close()


def test_ticker_disables_failing_mascot_hook_and_continues_redrawing():
    """Optional mascot callback failures must never stop Working repainting."""
    async def exercise():
        stop = asyncio.Event()
        active = [False]
        redraws = []
        warnings = []
        hook_calls = []
        now = time.monotonic()

        def broken_hook():
            hook_calls.append(True)
            raise TypeError("optional mascot callback crashed")

        shell = SimpleNamespace(
            _stopped=stop,
            _terminal_background=None,
            _confirm_exit_until=None,
            _animating=lambda: active[0],
            invalidate=lambda: redraws.append(time.monotonic()),
            mascot_talk=object(),
            overlay=None,
            check_slow_response=broken_hook,
            _log_warning=lambda *args, **kwargs: warnings.append(args),
            _mascot_active_at=now,
            _mascot_session_started=now,
            _mascot_hint_at=now,
            _mascot_sleeping=False,
            _mascot_session_hour=0,
            mascot_idle_sec=60,
        )
        ticker = asyncio.create_task(Shell._ticker(self=shell))
        try:
            await asyncio.sleep(0.13)
            active[0] = True
            await asyncio.sleep(0.35)
            assert len(redraws) >= 2, "Broken mascot callback killed the shell redraw task"
            assert len(hook_calls) == 1
            assert len(warnings) == 1
            assert shell.check_slow_response is None
        finally:
            stop.set()
            ticker.cancel()
            try:
                await ticker
            except asyncio.CancelledError:
                pass

    asyncio.run(exercise())
