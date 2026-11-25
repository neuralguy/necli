from __future__ import annotations

import asyncio
import ctypes
import json
import os
import select
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import click

if sys.platform == "win32":
    import msvcrt

from necli.core.models.agent_events import ToolFinished
from necli.application.agent.requests import AgentRunRequest
from necli.application.conversation import ApiSession
from necli.interfaces.headless.projection import HeadlessProjection
from necli.interfaces.headless.bootstrap import HeadlessRunDependencies, apply_key_override, create_headless_run, resolve_api_model_override, select_api_model, setup_ephemeral_provider
from necli.interfaces.headless.presenter import emit_tool_progress, summary_line
from necli.core.models.agent import ModelSelection, UserRequest
from necli.core.models.events import AgentEvent
from necli.core.ports.frontend_settings import PermissionSettings


@dataclass(frozen=True, slots=True, kw_only=True)
class HeadlessInvocation:
    """Carry composition-owned dependencies into a Click invocation"""

    services: HeadlessRunDependencies
    selection: ModelSelection
    permissions: PermissionSettings
    api_session: ApiSession | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeferredHeadlessInvocation:
    """Defer composition until a headless command actually executes."""

    resolve: Callable[..., HeadlessInvocation]


class _HeadlessEventHandler(HeadlessProjection):
    """Collect run metrics and emit compact tool progress"""

    def __init__(self, quiet: bool = False) -> None:
        """Initialize one run projection and output preferences"""
        super().__init__()
        self._quiet = quiet

    def emit(self, *, event: AgentEvent) -> None:
        """Project typed events and present completed tools"""
        super().emit(event=event)

        if isinstance(event, ToolFinished) and not self._quiet:
            detail = ""

            for key in ("path", "command", "query", "pattern", "url"):
                value = event.call.args.get(key)

                if value:
                    detail = " ".join(str(value).split())
                    break

            if len(detail) > 120:
                detail = f"{detail[:120]}…"

            emit_tool_progress(name=event.call.tool_name, detail=detail, result=event.result)

    def summary_line(self, duration: float) -> str:
        """Format the final duration and usage summary"""
        return summary_line(duration=duration, model_calls=self.model_calls, tool_calls=self.tool_calls, input_tokens=self.input_tokens, output_tokens=self.output_tokens, cache_read_tokens=self.cache_read_tokens)


def _windows_stdin_ready() -> bool:
    """Check whether redirected Windows input can be read without waiting"""
    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        kernel32 = ctypes.windll.kernel32
        kernel32.GetFileType.argtypes = [ctypes.c_void_p]
        kernel32.GetFileType.restype = ctypes.c_ulong

        if kernel32.GetFileType(handle) == 1:
            return True

        peek = kernel32.PeekNamedPipe
        peek.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
        peek.restype = ctypes.c_int
        available = ctypes.c_ulong()
        return bool(peek(handle, None, 0, None, ctypes.byref(available), None) and available.value)
    except (AttributeError, OSError, ValueError):
        return False


def _read_stdin_if_piped(*, has_prompt: bool = False) -> str:
    """Read piped input without hanging on an idle inherited stdin pipe.

    When a positional prompt is already present, a non-TTY descriptor is not
    proof that anyone intends to send input. Some parents keep stdin open
    indefinitely (test runners, process managers, agents). In that situation
    prefer the explicit prompt unless there is data ready to read.

    For stdin-only commands, keep the blocking read so `producer | necli run`
    still waits for the producer to finish.
    """
    descriptor = os.environ.pop("NECLI_STDIN_FD", None)

    if descriptor is not None:
        with os.fdopen(int(descriptor), "r", encoding="utf-8", errors="replace") as stream:
            return stream.read().strip()

    if os.environ.pop("NECLI_STDIN_PIPED", None) is not None:
        return sys.stdin.read().strip()

    if sys.stdin.isatty():
        return ""

    if has_prompt:
        if sys.platform == "win32":
            if not _windows_stdin_ready():
                return ""
            return sys.stdin.read().strip()

        try:
            if not select.select([sys.stdin], [], [], 0.05)[0]:
                return ""
        except (OSError, ValueError, TypeError):
            pass

    return sys.stdin.read().strip()


