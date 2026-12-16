from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import click

from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import UserRequest
from necli.core.models.agent_events import ModelResponseReceived, ToolFinished
from necli.core.models.events import AgentEvent
from necli.interfaces.headless.bootstrap import configure_headless_model, create_headless_run
from necli.interfaces.headless.command import HeadlessInvocation
from necli.interfaces.headless.projection import HeadlessProjection


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeOptions:
    """Carry server configuration without changing persisted user settings"""

    host: str
    port: int
    token: str
    workdir: str
    model: str | None
    api: str | None
    base_url: str | None
    api_key: str
    effort: str | None
    max_tokens: int | None
    timeout: float
    allow_all: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeInvocation:
    """Supply a composition-owned server launcher to the command"""

    start: Callable[..., None]


@dataclass(frozen=True, slots=True, kw_only=True)
class DeferredServeInvocation:
    """Defer server composition until command validation succeeds"""

    resolve: Callable[[], None]


class _StreamingProjection(HeadlessProjection):
    """Project usage and forward completed responses and tools to SSE clients"""

    def __init__(self, *, send: Callable[..., None]) -> None:
        """Bind the event writer for one HTTP request"""
        super().__init__()
        self._send = send

    def emit(self, *, event: AgentEvent) -> None:
        """Collect execution facts and publish completed model and tool events"""
        super().emit(event=event)

        if isinstance(event, ModelResponseReceived):
            self._send(event="response", data=self.responses.pop())

        if isinstance(event, ToolFinished):
            self._send(event="tool", data=self.tools.pop())


class _AgentHTTPServer(ThreadingHTTPServer):
    """Own isolated invocation factories and cancellation across request threads"""

    daemon_threads = False

    def __init__(self, *, options: ServeOptions, create_invocation: Callable[[], HeadlessInvocation]) -> None:
        """Bind the listening socket and initialize request lifecycle tracking"""
        self.options = options
        self.create_invocation = create_invocation
        self.runs: dict[asyncio.Task, asyncio.AbstractEventLoop] = {}
        self.runs_lock = threading.Lock()
        self.stopping = False
        super().__init__(server_address=(options.host, options.port), RequestHandlerClass=_AgentRequestHandler)

    def cancel_runs(self) -> None:
        """Cancel active executions before joining request threads on shutdown"""
        with self.runs_lock:
            self.stopping = True

            for task, loop in self.runs.items():
                loop.call_soon_threadsafe(callback=task.cancel)


