from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def test_headless_cli_retries_after_empty_sse_response(tmp_path):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(requests) == 1:
                return  # A gateway silently dropped a successful HTTP connection.
            response = {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [{
                                "index": 0,
                                "id": "finish-retry",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps(obj={"text": "RETRY_SUCCEEDED_88"})},
                            }],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
            self.wfile.write(("data: " + json.dumps(response) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        workdir = tmp_path / "work"
        workdir.mkdir()
        env = dict(
            os.environ, NECLI_HOME=str(tmp_path / "home"), NECLI_LOG_DIR=str(tmp_path / "logs")
        )
        cmd = [
            sys.executable,
            "-m",
            "necli",
            "run",
            "test recovery",
            "--model",
            "mock",
            "--base-url",
            f"http://127.0.0.1:{server.server_port}/v1",
            "--key",
            "test-key",
            "--workdir",
            str(workdir),
            "--allow-all",
            "--full-json",
            "--timeout",
            "15",
        ]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=25)
        assert run.returncode == 0, (run.stdout, run.stderr)
        result = json.loads(run.stdout)
        assert result["ok"] and result["text"] == "RETRY_SUCCEEDED_88", result
        assert len(requests) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
