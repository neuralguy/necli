import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.mark.parametrize(argnames="output_flag", argvalues=["--json", "--full-json", "--quiet"])
@pytest.mark.parametrize(argnames="raw_logging", argvalues=["0", "1"])
def test_run_preserves_tool_protocol_and_reports(*, tmp_path, output_flag, raw_logging):
    """Execute the CLI through a local streamed tool conversation"""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        """Serve deterministic native tool calls and observe their results"""

        def log_message(self, format, *args):
            """Keep HTTP diagnostics out of command output"""
            return None

        def do_POST(self):
            """Request a real file read followed by explicit completion"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            name = "read"
            arguments = {"path": "input.txt", "offset": 0, "limit": 10}

            if len(requests) > 1:
                name = "finish"
                arguments = {"text": "memory run completed"}

            event = {
                "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": f"call_{len(requests)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(obj=arguments)},
                }]}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            }
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()
            self.wfile.write((f"data: {json.dumps(obj=event)}\n\ndata: [DONE]\n\n").encode())

    (tmp_path / "input.txt").write_text(data="source contents", encoding="utf-8")
    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        result = subprocess.run(
            args=[sys.executable, "-m", "necli", "run", "read input then finish", output_flag,
                  "--base-url", f"http://127.0.0.1:{server.server_port}/v1", "--model", "mock",
                  "--allow-all", "--workdir", str(object=tmp_path), "--timeout", "20"],
            env={**os.environ, "NECLI_HOME": str(object=tmp_path / "home"),
                 "NECLI_LOG_DIR": str(object=tmp_path / "logs"), "NECLI_LOG_API_RAW": raw_logging},
            input="входные данные\n", encoding="utf-8", capture_output=True, timeout=30,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(requests) == 2
    user_messages = [message["content"] for message in requests[0]["messages"] if message["role"] == "user"]
    assert user_messages[-1] == "read input then finish\n\n--- STDIN ---\nвходные данные"
    tool_results = [message for message in requests[1]["messages"] if message["role"] == "tool"]
    assert tool_results[0]["tool_call_id"] == "call_1"
    assert tool_results[0]["content"] == f"Read file {tmp_path / 'input.txt'}, lines 1-1:\n1: source contents"

    if output_flag == "--quiet":
        assert result.stdout == ""
    else:
        report = json.loads(s=result.stdout)
        assert report["text"] == "memory run completed"

        if output_flag == "--full-json":
            assert report["stats"]["model_calls"] == 2
            assert [tool["name"] for tool in report["tools"]] == ["read"]
            assert report["tools"][0]["output"] == f"Read file {tmp_path / 'input.txt'}, lines 1-1:\n1: source contents"
            assert len(report["responses"]) == 2

    raw_logs = [path.read_text(encoding="utf-8") for path in (tmp_path / "logs").rglob(pattern="api_raw.log")]

    if raw_logging == "1":
        assert any('"tool_calls"' in text for text in raw_logs)
    else:
        assert all(text == "" for text in raw_logs)


def test_runtime_composition_keeps_optional_workloads_unloaded():
    """Check the real headless import closure in a fresh interpreter"""
    result = subprocess.run(
        args=[sys.executable, "-c", ("import sys, json; from necli.bootstrap.headless_root import build_headless_invocation; "
              "build_headless_invocation(); print(json.dumps([name for name in "
              "('prompt_toolkit', 'aiogram', 'pymupdf', 'pdfplumber', 'openpyxl', "
              "'mcp', 'ddgs', 'trafilatura', 'necli.bootstrap.terminal_root') if name in sys.modules]))")],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(s=result.stdout) == []
