from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.slow


@pytest.fixture
def mock_chat_api():
    calls = []
    chosen = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(payload)
            answer = "END_TO_END_OK"
            tool_completed = any(
                message.get("role") == "tool" for message in payload.get("messages", [])
            )
            delta = {"role": "assistant"}
            if tool_completed:
                delta["tool_calls"] = [{"index": 0, "id": "finish_test", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"text": answer})}}]
                finish_reason = "tool_calls"
            else:
                name, arguments = chosen["tool"]
                delta["tool_calls"] = [
                    {
                        "index": 0,
                        "id": "call_test_1",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ]
                finish_reason = "tool_calls"

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for obj in (
                {
                    "id": "test",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                },
                {
                    "id": "test",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                },
            ):
                self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", chosen, calls
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def _real_command(*, api, chosen, calls, tmp_path, tool, args):
    chosen["tool"] = tool, args
    calls.clear()
    work = tmp_path / "workspace"
    work.mkdir(exist_ok=True)
    env = os.environ.copy()
    env["NECLI_HOME"] = str(tmp_path / "home")
    env["NECLI_LOG_DIR"] = str(tmp_path / "logs")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "necli",
            "run",
            "integration test",
            "--model",
            "mock",
            "--base-url",
            api,
            "--key",
            "test-key",
            "--workdir",
            str(work),
            "--allow-all",
            "--full-json",
            "--timeout",
            "15",
        ],
        input="",
        text=True,
        capture_output=True,
        timeout=25,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["text"] == "END_TO_END_OK"
    assert report["stats"]["tool_calls"] == 1
    assert len(calls) == 2
    assert any(m.get("role") == "tool" for m in calls[1]["messages"])
    return report["tools"][0], work


def test_headless_read_and_grep_tool_execution(mock_chat_api, tmp_path):
    api, chosen, calls = mock_chat_api
    work = tmp_path / "workspace"
    work.mkdir()
    (work / "sample.txt").write_text("first line\nneedle value\n", encoding="utf-8")
    tool, _ = _real_command(
        api=api,
        chosen=chosen,
        calls=calls,
        tmp_path=tmp_path,
        tool="read",
        args={"path": "sample.txt"},
    )
    assert tool["status"] == "ok"
    assert "needle value" in tool["output"]
    tool, _ = _real_command(
        api=api,
        chosen=chosen,
        calls=calls,
        tmp_path=tmp_path,
        tool="grep",
        args={"pattern": "needle", "path": "sample.txt"},
    )
    assert tool["status"] == "ok"
    assert "needle" in tool["output"]


def test_headless_shell_and_file_edit_tool_execution(mock_chat_api, tmp_path):
    api, chosen, calls = mock_chat_api
    tool, work = _real_command(
        api=api,
        chosen=chosen,
        calls=calls,
        tmp_path=tmp_path,
        tool="shell",
        args={"command": "printf 'SHELL_OK\\n'"},
    )
    assert tool["status"] == "ok"
    assert "SHELL_OK" in tool["output"]
    tool, _ = _real_command(
        api=api,
        chosen=chosen,
        calls=calls,
        tmp_path=tmp_path,
        tool="create_file",
        args={"path": "new.txt", "content": "before\n"},
    )
    assert tool["status"] == "ok", tool
    assert (work / "new.txt").read_text() == "before\n"
    tool, _ = _real_command(
        api=api,
        chosen=chosen,
        calls=calls,
        tmp_path=tmp_path,
        tool="patch_file",
        args={"path": "new.txt", "patches": [{"find": "before", "replace": "after"}]},
    )
    assert tool["status"] == "ok", tool
    assert (work / "new.txt").read_text() == "after\n"
