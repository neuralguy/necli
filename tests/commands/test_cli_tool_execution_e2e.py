from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def _real_command(*, api, chosen, calls, tmp_path, tool, args, mode="agent", sandbox=None):
    chosen["tool"] = tool, args
    calls.clear()
    work = tmp_path / "workspace"
    work.mkdir(exist_ok=True)
    env = os.environ.copy()
    env["NECLI_HOME"] = str(tmp_path / "home")
    env["NECLI_LOG_DIR"] = str(tmp_path / "logs")

    if sandbox is not None:
        data = Path(env["NECLI_HOME"])
        data.mkdir(exist_ok=True)
        (data / "config.json").write_text(json.dumps({"sandbox": sandbox}), encoding="utf-8")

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
            "--mode",
            mode,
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


@pytest.mark.parametrize("mode, expected", [("all", "ok"), ("workspace", "error"), ("custom", "ok")])
def test_headless_sandbox_scopes_tool_access(mock_chat_api, tmp_path, mode, expected):
    """Apply the configured scope even when the command grants every permission"""
    api, chosen, calls = mock_chat_api
    outside = tmp_path / "outside"
    outside.mkdir()
    sandbox = {"mode": mode, "directories": [str(outside)]}
    target = outside / "sample.txt"
    result, _ = _real_command(
        api=api, chosen=chosen, calls=calls, tmp_path=tmp_path, tool="create_file",
        args={"path": "../outside/sample.txt", "content": "test contents"}, sandbox=sandbox,
    )
    assert result["status"] == expected

    if expected == "error":
        assert result["output"].startswith("[sandbox] Access outside allowed folders:")
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == "test contents"


def test_headless_restricted_shell_uses_bubblewrap_or_does_not_execute(mock_chat_api, tmp_path):
    """Run shell through the production supervisor and reject external reads and writes"""
    api, chosen, calls = mock_chat_api
    work = tmp_path / "workspace"
    work.mkdir()
    (work / "inside.txt").write_text("workspace data\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("external data\n", encoding="utf-8")
    probe = tmp_path / "unexpected.txt"
    command = (
        f"cat inside.txt || exit 1; if cat {shlex.quote(str(outside))}; then exit 2; fi; "
        f"if touch {shlex.quote(str(probe))}; then exit 3; fi"
    )
    result, _ = _real_command(
        api=api, chosen=chosen, calls=calls, tmp_path=tmp_path, tool="shell",
        args={"command": command}, sandbox={"mode": "workspace"},
    )
    assert not probe.exists()
    assert "external data" not in result["output"]

    if result["status"] == "ok":
        assert "workspace data" in result["output"]
    else:
        assert result["output"].startswith(("[sandbox] Restricted shell requires Linux with Bubblewrap", "[stderr] bwrap:"))
        assert "workspace data" not in result["output"]


def test_headless_swarm_runs_python_workflow(mock_chat_api, tmp_path):
    """Drive real CLI composition, permissions, child execution and the model tool result"""
    api, chosen, calls = mock_chat_api
    script = tmp_path / "workspace" / ".necli" / "workflow" / "demo.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        'from necli.workflow import Workflow\n'
        'async def run(workflow: Workflow):\n'
        '    async with workflow.phase(name="Demo"):\n'
        '        print("python ran")\n'
        '    return {"demo": True}\n',
        encoding="utf-8",
    )
    workflow, work = _real_command(api=api, chosen=chosen, calls=calls, tmp_path=tmp_path,
                                   tool="workflow", args={"workflow": ".necli/workflow/demo.py"}, mode="swarm")
    assert (workflow["name"], workflow["status"]) == ("workflow", "ok")
    tool_names = {tool["function"]["name"] for tool in calls[0]["tools"]}
    assert {"workflow", "create_file", "shell", "read"} <= tool_names
    assert "subagent" not in tool_names
    result = json.loads(workflow["output"])
    report = Path(result["report_path"])
    assert report.is_relative_to(tmp_path / "home" / "workflow")
    recorded = json.loads(report.read_text(encoding="utf-8"))
    assert (recorded["status"], recorded["project"], recorded["summary"]) == ("ok", str(work), {"demo": True})
    assert (report.parent / "stdout.log").read_text(encoding="utf-8") == "python ran\n"
    repeated, _ = _real_command(api=api, chosen=chosen, calls=calls, tmp_path=tmp_path,
                                tool="workflow", args={"workflow": result["workflow_id"]}, mode="swarm")
    repeated_result = json.loads(repeated["output"])
    assert repeated_result["workflow_id"] == result["workflow_id"]
    assert repeated_result["run_id"] != result["run_id"]
    assert (Path(repeated_result["report_path"]).parent / "stdout.log").read_text(encoding="utf-8") == "python ran\n"
    script.unlink()
    missing, _ = _real_command(api=api, chosen=chosen, calls=calls, tmp_path=tmp_path,
                               tool="workflow", args={"workflow": result["workflow_id"]}, mode="swarm")
    assert missing["status"] == "error"
    assert missing["output"] == f"Cannot read workflow source {script}: No such file or directory"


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
