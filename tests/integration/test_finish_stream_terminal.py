import pytest

fcntl = pytest.importorskip(modname="fcntl", reason="POSIX terminal required")
import json
import os
import signal
import struct
import sys
import termios
import threading
from http.server import BaseHTTPRequestHandler

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.parametrize("same_response", [False, True])
@pytest.mark.parametrize("completion_args", [{}, {"text": ""}])
def test_real_interactive_finish_without_text_keeps_answer_once(tmp_path, same_response, completion_args):
    """Confirm an ordinary answer without replaying it in output or session history"""
    answer = "RETAINED_FINAL_ANSWER\n\nCompletion confirmed"
    scripts = [("", [("read", {"path": "notes.txt"})])]

    if same_response:
        scripts.append((answer, [("finish", completion_args)]))
    else:
        scripts.extend([(answer, []), ("", [("finish", completion_args)])])

    def respond(_):
        """Return one scripted response for the recorded request"""
        return scripts.pop(0)

    rig = TerminalRig(tmp_path=tmp_path, responder=respond)
    (rig.work / "notes.txt").touch()
    rig.start()

    try:
        rig.send(text="read notes and answer")

        def completion_recorded():
            """Wait for a persisted completion result rather than terminal decoration"""
            for history in (rig.home / "sessions").glob("*/history.json"):
                messages = json.loads(s=history.read_text())["messages"]

                for message in messages:
                    for result in message.get("tool_results", []):
                        if result["name"] == "finish" and result["status"] == "ok":
                            answers = [item["content"] for item in messages if item.get("role") == "assistant" and item.get("content") == answer]
                            assert answers == [answer]
                            assert result["output"] == ""
                            return True

            return False

        rig.until(predicate=completion_recorded, timeout=20)
        expected_requests = 2

        if not same_response:
            expected_requests = 3
            assert any(message["role"] == "user" and message["content"] == "Continue executing the task or end the turn by calling finish. If you already gave the answer in your previous response, call finish with no arguments ({}) and do not repeat the answer" for message in rig.requests[2]["messages"])

        assert len(rig.requests) == expected_requests
        assert scripts == []
        assert rig.output.count(b"RETAINED_FINAL_ANSWER") == 1
    finally:
        rig.close()


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.parametrize(
    "prefix",
    [
        "EARLY_FINISH_TEXT",
        "| ID | Value |\n| --- | --- |\n"
        + "\n".join(f"| ROW_{index:03d} | VALUE_{index:03d} |" for index in range(60))
        + "\n| LAST | EARLY_FINISH_TEXT |",
    ],
)
def test_real_interactive_finish_text_streams_before_json_closes(tmp_path, prefix):
    """Display completion before the server closes JSON and persist the answer once"""
    release = threading.Event()
    ended = threading.Event()
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("", []))

    class Handler(BaseHTTPRequestHandler):
        """Serve a completion whose second fragment waits for terminal verification"""

        def log_message(self, *_):
            """Disable HTTP access logging for the test server"""
            return

        def do_POST(self):
            """Send incomplete completion arguments before releasing the final fragment"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            rig.requests.append(payload)
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()
            fragments = [json.dumps(obj={"text": prefix})[:-2], '\\n\\nLATE_FINISH_TEXT"}']

            for index, fragment in enumerate(fragments):
                delta = {"tool_calls": [{"index": 0, "id": "completion", "type": "function", "function": {"name": "finish", "arguments": fragment}}]}
                event = {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
                self.wfile.write(f"data: {json.dumps(obj=event)}\n\n".encode())
                self.wfile.flush()

                if index == 0:
                    assert release.wait(timeout=20)

            self.wfile.write(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\ndata: [DONE]\n\n')
            self.wfile.flush()
            ended.set()

    rig.server.RequestHandlerClass = Handler
    rig.start()

    try:
        rig.send(text="provide a completion")
        rig.until(predicate=lambda: b"EARLY_FINISH_TEXT" in rig.output, timeout=15)
        assert b"EARLY_FINISH_TEXT" in rig.output, "Early completion was not displayed"
        assert not ended.is_set()
        assert b"LATE_FINISH_TEXT" not in rig.output
        fcntl.ioctl(rig.master, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 40, 0, 0))
        os.kill(rig.process.pid, signal.SIGWINCH)
        release.set()
        rig.until(predicate=lambda: b"LATE_FINISH_TEXT" in rig.output, timeout=10)
        rig.send(text="/new")

        def completion_saved():
            """Check that the final answer is persisted once rather than as a prefix"""
            for history in (rig.home / "sessions").glob("*/history.json"):
                messages = json.loads(s=history.read_text())["messages"]
                final = [message for message in messages if message.get("role") == "assistant" and message.get("content") == f"{prefix}\n\nLATE_FINISH_TEXT"]

                if final:
                    assert len(final) == 1
                    return True

            return False

        assert completion_saved() or rig.until(predicate=completion_saved, timeout=10), "Final completion was not persisted"
        begin = b"\x1b[?2026h"
        end = b"\x1b[?2026l"
        rig.until(
            predicate=lambda: rig.output.find(end, rig.output.index(b"LATE_FINISH_TEXT")) >= 0,
            timeout=10,
        )
        captured = bytes(rig.output)
        early = captured.index(b"EARLY_FINISH_TEXT")
        late = captured.index(b"LATE_FINISH_TEXT")

        for position in (early, late):
            assert captured.rfind(begin, 0, position) > captured.rfind(end, 0, position)
            assert captured.find(end, position) > position

        assert len(rig.requests) == 1
        assert b"Window too small" not in rig.output
        assert b"Unhandled exception" not in rig.output
    finally:
        release.set()
        rig.close()
