from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def _sse_chunk(delta, finish=None):
    return {
        "id": "fixture-89",
        "object": "chat.completion.chunk",
        "choices": [
            {"index": 0, "delta": delta, "finish_reason": finish},
        ],
    }


@pytest.mark.parametrize("mode", ["fragments", "provider_error", "transient_error"])
def test_cli_streamed_tool_execution_and_error_retry(tmp_path, mode):
    payloads = []
    mutex = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with mutex:
                payloads.append(body)
                tool_results = [m for m in body.get("messages", []) if m.get("role") == "tool"]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if tool_results:
                assert len(tool_results) == 1
                assert "Created: out.txt" in str(tool_results[0]["content"])
                events = [
                    _sse_chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "finish_89", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": "AFTER_TOOL_89"})}}]}),
                    _sse_chunk({}, "tool_calls"),
                ]
            elif mode == "provider_error":
                events = [{"error": {"message": "request invalid", "code": 422}}]
            elif mode == "transient_error":
                if len(payloads) == 1:
                    events = [
                        {"error": {"message": "gateway temporarily unavailable", "code": 503}}
                    ]
                else:
                    events = [
                        _sse_chunk(delta={"role": "assistant", "tool_calls": [{
                            "index": 0,
                            "id": "finish_89",
                            "type": "function",
                            "function": {"name": "finish", "arguments": json.dumps(obj={"text": "RECOVERED_89"})},
                        }]}),
                        _sse_chunk(delta={}, finish="tool_calls"),
                    ]
            else:
                events = [
                    _sse_chunk(
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_89",
                                    "type": "function",
                                    "function": {
                                        "name": "create_file",
                                        "arguments": '{"path":"out.txt",',
                                    },
                                }
                            ],
                        }
                    ),
                    _sse_chunk(
                        {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '"content":"FRAGMENTED_'}}
                            ]
                        }
                    ),
                    _sse_chunk(
                        {"tool_calls": [{"index": 0, "function": {"arguments": 'OK_89"}'}}]}
                    ),
                    _sse_chunk({}, "tool_calls"),
                ]
            for obj in events:
                raw = ("data: " + json.dumps(obj) + "\n\n").encode()
                # Deliberately split the socket writes within the SSE frame.
                midpoint = max(1, len(raw) // 3)
                self.wfile.write(raw[:midpoint])
                self.wfile.write(raw[midpoint:])
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        env = {
            **os.environ,
            "NECLI_HOME": str(tmp_path / "home"),
            "NECLI_LOG_DIR": str(tmp_path / "logs"),
        }
        cmd = [
            sys.executable,
            "-m",
            "necli",
            "run",
            "Exercise streamed tool calls and errors",
            "--model",
            "mock",
            "--base-url",
            f"http://127.0.0.1:{server.server_port}/v1",
            "--key",
            "fixture",
            "--workdir",
            str(workspace),
            "--allow-all",
            "--full-json",
            "--timeout",
            "13",
        ]
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=24)
        if mode == "fragments":
            assert result.returncode == 0, result.stdout + result.stderr
            report = json.loads(result.stdout)
            assert report["ok"] and report["text"] == "AFTER_TOOL_89", report
            assert (workspace / "out.txt").read_text() == "FRAGMENTED_OK_89"
            assert len(payloads) == 2
            assert report["stats"]["tool_calls"] == 1
        elif mode == "provider_error":
            assert not (workspace / "out.txt").exists()
            assert len(payloads) == 1, "Permanent HTTP/SSE errors must not be retried"
            assert "request invalid" in result.stdout + result.stderr
        else:
            assert result.returncode == 0, result.stdout + result.stderr
            assert json.loads(result.stdout)["text"] == "RECOVERED_89"
            assert len(payloads) == 2
            assert not (workspace / "out.txt").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
