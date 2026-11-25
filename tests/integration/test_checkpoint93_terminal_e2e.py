from __future__ import annotations

import pytest

fcntl = pytest.importorskip(modname="fcntl", reason="POSIX terminal required")
import json
import os
import pty
import re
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

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux PTY required")


def observed_working_seconds(*, data: bytearray) -> set[int]:
    """Read elapsed seconds from full working headers and partial terminal redraws"""
    output = bytes(data)
    headers = re.sub(rb"\x1b\[[0-9;]*m", b"", output).replace(b"\x1b[C", b" ")
    seconds = {int(value) for value in re.findall(rb"Working(?:\s+\([^)]*\))?\s+(\d+)s", headers)}

    if not seconds:
        return seconds

    for fragment in output.split(b"\x1b[4A\x1b[5C\x1b[0m")[1:]:
        value, separator, _ = fragment.partition(b"\x1b[0m\r")

        if separator and value.isdigit():
            seconds.add(int(value))

    return seconds


class TerminalRig:
    def __init__(self, tmp_path, responder):
        self.requests = []
        self.responder = responder
        rig = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                rig.requests.append(payload)
                message, calls = rig.responder(payload)
                if not payload.get("stream", False):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    response = {
                        "id": "cp93",
                        "object": "chat.completion",
                        "model": "mock",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": message or "",
                                    "tool_calls": [
                                        {
                                            "id": f"cp93_{len(rig.requests)}_{i}",
                                            "type": "function",
                                            "function": {
                                                "name": name,
                                                "arguments": json.dumps(args),
                                            },
                                        }
                                        for i, (name, args) in enumerate(calls)
                                    ],
                                },
                                "finish_reason": "tool_calls" if calls else "stop",
                            }
                        ],
                    }
                    self.wfile.write(json.dumps(response).encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                delta = {"role": "assistant"}
                if message is not None:
                    delta["content"] = message
                if calls:
                    delta["tool_calls"] = [
                        {
                            "index": index,
                            "id": f"cp93_{len(rig.requests)}_{index}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                        for index, (name, args) in enumerate(calls)
                    ]
                for event in (
                    {
                        "id": "cp93",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    },
                    {
                        "id": "cp93",
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "tool_calls" if calls else "stop",
                            }
                        ],
                    },
                ):
                    self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.work = tmp_path / "work"
        self.work.mkdir()
        (self.home / "config.json").write_text(
            json.dumps(
                {
                    "onboarded": True,
                    "active_api": "mock",
                    "active_api_model": "mock",
                    "model": "mock",
                    "tool_permissions": {"*": "allow"},
                    "update_check_enabled": False,
                    "user_prompt_enabled": False,
                    "notifications_enabled": False,
                    "mascot_enabled": True,
                }
            )
        )
        (self.home / "apis.json").write_text(
            json.dumps(
                {
                    "providers": [
                        {
                            "id": "mock",
                            "name": "Mock",
                            "type": "openai_compatible",
                            "base_url": f"http://127.0.0.1:{self.server.server_port}/v1",
                            "api_format": "openai",
                            "models": [{"id": "mock", "name": "mock"}],
                            "default_model": "mock",
                            "enabled": True,
                            "streaming": True,
                        }
                    ],
                    "keys": {"mock": ["fixture-only"]},
                }
            )
        )
        self.master = None
        self.process = None
        self.output = bytearray()

    def start(self, *, timeout=60, probe="/terminal_rig_readiness_probe"):
        """Start the CLI and confirm its input loop handles a local command"""
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        env = dict(
            os.environ,
            NECLI_HOME=str(self.home),
            NECLI_LOG_DIR=str(self.home / "logs"),
            NECLI_DEBUG="1",
            TERM="xterm-256color",
            PROMPT_TOOLKIT_NO_CPR="1",
            NO_COLOR="1",
            COLUMNS="120",
            LINES="40",
            GIT_AUTHOR_NAME="Necli Test",
            GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_NAME="Necli Test",
            GIT_COMMITTER_EMAIL="test@example.invalid",
        )
        root = Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = os.pathsep.join((str(root / "src"), env.get("PYTHONPATH", "")))
        self.process = subprocess.Popen(
            [sys.executable, "-m", "necli", "cli", "--api", "mock", "--workdir", str(self.work)],
            cwd=self.work,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        try:
            self.until(lambda: not termios.tcgetattr(self.master)[3] & termios.ICANON, timeout=timeout)
            self.send(text=probe)
            self.until(predicate=lambda: self.slash_invocations(command=probe) == 1, timeout=timeout)
        except BaseException:
            self.close()
            raise
        return self

    def send(self, text):
        os.write(self.master, text.encode() + b"\r")

    def slash_invocations(self, *, command: str) -> int:
        """Count dispatch events for the exact submitted command"""
        marker = f"|cli.slash.invoked|command={command} ;"
        return sum(
            line.count(marker)
            for log in (self.home / "logs").glob("*/necli/infrastructure/debug.log")
            for line in log.read_text(encoding="utf-8").splitlines()
        )

    def alternate_screen_ready(self, *, offset: int) -> bool:
        """Wait for the first alternate-screen frame and restoration of raw input"""
        output = self.output[offset:]
        entered = output.rfind(b"\x1b[?1049h")
        return (
            entered >= 0
            and b"\x1b[?2026l" in output[entered:]
            and not termios.tcgetattr(self.master)[3] & termios.ICANON
        )

    def return_to_input(self):
        """Return to the input loop using a bounded local-command handshake"""
        requests = len(self.requests)
        offset = len(self.output)
        alternate_screen = self.output.rfind(b"\x1b[?1049h") > self.output.rfind(b"\x1b[?1049l")
        os.write(self.master, b"\x03")

        if alternate_screen:
            self.until(predicate=lambda: b"\x1b[?1049l" in self.output[offset:])

        probe = "/terminal_rig_return_probe"
        invocations = self.slash_invocations(command=probe)
        next_probe = 0.0

        def main_input_accepts_commands():
            """Retry the local probe while the overlay hands input back to the shell"""
            nonlocal next_probe

            if self.slash_invocations(command=probe) > invocations:
                return True

            now = time.monotonic()

            if now >= next_probe and not termios.tcgetattr(self.master)[3] & termios.ICANON:
                self.send(text=probe)
                next_probe = now + 0.5

            return False

        self.until(predicate=main_input_accepts_commands, timeout=10)
        assert len(self.requests) == requests

    def until(self, predicate, timeout=12):
        limit = time.monotonic() + timeout
        while time.monotonic() < limit:
            if predicate():
                return True
            if self.process.poll() is not None:
                break
            if select.select([self.master], [], [], 0.08)[0]:
                try:
                    self.output.extend(os.read(self.master, 65536))
                except OSError:
                    break
        assert predicate(), self.output.decode(errors="replace")[-3500:]
        return True

    def close(self):
        """Stop the child process and release terminal and server resources"""
        if self.process is not None:
            if self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.communicate(timeout=5)
            self.process = None
        if self.master is not None:
            os.close(self.master)
            self.master = None
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=3)