def _fail(message: str, json_output: bool, code: int = 2) -> None:
    """Emit a mode-appropriate error and exit with the requested code"""
    if json_output:
        click.echo(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    else:
        click.echo(f"error: {message}", err=True)

    raise SystemExit(code)


async def _run_once(*, services: HeadlessRunDependencies, selection: ModelSelection, permissions: PermissionSettings, prompt: str, workdir: str, handler: _HeadlessEventHandler, timeout: float | None, api_session: ApiSession | None = None, mode: str = "agent") -> tuple[str, dict[str, Any]]:
    """Execute and close one run without owning application lifecycle"""
    def ignore_chunk(chunk: str) -> None:
        """Accept streamed chunks while headless output remains final-only"""
        return None

    started = time.monotonic()
    agent_run = create_headless_run(services=services, selection=selection, event_sink=handler, permissions=permissions, workdir=workdir, api_session=api_session, mode=mode)

    try:
        coroutine = agent_run.execute(request=AgentRunRequest(request=UserRequest(text=prompt), on_chunk=ignore_chunk))

        if timeout:
            outcome = await asyncio.wait_for(fut=coroutine, timeout=timeout)
        else:
            outcome = await coroutine

    except TimeoutError:
        raise click.ClickException(f"timeout {timeout}s exceeded") from None
    finally:
        await agent_run.close()

    return outcome.text, {"model": selection.model_id, "workdir": workdir, "duration": time.monotonic() - started}


@click.command("run", short_help="Headless one-shot and continuous integration mode")
@click.argument("prompt", nargs=-1)
@click.option("--model", "-m", default=None, help="Model id for this run")
@click.option("--effort", type=click.Choice(["default", "low", "medium", "high", "xhigh", "max"], case_sensitive=False), default=None, help="Reasoning effort for this run; default uses the provider default")
@click.option("--max_tokens", type=click.IntRange(min=0), default=None, help="Maximum output tokens for this run; 0 uses the provider default")
@click.option("--mode", type=click.Choice(["agent", "swarm"], case_sensitive=False), default="agent", show_default=True, help="Agent or phased swarm execution")
@click.option("--workdir", "-w", default=None, help="Working directory, defaults to cwd")
@click.option("--api", "-A", default=None, help="API provider for this run")
@click.option("--base-url", default=None, help="OpenAI-compatible base URL for this run, without saving it")
@click.option("--key", "api_key", default=None, help="API key for this run, without saving it (NECLI_API_KEY fallback)")
@click.option("--json", "json_output", is_flag=True, help="JSON output to stdout")
@click.option("--full-json", "full_json", is_flag=True, help="Full JSON report with model responses and tool calls")
@click.option("--quiet", "-q", is_flag=True, help="Suppress successful run output")
@click.option("--timeout", type=float, default=None, help="Global timeout in seconds")
@click.option("--allow-all", is_flag=True, help="Allow all tools without confirmation for this run")
@click.pass_context
def run_command(ctx: click.Context, prompt: tuple[str, ...], model: str | None, effort: str | None, max_tokens: int | None, mode: str, workdir: str | None, api: str | None, base_url: str | None, api_key: str | None, json_output: bool, full_json: bool, quiet: bool, timeout: float | None, allow_all: bool) -> None:
    """Run one prompt with a typed context supplied by composition"""
    if json_output and full_json:
        raise click.UsageError("--json and --full-json are mutually exclusive")

    if api and base_url:
        raise click.UsageError("--api and --base-url are mutually exclusive")

    stdin_text = _read_stdin_if_piped(has_prompt=bool(" ".join(prompt).strip()))
    prompt_parts = [" ".join(prompt).strip()]

    if stdin_text:
        prompt_parts.append(f"\n--- STDIN ---\n{stdin_text}")

    full_prompt = "\n".join(prompt_parts).strip()

    if not full_prompt:
        _fail(message="empty prompt, pass it as an argument or through stdin", json_output=json_output)

    if isinstance(ctx.obj, DeferredHeadlessInvocation):
        ctx.obj = ctx.obj.resolve(stdin_text=stdin_text, stdin_was_piped=not sys.stdin.isatty())

    if not isinstance(ctx.obj, HeadlessInvocation):
        raise click.ClickException("Headless invocation dependencies must be supplied by composition")

    invocation = ctx.obj
    services = invocation.services
    selection = invocation.selection
    effective_key = (api_key or "").strip() or os.environ.get("NECLI_API_KEY", "").strip()

    if base_url:
        if not model or not model.strip():
            _fail(message="--model is required with --base-url", json_output=json_output)

        selection = setup_ephemeral_provider(providers=services.providers, base_url=base_url, api_key=effective_key, model_id=model.strip())
    else:
        provider_id = api or selection.provider_id

        if not provider_id:
            _fail(message="No API provider selected. Configure a provider first or use --api", json_output=json_output)

        model_id, error = select_api_model(providers=services.providers, provider_id=provider_id, selection=selection)

        if error:
            _fail(message=error, json_output=json_output)

        if model and model.strip():
            model_id = resolve_api_model_override(providers=services.providers, provider_id=provider_id, model_arg=model)

        selection = ModelSelection(provider_id=provider_id, model_id=model_id, display_name=model_id)

        if effective_key:
            error = apply_key_override(providers=services.providers, selection=selection, api_key=effective_key)

            if error:
                _fail(message=error, json_output=json_output)

    if allow_all:
        invocation.permissions.set_decision(tool="*", decision="allow", scope="process")

    resolved_workdir = os.path.abspath(workdir or os.getcwd())

    if not Path(resolved_workdir).is_dir():
        _fail(message=f"workdir does not exist: {resolved_workdir}", json_output=json_output)

    api_session = invocation.api_session

    if api_session is not None and (api_session.provider_id != selection.provider_id or api_session.model_id != selection.model_id):
        api_session = None

    if effort is not None:
        services.settings_overrides["reasoning_effort"] = "" if effort == "default" else effort

    if max_tokens is not None:
        services.settings_overrides["max_tokens"] = max_tokens

    handler = _HeadlessEventHandler(quiet=quiet)

    try:
        text, metadata = asyncio.run(_run_once(services=services, selection=selection, permissions=invocation.permissions, prompt=full_prompt, workdir=resolved_workdir, handler=handler, timeout=timeout, api_session=api_session, mode=mode))
    except click.ClickException as exc:
        if json_output or full_json:
            _fail(message=exc.format_message(), json_output=True, code=exc.exit_code)

        raise
    except KeyboardInterrupt:
        _fail(message="interrupted", json_output=json_output or full_json, code=130)
    except Exception as exc:
        _fail(message=f"{type(exc).__name__}: {exc}", json_output=json_output or full_json, code=1)

    if full_json:
        payload = {
            "ok": True, "model": metadata["model"], "workdir": metadata["workdir"],
            "stats": {"duration_sec": round(metadata["duration"], 3), "model_calls": handler.model_calls,
                      "tool_calls": handler.tool_calls, "input_tokens": handler.input_tokens - handler.cache_read_tokens,
                      "cache_read_tokens": handler.cache_read_tokens, "output_tokens": handler.output_tokens},
            "text": text, "responses": handler.responses, "tools": handler.tools,
        }
        sys.stdout.write(f"{json.dumps(payload, ensure_ascii=False, default=str)}\n")

        if not quiet:
            click.echo(handler.summary_line(duration=metadata["duration"]), err=True)

    elif not quiet:
        if json_output:
            payload = {"ok": True, "text": text, "model": metadata["model"], "workdir": metadata["workdir"]}
            sys.stdout.write(f"{json.dumps(payload, ensure_ascii=False)}\n")
        else:
            click.echo(handler.summary_line(duration=metadata["duration"]), err=True)
            sys.stdout.write(text)

            if not text.endswith("\n"):
                sys.stdout.write("\n")

    raise SystemExit(0)
