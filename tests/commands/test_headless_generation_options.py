from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner

from necli.interfaces.headless.command import run_command


@pytest.mark.parametrize("args", [["--effort", "invalid"], ["--max_tokens", "-1"], ["--max_tokens", "1.5"]])
def test_headless_rejects_invalid_generation_options(args):
    result = CliRunner().invoke(run_command, [*args, "hello"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--effort", "HIGH", "--max_tokens", "1234"], {"reasoning_effort": "high", "max_tokens": 1234}),
        (["--effort", "default", "--max_tokens", "0"], {}),
        ([], {"reasoning_effort": "low", "max_tokens": 321}),
    ],
)
def test_headless_generation_options_reach_http_without_persistence(tmp_path, args, expected):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            response = {"choices": [{
                "index": 0,
                "delta": {"role": "assistant", "tool_calls": [{
                    "index": 0,
                    "id": "finish-options",
                    "type": "function",
                    "function": {"name": "finish", "arguments": json.dumps(obj={"text": "OPTIONS_OK"})},
                }]},
                "finish_reason": "tool_calls",
            }]}
            self.wfile.write(("data: " + json.dumps(response) + "\n\ndata: [DONE]\n\n").encode())

    home = tmp_path / "home"
    home.mkdir()
    config = home / "config.json"
    original = json.dumps({"reasoning_effort": "low", "max_tokens": 321})
    config.write_text(original, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "necli", "run", "hello", "--model", "mock", "--base-url", f"http://127.0.0.1:{server.server_port}/v1", "--workdir", str(tmp_path), "--json", "--timeout", "15", *args],
            env=dict(os.environ, NECLI_HOME=str(home), NECLI_LOG_DIR=str(tmp_path / "logs")),
            capture_output=True, text=True, timeout=25,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert json.loads(result.stdout)["text"] == "OPTIONS_OK"
        assert len(requests) == 1
        assert {key: requests[0][key] for key in ("reasoning_effort", "max_tokens") if key in requests[0]} == expected
        assert config.read_text(encoding="utf-8") == original
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