def test_real_interactive_unknown_command_is_localized_and_not_model_request(tmp_path):
    rig = TerminalRig(tmp_path, lambda _: ("UNEXPECTED_MODEL_REQUEST", [])).start(probe="/no_such_cp93")
    try:
        rig.until(
            lambda: (
                b"Command /no_such_cp93 not found" in rig.output
                or "Команда /no_such_cp93 не найдена".encode() in rig.output
            )
        )
        assert not rig.requests, "unknown command should be handled locally"
    finally:
        rig.close()


def test_real_poke_tool_round_is_hidden_and_isolated(tmp_path):
    def respond(payload):
        if any(message.get("role") == "tool" for message in payload["messages"]):
            return ("[happy] POKE_TOOL_DONE", [])
        return ("", [("read", {"path": "private-poke-file.txt"})])

    rig = TerminalRig(tmp_path, respond)
    (rig.work / "private-poke-file.txt").write_text("POKE_PRIVATE_CONTENT")
    rig.start()
    try:
        rig.send("/poke inspect this")
        rig.until(lambda: b"POKE_TOOL_DONE" in rig.output, timeout=20)
        assert len(rig.requests) == 2
        first, second = rig.requests
        assert {tool["function"]["name"] for tool in first["tools"]} == {"read", "grep", "shell", "web_search", "web_fetch"}
        assert not second.get("tools")
        assert any("POKE_PRIVATE_CONTENT" in str(message.get("content")) for message in second["messages"] if message.get("role") == "tool")
        assert b"POKE_PRIVATE_CONTENT" not in rig.output
        assert b"private-poke-file.txt" not in rig.output
    finally:
        rig.close()


