import json
import sys
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.mark.slow
@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux PTY required")
@pytest.mark.parametrize("previous_reasoning", ["", "FIRST_REASONING"])
def test_reasoning_after_new_user_message_is_visible_before_answer(tmp_path, previous_reasoning):
    """Show second-turn reasoning before the server releases any answer text"""
    release = threading.Event()
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("", []))

    class Handler(BaseHTTPRequestHandler):
        """Serve separate reasoning and answer events across consecutive turns"""

        def log_message(self, *_):
            """Disable HTTP access logging for the test server"""
            return

        def do_POST(self):
            """Hold the second answer until its reasoning is visible in the terminal"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            rig.requests.append(payload)
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()
            number = len(rig.requests)
            reasoning = previous_reasoning

            if number == 2:
                reasoning = "SECOND_REASONING"

            if reasoning:
                event = {"choices": [{"index": 0, "delta": {"reasoning_content": reasoning}, "finish_reason": None}]}
                self.wfile.write(f"data: {json.dumps(obj=event)}\n\n".encode())
                self.wfile.flush()

            if number == 2:
                assert release.wait(timeout=20)

            event = {"choices": [{"index": 0, "delta": {"content": f"ANSWER_{number}"}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(obj=event)}\n\n".encode())
            self.wfile.write(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
            self.wfile.flush()

    def saved_answers():
        """Read assistant replies from the process-owned session history"""
        answers = []

        for history in (rig.home / "sessions").glob(pattern="*/history.json"):
            messages = json.loads(s=history.read_text())["messages"]
            answers.extend(message["content"] for message in messages if message.get("role") == "assistant")

        return answers

    rig.server.RequestHandlerClass = Handler
    rig.start()

    try:
        rig.send(text="first question")
        rig.until(predicate=lambda: saved_answers() == ["ANSWER_1"], timeout=20)
        rig.send(text="second question")
        rig.until(predicate=lambda: b"SECOND_REASONING" in rig.output, timeout=15)
        assert not release.is_set()
        assert b"ANSWER_2" not in rig.output
        assert saved_answers() == ["ANSWER_1"]
        release.set()
        rig.until(predicate=lambda: saved_answers() == ["ANSWER_1", "ANSWER_2"], timeout=15)
        assert len(rig.requests) == 2
        assert all(request["stream"] for request in rig.requests)
    finally:
        release.set()
        rig.close()
