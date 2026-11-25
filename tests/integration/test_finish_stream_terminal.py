import json
import sys
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
def test_real_interactive_finish_text_streams_before_json_closes(tmp_path):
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
            fragments = ['{"text":"EARLY_FINISH_TEXT', '\\n\\nLATE_FINISH_TEXT"}']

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
        assert not release.is_set()
        assert not ended.is_set()
        assert b"LATE_FINISH_TEXT" not in rig.output
        release.set()
        rig.until(predicate=lambda: b"LATE_FINISH_TEXT" in rig.output, timeout=10)
        rig.send(text="/new")

        def completion_saved():
            """Check that the final answer is persisted once rather than as a prefix"""
            for history in (rig.home / "sessions").glob("*/history.json"):
                messages = json.loads(s=history.read_text())["messages"]
                final = [message for message in messages if message.get("role") == "assistant" and message.get("content") == "EARLY_FINISH_TEXT\n\nLATE_FINISH_TEXT"]

                if final:
                    assert len(final) == 1
                    return True

            return False

        assert completion_saved() or rig.until(predicate=completion_saved, timeout=10), "Final completion was not persisted"
        assert len(rig.requests) == 1
    finally:
        release.set()
        rig.close()
