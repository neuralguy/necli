from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.slow


@pytest.mark.parametrize("route, expected_model", [
    ("main", "mock"), ("helper", "cheap"), ("profile", "profile"), ("explicit", "chosen"),
])
def test_cli_subagent_model_routing_and_result_delivery(tmp_path, route, expected_model):
    """Exercise default role routing and overrides through real CLI HTTP requests"""
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(payload)
            messages = payload.get("messages", [])
            user_text = " ".join(
                str(m.get("content", "")) for m in messages if m.get("role") == "user"
            )
            tool_result = next((m for m in messages if m.get("tool_call_id") == "delegate_1"), None)
            if tool_result is not None:
                assert "WORKER_E2E_OK" in str(tool_result["content"]), tool_result
                delta = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "parent_end", "type": "function",
                    "function": {"name": "finish", "arguments": json.dumps(obj={"text": "PARENT_E2E_OK"})},
                }]}
                finish = "tool_calls"
            elif "delegated task" in user_text:
                assert all(tool["function"]["name"] != "finish" for tool in payload["tools"])
                assert "returning an ordinary text response" in messages[0]["content"]
                delta = {"role": "assistant", "content": "FINDINGS\nWORKER_E2E_OK\nCODE\nIMPORTS\nnone"}
                finish = "stop"
            else:
                schema = next(tool["function"]["parameters"] for tool in payload["tools"]
                              if tool["function"]["name"] == "subagent")
                assert {"model", "provider"} <= set(schema["required"])
                assert "Use default" in schema["properties"]["model"]["description"]
                assert "Use default" in schema["properties"]["provider"]["description"]
                assert "Subagents: agent mode" in messages[0]["content"]
                delta = {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0, "id": "delegate_1", "type": "function",
                        "function": {"name": "subagent", "arguments": json.dumps({
                            "prompt": "delegated task", "role": "scout", "label": "probe",
                            "model": selection["model"], "provider": selection["provider"],
                        })},
                    }],
                }
                finish = "tool_calls"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for data in (
                {
                    "id": "test",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                },
                {
                    "id": "test",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                },
            ):
                self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    home = tmp_path / "home"
    home.mkdir()
    settings = {
        "onboarded": True, "active_api": "mock", "active_api_model": "mock", "model": "mock",
        "update_check_enabled": False, "user_prompt_enabled": False,
    }

    if route != "main":
        settings.update(helper_provider="workers", helper_model="cheap")

    (home / "config.json").write_text(data=json.dumps(obj=settings), encoding="utf-8")
    (home / "apis.json").write_text(data=json.dumps(obj={
        "providers": [
            {"id": "mock", "name": "Main", "type": "openai_compatible",
             "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_format": "openai",
             "models": [{"id": "mock", "name": "mock"}], "default_model": "mock",
             "enabled": True, "streaming": True},
            {"id": "workers", "name": "Workers", "type": "openai_compatible",
             "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_format": "openai",
             "models": [{"id": model, "name": model} for model in ("cheap", "profile", "chosen")],
             "default_model": "cheap", "enabled": True, "streaming": True},
        ], "keys": {"mock": ["test-key"], "workers": ["test-key"]},
    }), encoding="utf-8")
    selection = {"model": "default", "provider": "default"}

    if route in {"profile", "explicit"}:
        profile = home / "agents" / "scout"
        profile.mkdir(parents=True)
        (profile / "AGENT.md").write_text(
            data="---\nname: scout\ndescription: Test profile\nmodel: profile\n---\n\nScout profile instructions\n",
            encoding="utf-8",
        )

    if route == "explicit":
        selection = {"model": "chosen", "provider": "workers"}

    try:
        work = tmp_path / "work"
        work.mkdir()
        env = dict(
            os.environ, NECLI_HOME=str(tmp_path / "home"), NECLI_LOG_DIR=str(tmp_path / "logs")
        )
        cmd = [
            sys.executable,
            "-m",
            "necli",
            "run",
            "E2E DELEGATE",
            "--model",
            "mock",
            "--api",
            "mock",
            "--workdir",
            str(work),
            "--allow-all",
            "--full-json",
            "--timeout",
            "22",
        ]
        run = subprocess.run(cmd, input="", text=True, capture_output=True, timeout=32, env=env)
        assert run.returncode == 0, run.stderr + run.stdout
        report = json.loads(run.stdout)
        assert report["text"] == "PARENT_E2E_OK", report
        assert any(t["name"] == "subagent" and t["status"] == "ok" for t in report["tools"]), report
        assert len(received) == 3, received
        assert [payload["model"] for payload in received] == ["mock", expected_model, "mock"]
        assert expected_model in next(tool["output"] for tool in report["tools"] if tool["name"] == "subagent")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
