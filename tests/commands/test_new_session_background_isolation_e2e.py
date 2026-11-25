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


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux PTY")
def test_new_chat_while_subagent_active_cannot_inherit_completion(tmp_path):
    """Keep a detached background result out of the new session request."""
    old_worker_release = threading.Event()
    old_worker_started = threading.Event()
    requests = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            """Serve scripted parent and delayed worker model responses."""
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload.get("messages", [])
            user_text = "\n".join(
                str(m.get("content", "")) for m in messages if m.get("role") == "user"
            )
            tool_messages = [m for m in messages if m.get("role") == "tool"]
            if "OLD_WORKER_87" in user_text:
                label, delta, finish = (
                    "old_worker",
                    {"role": "assistant", "content": "FINDINGS\nOLD_RESULT_SHOULD_NOT_TRANSFER_87\nIMPORTS\nnone"},
                    "stop",
                )
                old_worker_started.set()
                old_worker_release.wait(12)
            elif "NEW_SESSION_87" in user_text:
                label, delta, finish = (
                    "new_chat",
                    {"role": "assistant", "content": "NEW_SESSION_CLEAN_87"},
                    "stop",
                )
            elif any("Started subagent run" in str(m.get("content", "")) for m in tool_messages):
                label, delta, finish = (
                    "old_wait",
                    {"role": "assistant", "tool_calls": [{"index": 0, "id": "old_finish_87", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": "OLD_PARENT_WAIT_87"})}}]},
                    "tool_calls",
                )
            elif "START_OLD_BG_87" in user_text and not tool_messages:
                label, delta, finish = (
                    "old_parent",
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "old_delegate_87",
                                "type": "function",
                                "function": {
                                    "name": "subagent",
                                    "arguments": json.dumps(
                                        {"label": "old-worker", "prompt": "OLD_WORKER_87", "role": "scout", "model": "default", "provider": "default"}
                                    ),
                                },
                            },
                        ],
                    },
                    "tool_calls",
                )
            else:
                label, delta, finish = (
                    "unexpected",
                    {"role": "assistant", "content": "UNEXPECTED_RESPONSE_87"},
                    "stop",
                )
            with lock:
                requests.append((label, payload))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for chunk in (
                    {
                        "id": "t",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    },
                    {
                        "id": "t",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                    },
                ):
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass  # Expected when /new cancels the old worker's HTTP stream.

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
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
                "background_autoresume": True,
                "tool_permissions": {"*": "allow"},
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
    work = tmp_path / "work"
    work.mkdir()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    env = dict(
        os.environ,
        NECLI_HOME=str(home),
        NECLI_LOG_DIR=str(tmp_path / "logs"),
        TERM="xterm-256color",
        PROMPT_TOOLKIT_NO_CPR="1",
        NECLI_DEBUG="1",
        NO_COLOR="1",
        COLUMNS="120",
        LINES="40",
    )
    root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), env.get("PYTHONPATH", "")))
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
    sent_old = sent_reset = sent_new = False
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.15)[0]:
                try:
                    output.extend(os.read(master, 100_000))
                except OSError:
                    break
            if not sent_old and not termios.tcgetattr(master)[3] & termios.ICANON:
                os.write(master, b"START_OLD_BG_87\r")
                sent_old = True
            if (
                sent_old
                and not sent_reset
                and b"OLD_PARENT_WAIT_87" in output
                and old_worker_started.is_set()
            ):
                os.write(master, b"/new\r")
                sent_reset = True

            if sent_reset and not sent_new and any(
                "|terminal.new_chat_complete|" in log.read_text(encoding="utf-8")
                for log in (tmp_path / "logs").glob("*/necli/infrastructure/debug.log")
            ):
                os.write(master, b"NEW_SESSION_87\r")
                sent_new = True
            if sent_new and b"NEW_SESSION_CLEAN_87" in output:
                break
            if process.poll() is not None:
                break
        with lock:
            labels = [label for label, _ in requests]
            fresh = [payload for label, payload in requests if label == "new_chat"]
        assert sent_old and sent_new, (labels, output.decode(errors="replace")[-3000:])
        assert b"NEW_SESSION_CLEAN_87" in output, (labels, output.decode(errors="replace")[-4000:])
        assert len(fresh) == 1, labels
        assert "OLD_RESULT_SHOULD_NOT_TRANSFER_87" not in json.dumps(fresh[0])
        old_worker_release.set()
        time.sleep(0.35)
        with lock:
            assert "unexpected" not in [label for label, _ in requests], requests
    finally:
        old_worker_release.set()
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=5)
        os.close(master)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
