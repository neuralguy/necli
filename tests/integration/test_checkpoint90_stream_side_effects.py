from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


def _chunk(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _tool(path):
    return _chunk(
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call90",
                    "type": "function",
                    "function": {
                        "name": "create_file",
                        "arguments": json.dumps({"path": path, "content": "WRITTEN_90"}),
                    },
                }
            ],
        }
    )


@pytest.mark.parametrize("failure", ["sse503", "sse422", "clean_eof"])
def test_abandoned_stream_cannot_execute_native_write(tmp_path, failure):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(requests) == 1:
                events = [_tool("abandoned.txt")]
                if failure == "sse503":
                    events.append({"error": {"code": 503, "message": "temporary outage"}})
                elif failure == "sse422":
                    events.append({"error": {"code": 422, "message": "invalid request"}})
            else:
                events = [_chunk(delta={"role": "assistant", "tool_calls": [{
                    "index": 0,
                    "id": "finish-recovery",
                    "type": "function",
                    "function": {"name": "finish", "arguments": json.dumps(obj={"text": "RECOVERED_90"})},
                }]}, finish="tool_calls")]
            for event in events:
                self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
                self.wfile.flush()
                if len(requests) == 1:
                    time.sleep(0.17)  # permit speculative tasks to run before the failure
            if len(requests) != 1:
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
            "test checkpoint90",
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
            "14",
        ]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=26)
        assert not (workspace / "abandoned.txt").exists(), (
            "Side-effect from an abandoned provider response was committed!\n"
            + run.stdout
            + run.stderr
        )
        if failure == "sse422":
            assert len(requests) == 1, (len(requests), run.stdout, run.stderr)
            assert "invalid request" in run.stdout + run.stderr
        else:
            assert len(requests) >= 2, (len(requests), run.stdout, run.stderr)
            assert run.returncode == 0, run.stdout + run.stderr
            report = json.loads(run.stdout)
            assert report["text"] == "RECOVERED_90", report
            assert report["stats"]["tool_calls"] == 0, report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("interrupted", [False, True])
def test_confirmed_tool_executes_before_response_end(tmp_path, interrupted):
    """Run the actual CLI and observe a write before the provider finishes"""
    observed = threading.Event()

    def respond(body):
        """Complete the turn after the streamed tool results arrive"""
        return None, [("finish", {"text": "EARLY_DONE"})]

    rig = TerminalRig(tmp_path=tmp_path, responder=respond)
    workspace = rig.work
    requests = rig.requests
    original_handler = rig.server.RequestHandlerClass

    class Handler(original_handler):
        """Delay completion until the confirmed tool has changed the workspace"""

        def log_message(self, *_):
            """Keep fixture transport diagnostics out of the CLI output"""
            pass

        def do_POST(self):
            """Confirm the first call by beginning the next one"""
            if requests:
                super().do_POST()
                return

            body = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            if len(requests) == 1:
                events = [_tool("early.txt"), _chunk({"tool_calls": [{"index": 1, "id": "second", "type": "function", "function": {"name": "read", "arguments": '{"path":'}}]})]

                for event in events:
                    self.wfile.write(f"data: {json.dumps(obj=event)}\n\n".encode())
                    self.wfile.flush()

                deadline = time.monotonic() + 5

                while time.monotonic() < deadline:
                    if (workspace / "early.txt").exists():
                        observed.set()
                        break

                    time.sleep(0.02)

                if interrupted:
                    self.wfile.write(b'data: {"error":{"code":503,"message":"lost after confirmation"}}\n\n')
                else:
                    event = _chunk({"tool_calls": [{"index": 1, "function": {"arguments": '"early.txt"}'}}]}, "tool_calls")
                    self.wfile.write(f"data: {json.dumps(obj=event)}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")

            self.wfile.flush()

    rig.server.RequestHandlerClass = Handler

    try:
        rig.start(timeout=40)
        rig.send(text="test early streaming")
        rig.until(predicate=lambda: b"EARLY_DONE" in rig.output, timeout=15)
        assert observed.is_set(), rig.output.decode(errors="replace")
        assert len(requests) == 2
        assert (workspace / "early.txt").read_text() == "WRITTEN_90"
        tools = [message for message in requests[1]["messages"] if message.get("role") == "tool"]
        assert any(message.get("tool_call_id") == "call90" for message in tools)
    finally:
        rig.close()


def test_retried_tool_call_commits_only_confirmed_attempt(tmp_path):
    """An abandoned tool call and a new valid tool call must never merge."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if len(requests) == 1:
                events = [_tool("old_attempt.txt"), {"error": {"code": 503, "message": "retry"}}]
            elif len(requests) == 2:
                events = [_tool("new_attempt.txt"), _chunk({}, "tool_calls")]
            else:
                events = [_chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "finish90", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": "WRITTEN_ONCE_90"})}}]}, "tool_calls")]
            for evt in events:
                self.wfile.write(("data: " + json.dumps(evt) + "\n\n").encode())
                self.wfile.flush()
                if len(requests) == 1:
                    time.sleep(0.10)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        workspace = tmp_path / "work"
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
            "test checkpoint90 retry",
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
            "14",
        ]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=26)
        assert run.returncode == 0, run.stdout + run.stderr
        report = json.loads(run.stdout)
        assert report["text"] == "WRITTEN_ONCE_90", report
        assert report["stats"]["tool_calls"] == 1, report
        assert not (workspace / "old_attempt.txt").exists()
        assert (workspace / "new_attempt.txt").read_text() == "WRITTEN_90"
        assert len(requests) == 3
        tools = [message for message in requests[2]["messages"] if message.get("role") == "tool"]
        assert len(tools) == 1, tools
        assert "new_attempt.txt" in str(tools[0]["content"]), tools
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
