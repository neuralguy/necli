"""Run one agent request without the interactive shell

Classes:
    _HeadlessEventHandler: Collects run metrics and emits compact tool progress
        __init__: Initializes progress and usage counters for one run
        _single_line: Normalizes arbitrary output into a clipped single line
        on_tool_start: Records the tool call currently awaiting a result
        on_model_response: Records one model response and its token usage
        on_tool_result: Records one tool result and emits compact progress when enabled
        summary_line: Formats the final duration and usage summary
        on_plan_update: Accepts plan events required by the shared event-handler contract
        on_status: Accepts status events required by the shared event-handler contract
        on_subagent_start: Accepts subagent-start events required by the shared event-handler contract
        on_subagent_status: Accepts subagent-status events required by the shared event-handler contract
        on_subagent_done: Accepts subagent-completion events required by the shared event-handler contract

Functions:
    _read_stdin_if_piped: Reads and normalizes piped standard input
    _fail: Emits a mode-appropriate error and exits with the requested code
    _check_active_api: Validates that an API provider is selected
    _select_api_model: Selects a valid model for one provider
    _resolve_api_model_override: Resolves a run model override against one provider
    _setup_ephemeral_provider: Registers a transient OpenAI-compatible provider for one run
    _apply_key_override: Overrides the active session key in memory without persisting it
    _run_once: Executes one agent request and returns its text and run metadata
    run_command: Implements the non-interactive run command
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import click

import config
from agent.bootstrap import create_agent_run
from agent.loop import run_agent
from agent.models import UserRequest
from agent.working import _usage_parts
from apis.agent_adapter import create_api_session, get_api_session
from apis.config import normalize_base_url
from apis.models import ApiModelInfo, ApiProviderDefinition
from apis.providers.custom_provider import create_custom_provider
from apis.registry import get_definition, register_ephemeral_provider
from config.i18n import format_duration
from config.logger import logger
from config.permissions import get_decision, set_decision
from tools.runtime.registry import list_tools
from ui.formatting import format_tokens


class _HeadlessEventHandler:
    """Collect run metrics and emit compact tool progress"""

    single_line_tools = True

    def __init__(self, quiet: bool = False) -> None:
        """Initialize progress and usage counters for one run"""
        self._quiet = quiet
        self._call = None
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.tool_calls = 0
        self.responses: list[dict[str, Any]] = []
        self.tools: list[dict[str, Any]] = []

    @staticmethod
    def _single_line(value: object, limit: int = 120) -> str:
        """Normalize arbitrary output into a clipped single line"""
        text = " ".join(str(value or "").split())

        if len(text) > limit:
            return f"{text[:limit]}…"

        return text

    def on_tool_start(self, call, subtitle: str = "") -> None:
        """Record the tool call currently awaiting a result"""
        self._call = call

    def on_model_response(self, text: str, usage: dict | None) -> None:
        """Record one model response and its token usage"""
        self.model_calls += 1
        input_tokens, output_tokens = _usage_parts(usage=usage)
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.responses.append(
            {
                "text": text,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
        )

    def on_tool_result(self, result) -> None:
        """Record one tool result and emit compact progress when enabled"""
        call = self._call
        self._call = None
        self.tool_calls += 1
        name = result.name
        args: dict[str, Any] = {}

        if call is not None:
            name = call.tool_name
            args = dict(call.args)

        self.tools.append(
            {
                "name": name,
                "args": args,
                "status": result.status,
                "exit_code": result.exit_code,
                "output": result.output,
                "command": result.command,
            }
        )

        if self._quiet:
            return

        detail = ""

        for key in ("path", "command", "query", "pattern", "url"):
            value = args.get(key)

            if value:
                detail = str(value)
                break

        line = f"· {name}"

        if detail:
            line += f" {self._single_line(value=detail)}"

        if result.status == "ok":
            line += " ✓"
        else:
            error = self._single_line(value=result.output, limit=160)
            line += " ✗"

            if error:
                line += f": {error}"

        click.echo(line, err=True)

    def summary_line(self, duration: float) -> str:
        """Format the final duration and usage summary"""
        return (
            f"✓ Worked {format_duration(seconds=duration)} "
            f"⎿ {self.model_calls}⟳ · {self.tool_calls}⚒︎ · "
            f"↑{format_tokens(n=self.input_tokens)} ↓{format_tokens(n=self.output_tokens)}"
        )

    def on_plan_update(
        self,
        plan,
        action: str = "",
        focus_index: int | None = None,
    ) -> None:
        """Accept plan events required by the shared event-handler contract"""
        return None

    def on_status(self, message: str, level: str = "info") -> None:
        """Accept status events required by the shared event-handler contract"""
        return None

    def on_subagent_start(
        self,
        index: int,
        total: int,
        prompt: str,
        model_label: str = "",
    ) -> None:
        """Accept subagent-start events required by the shared event-handler contract"""
        return None

    def on_subagent_status(self, index: int, message: str) -> None:
        """Accept subagent-status events required by the shared event-handler contract"""
        return None

    def on_subagent_done(self, index: int, result=None) -> None:
        """Accept subagent-completion events required by the shared event-handler contract"""
        return None


def _read_stdin_if_piped() -> str:
    """Read and normalize piped standard input"""

    if sys.stdin.isatty():
        return ""

    return sys.stdin.read().strip()


def _fail(message: str, json_output: bool, code: int = 2) -> None:
    """Emit a mode-appropriate error and exit with the requested code"""

    if json_output:
        click.echo(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    else:
        click.echo(f"error: {message}", err=True)

    raise SystemExit(code)


def _check_active_api() -> str | None:
    """Return an error when no API provider is selected"""

    if config.get_active_api():
        return None

    return "No API provider selected. Configure a provider first or use --api"


def _select_api_model(provider_id: str) -> tuple[str, str | None]:
    """Select a valid model for one provider"""
    definition = get_definition(provider_id=provider_id)

    if definition is None:
        return "", f"API provider not found: {provider_id}"

    current = config.get_active_api_model()

    if current and definition.get_model_info(model_id=current):
        return current, None

    model_id = definition.default_model

    if not model_id and definition.models:
        model_id = definition.models[0].id

    if not model_id:
        return "", f"API provider has no models configured: {provider_id}"

    return model_id, None


def _resolve_api_model_override(provider_id: str, model_arg: str) -> str:
    """Resolve a run model override against one provider definition"""
    definition = get_definition(provider_id=provider_id)

    if definition is None:
        return model_arg.strip()

    info = definition.get_model_info(model_arg.strip())

    if info is not None:
        return info.id

    return model_arg.strip()


def _setup_ephemeral_provider(base_url: str, api_key: str, model_id: str) -> tuple[str, str]:
    """Register a transient OpenAI-compatible provider for one run"""
    provider_id = "__run_override__"
    headers: dict[str, str] = {}

    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    definition = ApiProviderDefinition(
        id=provider_id,
        name="run-override",
        type="openai_compatible",
        base_url=normalize_base_url(base_url=base_url),
        api_format="openai",
        models=[ApiModelInfo(id=model_id, display_name=model_id)],
        default_model=model_id,
        default_headers=headers,
        requires_auth=False,
    )
    register_ephemeral_provider(definition=definition)

    return provider_id, model_id


def _apply_key_override(api_key: str) -> str | None:
    """Override the active session key in memory without persisting it"""
    session = get_api_session()

    if session is None:
        return "API session is not active"

    try:
        llm = session.llm
    except ValueError:
        definition = get_definition(provider_id=session.provider_id)

        if definition is None:
            return f"API provider not found: {session.provider_id}"

        if definition.type.lower() not in ("openai_compatible", "openai"):
            return (
                f"Stored key is missing for provider {session.provider_id!r}, "
                "key override supports OpenAI-compatible providers"
            )

        llm = create_custom_provider(definition=definition, model_id=session.model_id)
        session._llm = llm

    llm._api_credentials = [
        {
            "key": api_key,
            "proxy": "",
            "main": True,
            "name": "run-override",
            "balance": 0.0,
            "rpm": 0.0,
        }
    ]

    return None


async def _run_once(
    prompt: str,
    model: str,
    workdir: str,
    handler: _HeadlessEventHandler,
    timeout: float | None,
) -> tuple[str, dict[str, Any]]:
    """Execute one agent request and return its text and run metadata"""
    def ignore_chunk(chunk: str) -> None:
        """Accept streamed chunks while headless output remains final-only"""
        return None

    api_session = get_api_session()
    agent_run = None

    if api_session is not None:
        agent_run = create_agent_run(
            provider_id=api_session.provider_id,
            model_id=api_session.model_id,
            display_name=model,
            working_directory=workdir,
            api_session=api_session,
            event_sink=handler,
        )
        request = UserRequest(text=prompt)
        coroutine = agent_run.execute(request=request, on_chunk=ignore_chunk)
    else:
        coroutine = run_agent(
            user_message=prompt,
            model=model,
            on_chunk=ignore_chunk,
            working_dir=workdir,
            event_handler=handler,
        )

    started = time.monotonic()

    try:
        if timeout:
            outcome = await asyncio.wait_for(coroutine, timeout=timeout)
        else:
            outcome = await coroutine

        if agent_run is not None:
            text = outcome.text
        else:
            text = outcome
    except TimeoutError:
        raise click.ClickException(f"timeout {timeout}s exceeded") from None
    finally:
        if agent_run is not None:
            await agent_run.close()
            await agent_run.runtime.close()

    metadata = {
        "model": model,
        "workdir": workdir,
        "duration": time.monotonic() - started,
    }
    return text, metadata


@click.command("run")
@click.argument("prompt", nargs=-1)
@click.option("--model", "-m", default=None, help="Model id for this run")
@click.option("--workdir", "-w", default=None, help="Working directory, defaults to cwd")
@click.option("--api", "-A", default=None, help="API provider for this run")
@click.option(
    "--base-url",
    default=None,
    help="OpenAI-compatible base URL for this run, without saving it",
)
@click.option(
    "--key",
    "api_key",
    default=None,
    help="API key for this run, without saving it (NECLI_API_KEY fallback)",
)
@click.option("--json", "json_output", is_flag=True, help="JSON output to stdout")
@click.option(
    "--full-json",
    "full_json",
    is_flag=True,
    help="Full JSON report with model responses and tool calls",
)
@click.option("--quiet", "-q", is_flag=True, help="Suppress successful run output")
@click.option("--timeout", type=float, default=None, help="Global timeout in seconds")
@click.option(
    "--allow-all",
    is_flag=True,
    help="Allow all tools without confirmation for this run",
)
def run_command(
    prompt: tuple[str, ...],
    model: str | None,
    workdir: str | None,
    api: str | None,
    base_url: str | None,
    api_key: str | None,
    json_output: bool,
    full_json: bool,
    quiet: bool,
    timeout: float | None,
    allow_all: bool,
) -> None:
    """Run one prompt without opening the interactive shell"""

    if json_output and full_json:
        raise click.UsageError("--json and --full-json are mutually exclusive")

    if api and base_url:
        raise click.UsageError("--api and --base-url are mutually exclusive")

    effective_key = (api_key or "").strip()

    if not effective_key:
        env_key = os.environ.get("NECLI_API_KEY", "").strip()

        if env_key:
            effective_key = env_key

    logger.info(
        f"headless run: argv-prompt-len={len(prompt)} api={api} "
        f"ephemeral={bool(base_url)} json={json_output} full-json={full_json}"
    )
    stdin_text = _read_stdin_if_piped()
    cli_text = " ".join(prompt).strip()
    prompt_parts: list[str] = []

    if cli_text:
        prompt_parts.append(cli_text)

    if stdin_text:
        prompt_parts.append(f"\n--- STDIN ---\n{stdin_text}")

    full_prompt = "\n".join(prompt_parts).strip()

    if not full_prompt:
        _fail(message="empty prompt, pass it as an argument or through stdin", json_output=json_output)

    if base_url:
        if not model or not model.strip():
            _fail(message="--model is required with --base-url", json_output=json_output)

        model_id = model.strip()
        provider_id, session_model = _setup_ephemeral_provider(
            base_url=base_url,
            api_key=effective_key,
            model_id=model_id,
        )
        resolved_model = session_model

        try:
            create_api_session(provider_id=provider_id, model_id=session_model)
        except Exception as exc:
            _fail(message=f"failed to create API session: {exc}", json_output=json_output)
    else:
        if api:
            api_model, api_model_error = _select_api_model(provider_id=api)

            if api_model_error:
                _fail(message=api_model_error, json_output=json_output)

            if model and model.strip():
                api_model = _resolve_api_model_override(provider_id=api, model_arg=model)

            config.set_active_api(provider_id=api)
            config.set_active_api_model(model_id=api_model)

        api_error = _check_active_api()

        if api_error:
            _fail(message=api_error, json_output=json_output)

        try:
            api_id = config.get_active_api()

            if model and model.strip() and not api:
                api_model = _resolve_api_model_override(provider_id=api_id, model_arg=model)
            else:
                api_model = config.get_active_api_model()

            create_api_session(provider_id=api_id, model_id=api_model)
        except Exception as exc:
            _fail(message=f"failed to create API session: {exc}", json_output=json_output)

        resolved_model = api_model

    if effective_key and not base_url:
        override_error = _apply_key_override(api_key=effective_key)

        if override_error:
            _fail(message=override_error, json_output=json_output)

    resolved_workdir = os.path.abspath(workdir or os.getcwd())

    if not Path(resolved_workdir).is_dir():
        _fail(message=f"workdir does not exist: {resolved_workdir}", json_output=json_output)

    if allow_all:
        set_decision(tool="*", decision="allow", scope="process")

    os.environ.setdefault("AGENT_HEADLESS", "1")
    ask_tools = [
        tool
        for tool in list_tools()
        if get_decision(tool=tool) == "ask" and tool != "poll"
    ]

    if ask_tools and not quiet:
        click.echo(
            f"warning: {len(ask_tools)} tool(s) in ask mode will be auto-denied in headless mode. "
            f"use --allow-all or configure /permissions interactively",
            err=True,
        )

    handler = _HeadlessEventHandler(quiet=quiet)

    try:
        text, metadata = asyncio.run(
            _run_once(
                prompt=full_prompt,
                model=resolved_model,
                workdir=resolved_workdir,
                handler=handler,
                timeout=timeout,
            )
        )
    except click.ClickException as exc:
        if json_output or full_json:
            _fail(
                message=exc.format_message(),
                json_output=True,
                code=exc.exit_code,
            )

        raise
    except KeyboardInterrupt:
        _fail(
            message="interrupted",
            json_output=json_output or full_json,
            code=130,
        )
    except Exception as exc:
        logger.opt(exception=True).warning(f"headless run failed: {exc}")
        _fail(
            message=f"{type(exc).__name__}: {exc}",
            json_output=json_output or full_json,
            code=1,
        )

    if full_json:
        payload = {
            "ok": True,
            "model": metadata["model"],
            "workdir": metadata["workdir"],
            "stats": {
                "duration_sec": round(metadata["duration"], 3),
                "model_calls": handler.model_calls,
                "tool_calls": handler.tool_calls,
                "input_tokens": handler.input_tokens,
                "output_tokens": handler.output_tokens,
            },
            "text": text,
            "responses": handler.responses,
            "tools": handler.tools,
        }
        sys.stdout.write(f"{json.dumps(payload, ensure_ascii=False, default=str)}\n")

        if not quiet:
            click.echo(handler.summary_line(duration=metadata["duration"]), err=True)
    elif not quiet:
        if json_output:
            payload = {
                "ok": True,
                "text": text,
                "model": metadata["model"],
                "workdir": metadata["workdir"],
            }
            sys.stdout.write(f"{json.dumps(payload, ensure_ascii=False)}\n")
        else:
            click.echo(handler.summary_line(duration=metadata["duration"]), err=True)
            sys.stdout.write(text)

            if not text.endswith("\n"):
                sys.stdout.write("\n")

    raise SystemExit(0)