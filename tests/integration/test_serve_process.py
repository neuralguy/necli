from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

pytestmark = pytest.mark.slow


@pytest.mark.skipif(condition=sys.platform == "win32", reason="POSIX interrupt delivery")
def test_serve_process_executes_json_and_streams_before_model_finishes(tmp_path):
    """Exercise command dispatch, real model transport, SSE flushing, and shutdown"""
    requests = []
    provider_errors = []
    release = threading.Event()
    stalled = threading.Event()

    class ProviderHandler(BaseHTTPRequestHandler):
        """Serve a local streaming provider without replacing production adapters"""

        def do_POST(self):
            """Return immediate JSON-mode output or a gated stream"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            prompt = payload["messages"][-1]["content"]
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()
            delta = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": f"answer:{prompt}"}, "finish_reason": None}]}

            try:
                self.wfile.write(f"data: {json.dumps(obj=delta)}\n\n".encode())
                self.wfile.flush()

                if prompt == "second":
                    stalled.set()
                    release.wait(timeout=10)

                completed = {"choices": [{
                    "index": 0,
                    "delta": {"tool_calls": [{
                        "index": 0,
                        "id": "finish-answer",
                        "type": "function",
                        "function": {"name": "finish", "arguments": "{}"},
                    }]},
                    "finish_reason": "tool_calls",
                }]}
                self.wfile.write(f"data: {json.dumps(obj=completed)}\n\ndata: [DONE]\n\n".encode())
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as exc:
                provider_errors.append(str(exc))
                self.log_error(f"Client disconnected: {exc}")

    provider = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=ProviderHandler)
    thread = threading.Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    home = tmp_path / "home"
    process = subprocess.Popen(
        args=[sys.executable, "-m", "necli", "serve", "--port", "0", "--token", "test-token", "--base-url", f"http://127.0.0.1:{provider.server_port}/v1", "--model", "mock", "--key", "provider-key", "--effort", "high", "--max_tokens", "1234", "--timeout", "15", "--workdir", str(tmp_path)],
        env={**os.environ, "NECLI_HOME": str(home), "NECLI_LOG_DIR": str(tmp_path / "logs")},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
    )

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            startup = pool.submit(process.stdout.readline)

            try:
                line = startup.result(timeout=25)
            except TimeoutError:
                process.kill()
                raise

        assert line.startswith("Serving on http://127.0.0.1:"), line
        url = line.strip().removeprefix("Serving on ")

        with httpx.Client(base_url=url, headers={"Authorization": "Bearer test-token"}, timeout=20, trust_env=False) as client:
            assert client.get(url="/health").json() == {"ok": True}
            response = client.post(url="/run", json={"prompt": "first"})
            assert response.status_code == 200, (response.text, requests, provider_errors)
            assert response.json()["text"] == "answer:first"
            assert response.json()["model"] == "mock"

            with client.stream(method="POST", url="/run", json={"prompt": "second", "stream": True}) as response:
                assert response.status_code == 200
                lines = response.iter_lines()
                event = next(lines)
                data = next(lines)
                assert event == "event: chunk"
                assert json.loads(s=data.removeprefix("data: ")) == {"text": "answer:second"}
                assert stalled.wait(timeout=5)
                assert release.is_set() is False
                release.set()
                remaining = list(lines)
                assert "event: result" in remaining

        assert len(requests) == 2
        assert [message["role"] for message in requests[0]["messages"]] == ["system", "user"]
        assert [message["role"] for message in requests[1]["messages"]] == ["system", "user"]
        assert requests[0]["messages"][-1]["content"] == "first"
        assert requests[1]["messages"][-1]["content"] == "second"
        assert requests[0]["reasoning_effort"] == "high"
        assert requests[0]["max_tokens"] == 1234
        providers_file = home / "apis.json"

        if providers_file.exists():
            assert "__run_override__" not in providers_file.read_text(encoding="utf-8")

        process.send_signal(sig=signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, (stdout, stderr)
    finally:
        release.set()

        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)

        provider.shutdown()
        provider.server_close()
        thread.join(timeout=3)
