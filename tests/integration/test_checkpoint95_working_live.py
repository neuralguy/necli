from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler

from test_checkpoint93_terminal_e2e import TerminalRig

_ANSI_STYLE = re.compile(rb"\x1b\[[0-9;]*m")
_WORKING_SECONDS = re.compile(rb"Working\s+(\d+)s")


def _observed_working_seconds(data: bytearray) -> set[int]:
    """Read full timer headers and partial dimmed digit redraws from terminal output"""
    output = bytes(data)
    seconds = {int(value) for value in _WORKING_SECONDS.findall(_ANSI_STYLE.sub(b"", output))}

    if not seconds:
        return seconds

    for fragment in output.split(b"\x1b[0;2m")[1:]:
        value = fragment.split(b"\x1b[0m", 1)[0]

        if value.isdigit():
            seconds.add(int(value))

    return seconds


def test_working_keeps_ticking_before_and_between_sse_chunks(tmp_path):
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


def test_ticker_survives_failure_of_unrelated_mascot_hook():
    """Optional mascot callback failures must never stop Working repainting."""
    import asyncio
    import time
    from types import SimpleNamespace

    from necli.interfaces.cli.ui.shell import Shell

    async def exercise():
        stop = asyncio.Event()
        active = [False]
        redraws = []
        warnings = []
        now = time.monotonic()

        def broken_hook():
            raise TypeError("optional mascot callback crashed")

        shell = SimpleNamespace(
            _stopped=stop,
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
        ticker = asyncio.create_task(Shell._ticker(shell))
        try:
            await asyncio.sleep(0.13)
            active[0] = True
            await asyncio.sleep(0.35)
            assert len(redraws) >= 2, "Broken mascot callback killed the shell redraw task"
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
