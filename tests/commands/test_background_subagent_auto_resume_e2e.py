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


@pytest.mark.skipif(sys.platform != "linux", reason="PTY test requires Linux")
@pytest.mark.parametrize(
    argnames="worker_role,stall_after_verdict,queued_message",
    argvalues=[
        ("scout", False, False), ("implement", False, False),
        ("verify", False, False), ("verify", True, False), ("scout", False, True),
    ],
)
def test_interactive_parent_resumes_with_background_worker_result(
    tmp_path, worker_role, stall_after_verdict, queued_message,
):
    """Resume the interactive parent after explicitly requested worker completion"""
    lock = threading.Lock()
    requests: list[tuple[str, dict]] = []
    done = threading.Event()
    parent_started = threading.Event()
    release_parent = threading.Event()
    worker_started = threading.Event()
    release_worker = threading.Event()
    queued_done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            """Return worker results and capture the resumed parent request."""
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload.get("messages", [])
            user = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
            tool_messages = [m for m in messages if m.get("role") == "tool"]
            if "BACKGROUND_WORKER_ALPHA_87" in user and "ROLE: VERIFY" in messages[0]["content"]:
                label = "worker_verify"
                finish = "stop"
                delta = {"role": "assistant", "content": "CHECKED\nALPHA_FINISHED_87 pwd succeeded\nGOAL\n[1.1] worker completes - PASS\nOUTSTANDING\nnone"}

                if messages[-1].get("role") == "user":
                    finish = "tool_calls"
                    delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": "verify_pwd", "type": "function", "function": {"name": "shell", "arguments": json.dumps({"command": "pwd"})}}]}

            elif "BACKGROUND_WORKER_ALPHA_87" in user and "ROLE: IMPLEMENT" in messages[0]["content"]:
                label, delta, finish = (
                    "worker_implement",
                    {"role": "assistant", "content": "IMPLEMENTATION\nALPHA_FINISHED_87\nCHANGED\nnone\nVERIFICATION\nimplementation check"},
                    "stop",
                )
            elif "BACKGROUND_WORKER_ALPHA_87" in user:
                if queued_message:
                    worker_started.set()
                    assert release_worker.wait(timeout=10)

                label, delta, finish = (
                    "worker_alpha",
                    {"role": "assistant", "content": "FINDINGS\nALPHA_FINISHED_87\nCODE\nIMPORTS\nnone"},
                    "stop",
                )

            elif "START_BACKGROUND_87" in user and not tool_messages:
                if queued_message:
                    parent_started.set()
                    assert release_parent.wait(timeout=10)

                label, delta, finish = (
                    "parent_start", {"role": "assistant", "tool_calls": [{
                        "index": 0, "id": "run_alpha_87", "type": "function",
                        "function": {"name": "subagent", "arguments": json.dumps({
                            "label": "worker-alpha", "prompt": "BACKGROUND_WORKER_ALPHA_87",
                            "role": worker_role, "acceptance": ["worker completes"],
                            "model": "default", "provider": "default",
                        })},
                    }]}, "tool_calls",
                )
            elif "QUEUED_INPUT_87" in user:
                label, delta, finish = (
                    "parent_queued",
                    {"role": "assistant", "tool_calls": [{
                        "index": 0, "id": "finish_queued", "type": "function",
                        "function": {"name": "finish", "arguments": json.dumps(
                            {"text": "QUEUED_DELIVERED_87"},
                        )},
                    }]},
                    "tool_calls",
                )
                queued_done.set()
            else:
                # Background completion results must survive as a separate,
                # automatically triggered parent model request after the worker completes.
                delivered = json.dumps(messages)
                if "ALPHA_FINISHED_87" in delivered:
                    label, delta, finish = (
                        "parent_resume_alpha",
                        {"role": "assistant", "tool_calls": [{"index": 0, "id": "finish_background", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": "BACKGROUND_AUTOCONTINUE_87"})}}]},
                        "tool_calls",
                    )
                    done.set()
                else:
                    label, delta, finish = (
                        "parent_unexpected",
                        {"role": "assistant", "content": "NO_BACKGROUND_RESULT"},
                        "stop",
                    )
            with lock:
                requests.append((label, payload))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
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
            if stall_after_verdict and label == "worker_verify" and finish == "stop":
                self.wfile.flush()
                done.wait(timeout=30)
                return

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
    workdir = tmp_path / "work"
    workdir.mkdir()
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
    root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), env.get("PYTHONPATH", "")))
    process = subprocess.Popen(
        [sys.executable, "-m", "necli", "cli", "--api", "mock", "--workdir", str(workdir)],
        cwd=workdir,
        env=env,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        start_new_session=True,
    )
    os.close(slave)
    output = bytearray()
    sent = False
    queued_sent = False
    worker_release_at = None

    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.15)[0]:
                try:
                    output.extend(os.read(master, 100_000))
                except OSError:
                    break
            if not sent and not termios.tcgetattr(master)[3] & termios.ICANON:
                os.write(master, b"START_BACKGROUND_87\r")
                sent = True
            if queued_message:
                if parent_started.is_set() and not queued_sent:
                    os.write(master, b"QUEUED_INPUT_87\r")
                    queued_sent = True

                history = home / "history"

                if queued_sent and history.exists():
                    if "QUEUED_INPUT_87" in history.read_text(encoding="utf-8"):
                        release_parent.set()

                if worker_started.is_set() and worker_release_at is None:
                    worker_release_at = time.monotonic() + 0.5

                if worker_release_at is not None and time.monotonic() >= worker_release_at:
                    release_worker.set()

                if queued_done.is_set():
                    break
            elif done.is_set() and b"BACKGROUND_AUTOCONTINUE_87" in output:
                break
            if process.poll() is not None:
                break
        with lock:
            labels = [label for label, _ in requests]
        assert sent, output.decode(errors="replace")[-2000:]
        assert b"BACKGROUND_AUTOCONTINUE_87" in output, (
            labels,
            output.decode(errors="replace")[-4000:],
        )
        if queued_message:
            assert queued_sent
            assert queued_done.is_set()
            assert labels == [
                "parent_start", "worker_alpha", "parent_resume_alpha", "parent_queued",
            ]
            resumed = next(payload for label, payload in requests if label == "parent_resume_alpha")
            assert all(
                "QUEUED_INPUT_87" not in str(message.get("content", ""))
                for message in resumed["messages"]
            )
        elif worker_role == "verify":
            assert labels == ["parent_start", "worker_verify", "worker_verify", "parent_resume_alpha"]
        elif worker_role == "implement":
            assert labels == ["parent_start", "worker_implement", "parent_resume_alpha"]
        else:
            assert labels == ["parent_start", "worker_alpha", "parent_resume_alpha"]

        assert "ALPHA_FINISHED_87" in json.dumps(
            next(payload for label, payload in requests if label == "parent_resume_alpha")
        )
    finally:
        done.set()
        release_parent.set()
        release_worker.set()
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=5)
        os.close(master)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
