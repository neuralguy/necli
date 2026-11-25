import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from necli.application.prompts.context import FINISH_REQUIRED_CONTINUATION


@pytest.mark.parametrize("completion", ["chat", "text", "retained", "empty"])
def test_headless_completion_and_finish_recovery_over_http(tmp_path, completion):
    """Exercise explicit completion and invalid argument recovery in a real process"""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        """Serve scripted OpenAI-compatible completion events"""

        def log_message(self, format, *args):
            """Discard HTTP access output for the test server"""
            return None

        def do_POST(self):
            """Return one chat answer or require completion after a tool call"""
            body = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            delta = {"content": "Explicit final answer"}
            reason = "stop"

            if completion == "empty":
                delta = {"tool_calls": [{"index": 0, "id": "finish-empty", "type": "function", "function": {"name": "finish", "arguments": "{}"}}]}
                reason = "tool_calls"
            elif completion == "chat" and len(requests) == 2:
                delta = {"tool_calls": [{"index": 0, "id": "finish-chat", "type": "function", "function": {"name": "finish", "arguments": "{}"}}]}
                reason = "tool_calls"
            elif completion != "chat" and len(requests) != 2:
                args = {"text": []}

                if len(requests) > 2:
                    if completion == "retained":
                        args = {}
                    else:
                        args = {"text": "Explicit final answer"}

                delta = {"tool_calls": [{"index": 0, "id": f"finish-{len(requests)}", "type": "function", "function": {"name": "finish", "arguments": json.dumps(obj=args)}}]}
                reason = "tool_calls"

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            event = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            self.wfile.write(f"data: {json.dumps(obj=event)}\n\ndata: [DONE]\n\n".encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        process = subprocess.run(args=[sys.executable, "-m", "necli", "run", "Complete explicitly", "--model", "test-model", "--base-url", f"http://127.0.0.1:{server.server_port}/v1", "--workdir", str(tmp_path), "--full-json", "--timeout", "15"], env={**os.environ, "NECLI_HOME": str(tmp_path / "home"), "NECLI_LOG_DIR": str(tmp_path / "logs"), "NECLI_API_KEY": "test-only"}, capture_output=True, text=True, timeout=25)
        assert process.returncode == 0, process.stdout + process.stderr
        finish = next(tool["function"] for tool in requests[0]["tools"] if tool["function"]["name"] == "finish")
        assert finish["strict"] is False
        assert finish["parameters"]["required"] == []
        assert finish["parameters"]["properties"]["text"]["type"] == "string"

        if completion == "empty":
            assert json.loads(s=process.stdout)["text"] == ""
            assert len(requests) == 1
            return

        assert json.loads(s=process.stdout)["text"] == "Explicit final answer"

        if completion == "chat":
            assert len(requests) == 2
            assert any(message["role"] == "user" and message["content"] == FINISH_REQUIRED_CONTINUATION for message in requests[1]["messages"])
            return

        assert len(requests) == 3
        assert any(message["role"] == "user" and message["content"] == FINISH_REQUIRED_CONTINUATION for message in requests[2]["messages"])
        assert [message["content"] for message in requests[2]["messages"] if message["role"] == "assistant" and message["content"] == "Explicit final answer"] == ["Explicit final answer"]
        assert any(message["role"] == "tool" and message["tool_call_id"] == "finish-1" for message in requests[2]["messages"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
