from __future__ import annotations

import fcntl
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

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux PTY")
def test_sessions_picker_restores_original_history_after_background_detach(tmp_path):
    old_worker_release = threading.Event()
    old_worker_started = threading.Event()
    requests = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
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
            elif "RESTORED_TEST_88" in user_text:
                label, delta, finish = (
                    "restored",
                    {"role": "assistant", "content": "RESTORED_OK_88"},
                    "stop",
                )
            elif "NEW_SESSION_87" in user_text:
                label, delta, finish = (
                    "new_chat",
                    {"role": "assistant", "content": "NEW_SESSION_CLEAN_87"},
                    "stop",
                )
            elif any("Started subagent run" in str(m.get("content", "")) for m in tool_messages):
                label, delta, finish = (
                    "old_wait",
                    {"role": "assistant", "content": "OLD_PARENT_WAIT_87"},
                    "stop",
                )
            elif "START_OLD_BG_87" in user_text and not tool_messages:
                label, delta, finish = (
                    "load_skill", {"role": "assistant", "tool_calls": [{
                        "index": 0, "id": "load_old_skill_87", "type": "function",
                        "function": {"name": "skill", "arguments": json.dumps({"name": "subagents"})},
                    }]}, "tool_calls",
                )
            elif (
                any(m.get("tool_call_id") == "load_old_skill_87" for m in tool_messages)
                and not any(m.get("tool_call_id") == "old_delegate_87" for m in tool_messages)
            ):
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
                                        {"label": "old-worker", "prompt": "OLD_WORKER_87", "role": "scout"}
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
    sent_old = sent_new = sent_menu = sent_reopen = False
    try:
        deadline = time.monotonic() + 48
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.15)[0]:
                try:
                    output.extend(os.read(master, 100_000))
                except OSError:
                    break
            if not sent_old and b"no sessions" in output.lower() and b"agent" in output:
                os.write(master, b"START_OLD_BG_87\r")
                sent_old = True
            if (
                sent_old
                and not sent_new
                and b"OLD_PARENT_WAIT_87" in output
                and old_worker_started.is_set()
            ):
                # Both submissions are serialized by the actual terminal queue.
                os.write(master, b"/new\r")
                time.sleep(0.25)
                os.write(master, b"NEW_SESSION_87\r")
                sent_new = True
            if sent_new and not sent_menu and b"NEW_SESSION_CLEAN_87" in output:
                os.write(master, b"/sessions\r")
                sent_menu = True
                menu_at = time.monotonic()
            if sent_menu and not sent_reopen and time.monotonic() - menu_at > 1.2:
                os.write(master, b"START_OLD_BG_87")
                time.sleep(0.6)
                os.write(master, b"\r")
                time.sleep(0.5)
                os.write(master, b"RESTORED_TEST_88\r")
                sent_reopen = True
            if sent_reopen and b"RESTORED_OK_88" in output:
                break
            if process.poll() is not None:
                break
        with lock:
            labels = [label for label, _ in requests]
            fresh = [payload for label, payload in requests if label == "new_chat"]
        assert sent_old and sent_new and sent_reopen, (
            labels,
            output.decode(errors="replace")[-3000:],
        )
        assert b"NEW_SESSION_CLEAN_87" in output, (labels, output.decode(errors="replace")[-4000:])
        assert len(fresh) == 1, labels
        restored = [payload for label, payload in requests if label == "restored"]
        assert b"RESTORED_OK_88" in output, (labels, output.decode(errors="replace")[-3500:])
        assert len(restored) == 1, labels
        assert "START_OLD_BG_87" in json.dumps(restored[0])
        assert "NEW_SESSION_87" not in json.dumps(restored[0])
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
