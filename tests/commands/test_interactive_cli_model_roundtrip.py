from __future__ import annotations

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


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pseudoterminal integration")
def test_real_interactive_message_reaches_model_and_renders(tmp_path):
    """Send a real terminal message and capture the model request and answer."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [
                {
                    "id": "t",
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "INTERACTIVE_E2E_OK"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "t",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                },
            ]
            for chunk in chunks:
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps(
            {
                "onboarded": True,
                "active_api": "mock",
                "active_api_model": "mock",
                "model": "mock",
                "update_check_enabled": False,
                "user_prompt_enabled": False,
                "notifications_enabled": False,
            }
        )
    )
    (home / "apis.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "mock",
                        "name": "Mock",
                        "type": "openai_compatible",
                        "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                        "api_format": "openai",
                        "models": [{"id": "mock", "name": "mock"}],
                        "default_model": "mock",
                        "enabled": True,
                        "streaming": True,
                    }
                ],
                "keys": {"mock": ["test-key"]},
            }
        )
    )
    work = tmp_path / "workspace"
    work.mkdir()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    env = dict(
        os.environ,
        NECLI_HOME=str(home),
        NECLI_LOG_DIR=str(tmp_path / "logs"),
        TERM="xterm-256color",
        PROMPT_TOOLKIT_NO_CPR="1",
        NO_COLOR="1",
        COLUMNS="120",
        LINES="40",
    )
    project = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join((str(project / "src"), env.get("PYTHONPATH", "")))
    process = subprocess.Popen(
        [sys.executable, "-m", "necli", "cli", "--api", "mock", "--workdir", str(work)],
        cwd=work,
        env=env,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        start_new_session=True,
    )
    os.close(slave)
    output = bytearray()
    sent = False
    sent_unknown = False
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    output.extend(os.read(master, 100_000))
                except OSError:
                    break
            if not sent_unknown and not termios.tcgetattr(master)[3] & termios.ICANON:
                os.write(master, b"/nonexistent\r")
                sent_unknown = True
            if sent_unknown and not sent and b"Command /nonexistent not found" in output and not termios.tcgetattr(master)[3] & termios.ICANON:
                os.write(master, b"integration message\r")
                sent = True
            if b"INTERACTIVE_E2E_OK" in output:
                break
            if process.poll() is not None:
                break
        assert sent_unknown, output.decode(errors="replace")[-2000:]
        assert sent, output.decode(errors="replace")[-2000:]
        assert b"INTERACTIVE_E2E_OK" in output, output.decode(errors="replace")[-2000:]
        assert any(
            message.get("role") == "user" and "integration message" in str(message.get("content"))
            for request in requests
            for message in request.get("messages", [])
        )
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=4)
        os.close(master)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=4)
