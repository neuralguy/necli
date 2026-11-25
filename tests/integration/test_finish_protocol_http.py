import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.mark.parametrize("chat", [False, True])
def test_headless_completion_and_finish_recovery_over_http(tmp_path, chat):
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
            delta = {"content": "This must not finish"}
            reason = "stop"

            if not chat and len(requests) != 2:
                args = {}

                if len(requests) > 2:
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
        if chat:
            assert json.loads(s=process.stdout)["text"] == "This must not finish"
            assert len(requests) == 1
            return

        assert json.loads(s=process.stdout)["text"] == "Explicit final answer"
        assert len(requests) == 3
        assert any(tool["function"]["name"] == "finish" for tool in requests[0]["tools"])
        assert any(message["role"] == "user" and "finish" in message["content"] for message in requests[2]["messages"])
        assert any(message["role"] == "tool" and message["tool_call_id"] == "finish-1" for message in requests[2]["messages"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
