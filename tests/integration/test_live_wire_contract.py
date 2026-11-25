from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.mark.parametrize("base_suffix", ["/v1", "/v1/chat/completions"])
def test_headless_ephemeral_provider_sends_auth_and_normalized_endpoint(tmp_path, base_suffix):
    received = []
    fake_key = "test-only-secret-91-not-a-real-key"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            events = [
                {
                    "id": "wire-91",
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "tool_calls": [{
                                "index": 0,
                                "id": "finish-wire",
                                "type": "function",
                                "function": {"name": "finish", "arguments": json.dumps(obj={"text": "WIRE_OK_91"})},
                            }]},
                            "finish_reason": "tool_calls",
                        }
                    ],
                }
            ]
            for event in events:
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        home = tmp_path / "home"
        env = {
            **os.environ,
            "NECLI_HOME": str(home),
            "NECLI_LOG_DIR": str(tmp_path / "logs"),
            "NECLI_API_KEY": fake_key,
        }
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "necli",
                "run",
                "Reply WIRE_OK_91",
                "--model",
                "agnes-2.5-flash",
                "--base-url",
                f"http://127.0.0.1:{server.server_port}{base_suffix}",
                "--workdir",
                str(workspace),
                "--full-json",
                "--timeout",
                "12",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=23,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        report = json.loads(proc.stdout)
        assert report["text"] == "WIRE_OK_91", report
        assert len(received) == 1, received
        path, auth, body = received[0]
        assert path == "/v1/chat/completions", path
        assert auth == f"Bearer {fake_key}", "Ephemeral provider lost the Authorization header"
        assert body["model"] == "agnes-2.5-flash"
        assert body["stream"] is True
        assert isinstance(body["messages"], list)
        assert fake_key not in proc.stdout + proc.stderr
        for root in (home, tmp_path / "logs"):
            for file in root.rglob("*"):
                if file.is_file():
                    assert fake_key.encode() not in file.read_bytes(), (
                        f"Credential persisted in {file}"
                    )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(
    ("error_event", "recovers"),
    [
        (b'event: error\ndata: {"message":"bad request 91","status":422}\n\n', False),
        (b'event: error\ndata: {"message":"upstream stream failed"}\n\n', True),
        (b'data: {"error":{"message":"upstream stream failed"}}\n\n', True),
    ],
)
def test_headless_classifies_sse_error_events(tmp_path, error_event, recovers):
    """Retry upstream failures through the real process while preserving permanent errors"""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            """Disable request logging for the local fixture server"""

        def do_POST(self):
            """Return an SSE failure followed by a successful response when retryable"""
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()

            if recovers and len(received) > 1:
                event = {"choices": [{
                    "index": 0,
                    "delta": {"tool_calls": [{
                        "index": 0,
                        "id": "finish-upstream",
                        "type": "function",
                        "function": {"name": "finish", "arguments": json.dumps(obj={"text": "UPSTREAM_RECOVERED"})},
                    }]},
                    "finish_reason": "tool_calls",
                }]}
                self.wfile.write(f"data: {json.dumps(obj=event)}\n\ndata: [DONE]\n\n".encode())
            else:
                self.wfile.write(error_event)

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
            "NECLI_API_KEY": "fixture-91",
        }
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "necli",
                "run",
                "never execute any tool",
                "--model",
                "agnes-2.5-flash",
                "--base-url",
                f"http://127.0.0.1:{server.server_port}/v1",
                "--workdir",
                str(workspace),
                "--full-json",
                "--timeout",
                "10",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=18,
        )
        if recovers:
            assert proc.returncode == 0, proc.stdout + proc.stderr
            report = json.loads(s=proc.stdout)
            assert report["ok"] is True
            assert report["text"] == "UPSTREAM_RECOVERED"
            assert len(received) == 2
            assert received[0] == received[1]
        else:
            assert len(received) == 1, f"Nonretryable SSE error replayed: {len(received)}"
            assert proc.returncode != 0, proc.stdout + proc.stderr
            assert "bad request 91" in proc.stdout + proc.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_headless_two_requests_preserve_tool_call_and_tool_response(tmp_path):
    """Wire-level integration: streaming tool JSON, on-disk execution, then tool result."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            seen.append(
                (
                    self.headers.get("Authorization"),
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(seen) == 1:
                events = [
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call-91",
                                            "type": "function",
                                            "function": {
                                                "name": "create_file",
                                                "arguments": '{"path":"test91.txt",',
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": None,
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "function": {"arguments": '"content":"CREATED_91"}'},
                                        }
                                    ]
                                },
                                "finish_reason": None,
                            }
                        ]
                    },
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                ]
            else:
                events = [
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "tool_calls": [{"index": 0, "id": "finish-91", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": "TOOLS_OK_91"})}}]},
                                "finish_reason": "tool_calls",
                            }
                        ]
                    }
                ]
            for event in events:
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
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
            "NECLI_API_KEY": "fixture-91",
        }
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "necli",
                "run",
                "create a local file",
                "--model",
                "agnes-2.5-flash",
                "--base-url",
                f"http://127.0.0.1:{server.server_port}/v1",
                "--workdir",
                str(workspace),
                "--allow-all",
                "--full-json",
                "--timeout",
                "15",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=24,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert json.loads(proc.stdout)["text"] == "TOOLS_OK_91"
        assert (workspace / "test91.txt").read_text() == "CREATED_91"
        assert len(seen) == 2, seen
        assert all(auth == "Bearer fixture-91" for auth, _ in seen)
        _auth, request = seen[1]
        assert any(
            m.get("role") == "assistant" and m.get("tool_calls", [{}])[0].get("id") == "call-91"
            for m in request["messages"]
        )
        assert any(
            m.get("role") == "tool" and m.get("tool_call_id") == "call-91"
            for m in request["messages"]
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
