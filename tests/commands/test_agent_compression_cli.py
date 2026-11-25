import pytest

fcntl = pytest.importorskip(modname="fcntl", reason="POSIX terminal required")
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@pytest.mark.skipif(condition=sys.platform != "linux", reason="Linux pseudoterminal integration")
def test_interactive_agent_compresses_and_continues(tmp_path):
    """Exercise interactive compression and continuation through a mock provider"""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            """Suppress HTTP server request logging"""
            pass

        def do_POST(self):
            """Return compression or agent responses for the incoming request"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            tool_names = [tool["function"]["name"] for tool in payload.get("tools", [])]
            reason = "stop"

            if "compress_history" not in tool_names:
                message = {"role": "assistant", "content": "COMPRESSION_SUMMARY_MARKER"}
            elif any(message.get("tool_call_id") == "compress-1" for message in payload["messages"]):
                message = {"role": "assistant", "tool_calls": [{"index": 0, "id": "finish-1", "type": "function", "function": {"name": "finish", "arguments": json.dumps(obj={"text": "CONTINUED_AFTER_COMPRESSION"})}}]}
                reason = "tool_calls"
            elif any(message.get("tool_call_id") == "plan-1" for message in payload["messages"]):
                message = {"role": "assistant", "tool_calls": [{"index": 0, "id": "compress-1", "type": "function", "function": {"name": "compress_history", "arguments": json.dumps(obj={"text": "COMPRESSION_SUMMARY_MARKER"})}}]}
                reason = "tool_calls"
            else:
                args = {"action": "create", "goal": "Keep plan through compression", "steps": [
                    {"title": "Initial stage", "status": "done"},
                    {"title": "Compress context", "status": "in_progress"},
                    {"title": "Continue task", "status": "pending"},
                ]}
                message = {"role": "assistant", "tool_calls": [{"index": 0, "id": "plan-1", "type": "function", "function": {"name": "plan", "arguments": json.dumps(obj=args)}}]}
                reason = "tool_calls"

            self.send_response(code=200)

            if payload.get("stream"):
                self.send_header(keyword="Content-Type", value="text/event-stream")
                self.end_headers()

                for delta, finish_reason in [(message, None), ({}, reason)]:
                    chunk = {"id": "test", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
                    self.wfile.write(("data: " + json.dumps(obj=chunk) + "\n\n").encode())

                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self.send_header(keyword="Content-Type", value="application/json")
                self.end_headers()
                self.wfile.write(json.dumps(obj={"id": "test", "choices": [{"index": 0, "message": message, "finish_reason": reason}], "usage": {}}).encode())

            self.wfile.flush()

    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(data=json.dumps(obj={"onboarded": True, "active_api": "mock", "active_api_model": "mock", "model": "mock", "update_check_enabled": False, "user_prompt_enabled": False, "notifications_enabled": False, "helper_compress": False, "tool_permissions": {"plan": "allow"}}), encoding="utf-8")
    (home / "apis.json").write_text(data=json.dumps(obj={"providers": [{"id": "mock", "name": "Mock", "type": "openai_compatible", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_format": "openai", "models": [{"id": "mock", "name": "mock"}], "default_model": "mock", "enabled": True, "streaming": True}], "keys": {"mock": ["test-key"]}}), encoding="utf-8")
    work = tmp_path / "workspace"
    work.mkdir()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    env = dict(os.environ, NECLI_HOME=str(object=home), NECLI_LOG_DIR=str(object=tmp_path / "logs"), TERM="xterm-256color", NO_COLOR="1", COLUMNS="120", LINES="40")
    env["PYTHONPATH"] = os.pathsep.join((str(object=Path(__file__).resolve().parents[2] / "src"), env.get("PYTHONPATH", "")))
    process = subprocess.Popen(args=[sys.executable, "-m", "necli", "cli", "--api", "mock", "--workdir", str(object=work)], cwd=work, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    output = bytearray()
    sent = False

    try:
        deadline = time.monotonic() + 90

        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    output.extend(os.read(master, 100_000))
                except OSError:
                    break

            if not sent and not termios.tcgetattr(master)[3] & termios.ICANON:
                os.write(master, b"Compress history, then continue\r")
                sent = True

            if b"CONTINUED_AFTER_COMPRESSION" in output or process.poll() is not None:
                break

        assert sent, f"returncode={process.poll()} requests={len(requests)} output={output.decode(errors='replace')[-3000:]}"
        assert b"CONTINUED_AFTER_COMPRESSION" in output, output.decode(errors="replace")[-3000:]
        assert b"COMPRESSION_SUMMARY_MARKER" in output
        followup = next(payload for payload in requests if any(message.get("tool_call_id") == "compress-1" for message in payload["messages"]))
        expected = (
            "COMPRESSION_SUMMARY_MARKER\n\n[Active plan]\nGoal: Keep plan through compression\n"
            "1. [done] Initial stage\n2. [in_progress] Compress context\n3. [pending] Continue task"
        )
        from necli.application.prompts.runtime_events import format_runtime_event
        assert any(message.get("content") == format_runtime_event("compressed_context", expected) for message in followup["messages"])
        assert len(requests) == 3
        assert all(any(tool["function"]["name"] == "compress_history" for tool in payload.get("tools", [])) for payload in requests)
        histories = list((home / "sessions").glob(pattern="*/history.json"))
        assert len(histories) == 1
        assert (histories[0].parent / ".plan.md").is_file()
        assert [message["tool_call_id"] for message in followup["messages"] if message.get("role") == "tool"] == ["compress-1"]
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)

        process.communicate(timeout=4)
        os.close(master)
        server.shutdown()
        server.server_close()
        thread.join(timeout=4)