def test_real_interactive_poke_calls_active_provider(tmp_path):
    """Show an empty-input hint without a menu, then answer a side question"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("[happy] POKE_WIRE_93", [])).start()

    try:
        rig.send(text="/poke")
        rig.until(
            predicate=lambda: (
                b"Ask the pet something" in rig.output
                or "Спроси питомца что-нибудь".encode() in rig.output
            ),
        )
        assert not rig.requests
        rig.send(text="/poke hi-poke-93")
        rig.until(lambda: bool(rig.requests), timeout=15)
        assert any("hi-poke-93" in json.dumps(req) for req in rig.requests)
        rig.until(lambda: b"POKE_WIRE_93" in rig.output, timeout=15)
    finally:
        rig.close()


def test_real_interactive_denied_tool_is_visible_and_not_executed(tmp_path):
    """Persist a denied tool call after the model finishes the turn"""
    def responder(payload):
        """Request the denied tool, then finish after receiving its result"""
        if any(m.get("role") == "tool" for m in payload["messages"]):
            return "DENIAL_HANDLED_93", [("finish", {"text": "DENIAL_HANDLED_93"})]
        return "", [("create_file", {"path": "nope93.txt", "content": "SHOULD_NOT_EXIST_93"})]

    rig = TerminalRig(tmp_path, responder)
    config = json.loads((rig.home / "config.json").read_text())
    config["tool_permissions"] = {"create_file": "deny", "*": "allow"}
    (rig.home / "config.json").write_text(json.dumps(config))
    rig.start()
    try:
        rig.send("ask agent to create file")
        rig.until(lambda: b"DENIAL_HANDLED_93" in rig.output, timeout=17)
        rig.until(lambda: b"create_file" in rig.output, timeout=10)
        assert not (rig.work / "nope93.txt").exists()
        tool_messages = [m for m in rig.requests[-1]["messages"] if m.get("role") == "tool"]
        assert len(tool_messages) == 1, rig.requests[-1]["messages"]
        assert "permission denied" in tool_messages[0]["content"].lower(), tool_messages
        assert "create_file" in rig.output.decode(errors="replace")
        # The transcript must include the rejected tool, not just the model's answer.
        rig.send("/new")

        def persisted_denial():
            """Find the denied tool result in a saved session"""
            return any(
                b"permission denied" in history.read_bytes().lower()
                for history in (rig.home / "sessions").glob("*/history.json")
            )

        rig.until(persisted_denial, timeout=10)
    finally:
        rig.close()



def test_working_ticks_before_first_model_token(tmp_path):
    model_requested = threading.Event()
    allow_response = threading.Event()

    def responder(_payload):
        model_requested.set()
        allow_response.wait(15)
        return "DELAYED_93", []

    rig = TerminalRig(tmp_path, responder).start()
    try:
        rig.send("wait for slow model")
        rig.until(model_requested.is_set, timeout=15)
        # The terminal should update its working timer while the HTTP handler
        # holds back every model token, not only when a token arrives.
        rig.until(predicate=lambda: any(second >= 1 for second in observed_working_seconds(data=rig.output)), timeout=10)
        allow_response.set()
        rig.until(lambda: b"DELAYED_93" in rig.output, timeout=10)
    finally:
        allow_response.set()
        rig.close()