class _AgentRequestHandler(BaseHTTPRequestHandler):
    """Expose health checks and one-shot JSON or SSE agent requests"""

    server: _AgentHTTPServer

    def setup(self) -> None:
        """Limit idle HTTP connections before initializing their streams"""
        self.request.settimeout(30)
        super().setup()

    def _json(self, *, status: int, data: dict[str, Any]) -> None:
        """Write one UTF-8 JSON response with an explicit body length"""
        body = json.dumps(obj=data, ensure_ascii=False).encode(encoding="utf-8")
        self.send_response(code=status)
        self.send_header(keyword="Content-Type", value="application/json; charset=utf-8")
        self.send_header(keyword="Content-Length", value=str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _event(self, *, event: str, data: dict[str, Any]) -> None:
        """Flush one named SSE event so clients can observe incremental output"""
        payload = json.dumps(obj=data, ensure_ascii=False, default=str)
        self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode())
        self.wfile.flush()

    def do_GET(self) -> None:
        """Return process liveness without requiring model configuration"""
        try:
            if self.path == "/health":
                self._json(status=200, data={"ok": True})
            else:
                self._json(status=404, data={"ok": False, "error": "Not found"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as exc:
            self.log_error(f"Client disconnected: {exc}")

    def _read_request(self) -> tuple[str, bool] | None:
        """Validate the HTTP envelope and the supported agent request fields"""
        if self.headers.get("Transfer-Encoding") is not None:
            self._json(status=400, data={"ok": False, "error": "Transfer-Encoding is unsupported"})
            return None

        if self.headers.get_content_type() != "application/json":
            self._json(status=415, data={"ok": False, "error": "Content-Type must be application/json"})
            return None

        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            self._json(status=411, data={"ok": False, "error": "Content-Length is required"})
            return None

        if length < 0 or length > 1048576:
            self._json(status=413, data={"ok": False, "error": "Request body must not exceed 1048576 bytes"})
            return None

        try:
            body = self.rfile.read(length)

            if len(body) != length:
                raise ValueError("Incomplete request body")

            payload = json.loads(s=body)
        except (ValueError, RecursionError) as exc:
            self._json(status=400, data={"ok": False, "error": f"Invalid JSON body: {exc}"})
            return None

        if not isinstance(payload, dict) or set(payload) - {"prompt", "stream"}:
            self._json(status=400, data={"ok": False, "error": "Expected an object with prompt and optional stream"})
            return None

        prompt = payload.get("prompt")
        stream = payload.get("stream", False)

        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(stream, bool):
            self._json(status=400, data={"ok": False, "error": "prompt must be a non-empty string and stream must be a boolean"})
            return None

        return prompt.strip(), stream

    def _prepare_invocation(self) -> HeadlessInvocation:
        """Create private services and apply only server-scoped configuration"""
        options = self.server.options
        invocation = self.server.create_invocation()
        selection = configure_headless_model(
            services=invocation.services, selection=invocation.selection,
            api=options.api, base_url=options.base_url, model=options.model, api_key=options.api_key,
        )

        if options.effort is not None:
            effort = options.effort

            if effort == "default":
                effort = ""

            invocation.services.settings_overrides["reasoning_effort"] = effort

        if options.max_tokens is not None:
            invocation.services.settings_overrides["max_tokens"] = options.max_tokens

        return replace(invocation, selection=selection)

    async def _execute(self, *, invocation: HeadlessInvocation, prompt: str, stream: bool) -> dict[str, Any]:
        """Execute one isolated turn and always close its application resources"""
        options = self.server.options
        handler = HeadlessProjection(collect_details=False)

        if stream:
            handler = _StreamingProjection(send=self._event)

        def send_chunk(chunk: str) -> None:
            """Keep model streaming enabled and publish chunks only for SSE clients"""
            if stream:
                self._event(event="chunk", data={"text": chunk})

        started = time.monotonic()
        task = asyncio.current_task()

        try:
            with self.server.runs_lock:
                if self.server.stopping:
                    raise asyncio.CancelledError

                self.server.runs[task] = asyncio.get_running_loop()

            async with invocation.open_runtime():
                agent_run = create_headless_run(
                    services=invocation.services, selection=invocation.selection, event_sink=handler,
                    permissions=invocation.permissions, workdir=options.workdir, allow_all=options.allow_all,
                )

                try:
                    outcome = await asyncio.wait_for(
                        fut=agent_run.execute(request=AgentRunRequest(request=UserRequest(text=prompt), on_chunk=send_chunk)),
                        timeout=options.timeout,
                    )
                finally:
                    await agent_run.close()
        finally:
            with self.server.runs_lock:
                self.server.runs.pop(task, None)

        return {
            "ok": True, "text": outcome.text, "model": invocation.selection.model_id,
            "workdir": options.workdir,
            "stats": {
                "duration_sec": round(number=time.monotonic() - started, ndigits=3),
                "model_calls": handler.model_calls, "tool_calls": handler.tool_calls,
                "input_tokens": handler.input_tokens - handler.cache_read_tokens,
                "cache_read_tokens": handler.cache_read_tokens, "output_tokens": handler.output_tokens,
            },
        }

    def _run_request(self) -> None:
        """Authenticate, validate, and execute one HTTP request"""
        if self.path != "/run":
            self._json(status=404, data={"ok": False, "error": "Not found"})
            return

        token = self.server.options.token

        if token and not secrets.compare_digest(
            self.headers.get("Authorization", "").encode(encoding="utf-8"),
            f"Bearer {token}".encode(),
        ):
            self._json(status=401, data={"ok": False, "error": "Unauthorized"})
            return

        request = self._read_request()

        if request is None:
            return

        prompt, stream = request

        try:
            invocation = self._prepare_invocation()
        except ValueError as exc:
            self._json(status=400, data={"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            self._json(status=500, data={"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return

        if stream:
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream; charset=utf-8")
            self.send_header(keyword="Cache-Control", value="no-cache")
            self.send_header(keyword="X-Accel-Buffering", value="no")
            self.end_headers()
            self.wfile.flush()

        try:
            result = asyncio.run(main=self._execute(invocation=invocation, prompt=prompt, stream=stream))
        except (BrokenPipeError, ConnectionResetError):
            raise
        except asyncio.TimeoutError:
            status = 504
            result = {"ok": False, "error": f"timeout {self.server.options.timeout}s exceeded"}
        except asyncio.CancelledError:
            status = 503
            result = {"ok": False, "error": "Server shutting down"}
        except Exception as exc:
            status = 500
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        else:
            status = 200

        if stream:
            if result["ok"]:
                self._event(event="result", data=result)
            else:
                self._event(event="error", data=result)
        else:
            self._json(status=status, data=result)

    def do_POST(self) -> None:
        """Handle disconnected clients without leaking per-request resources"""
        try:
            self._run_request()
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as exc:
            self.log_error(f"Client disconnected: {exc}")


def serve(*, options: ServeOptions, create_invocation: Callable[[], HeadlessInvocation]) -> None:
    """Run the HTTP listener until interrupted and cancel active turns on exit"""
    try:
        with _AgentHTTPServer(options=options, create_invocation=create_invocation) as server:
            click.echo(message=f"Serving on http://{options.host}:{server.server_port}")

            try:
                server.serve_forever(poll_interval=0.1)
            except KeyboardInterrupt:
                click.echo(message="Stopping server", err=True)
            finally:
                server.cancel_runs()
    except OSError as exc:
        raise click.ClickException(message=str(exc)) from exc


@click.command(name="serve", short_help="HTTP API server with JSON and SSE responses")
@click.option("--host", default="127.0.0.1", show_default=True, help="Listening IPv4 address or hostname")
@click.option("--port", type=click.IntRange(min=0, max=65535), default=8080, show_default=True, help="Listening port, 0 chooses a free port")
@click.option("--token", default="", envvar="NECLI_SERVE_TOKEN", help="Bearer token required outside loopback")
@click.option("--model", "-m", default=None, help="Model id for server requests")
@click.option("--api", "-A", default=None, help="Configured API provider")
@click.option("--base-url", default=None, help="Transient OpenAI-compatible provider URL")
@click.option("--key", "api_key", default="", envvar="NECLI_API_KEY", help="Transient provider API key")
@click.option("--effort", type=click.Choice(["default", "low", "medium", "high", "xhigh", "max"], case_sensitive=False), default=None, help="Reasoning effort for server requests")
@click.option("--max_tokens", type=click.IntRange(min=0), default=None, help="Maximum output tokens, 0 uses the provider default")
@click.option("--workdir", "-w", type=click.Path(exists=True, file_okay=False, resolve_path=True), default=".", help="Working directory for all requests")
@click.option("--timeout", type=click.FloatRange(min=0, min_open=True), default=300, show_default=True, help="Per-run timeout in seconds")
@click.option("--allow-all", is_flag=True, help="Allow all tools without confirmation")
@click.pass_context
def serve_command(ctx: click.Context, host: str, port: int, token: str, model: str | None, api: str | None, base_url: str | None, api_key: str, effort: str | None, max_tokens: int | None, workdir: str, timeout: float, allow_all: bool) -> None:
    """Launch the composed HTTP server without consuming standard input"""
    if api and base_url:
        raise click.UsageError(message="--api and --base-url are mutually exclusive")

    if base_url and (not model or not model.strip()):
        raise click.UsageError(message="--model is required with --base-url")

    token = token.strip()

    if host not in {"127.0.0.1", "localhost"} and not token:
        raise click.UsageError(message="--token or NECLI_SERVE_TOKEN is required outside loopback")

    if isinstance(ctx.obj, DeferredServeInvocation):
        ctx.obj.resolve()
        return

    if not isinstance(ctx.obj, ServeInvocation):
        raise click.ClickException(message="Server invocation dependencies must be supplied by composition")

    ctx.obj.start(options=ServeOptions(
        host=host, port=port, token=token, workdir=workdir,
        model=model, api=api, base_url=base_url, api_key=api_key.strip(),
        effort=effort, max_tokens=max_tokens, timeout=timeout, allow_all=allow_all,
    ))
