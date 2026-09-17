"""Execute configured hooks for an event and combine their results

Constants:
    _MAX_OUTPUT_CHARS: Limits the amount of captured hook output

Functions:
    _run_command_hook: Executes a command hook and returns its exit code and output
    _run_http_hook: Sends a JSON payload to an HTTP hook and returns its result
    _apply_output: Applies one hook result to a combined outcome
    run_hooks: Executes all matching hooks for an event
    _spawn_async: Starts a hook in a background thread without waiting
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any

import httpx

from config.logger import logger
from config.paths import BASE_DIR
from hooks.matcher import if_matches, matcher_matches
from hooks.schema import HookOutcome, HookSpec

_MAX_OUTPUT_CHARS = 50_000


def _run_command_hook(
    *, spec: HookSpec, payload_json: str, working_dir: str | None, event: str = ""
) -> tuple[int, str, str]:
    """Execute a command hook and return its exit code, stdout, and stderr"""
    environment = dict(os.environ)
    environment["NECLI_HOOK_EVENT"] = event
    command_working_dir = working_dir

    if command_working_dir is None:
        command_working_dir = str(BASE_DIR)

    try:
        process = subprocess.run(
            args=spec.command,
            shell=True,
            input=payload_json,
            capture_output=True,
            text=True,
            timeout=spec.timeout,
            cwd=command_working_dir,
            env=environment,
        )

        return (
            process.returncode,
            process.stdout[:_MAX_OUTPUT_CHARS],
            process.stderr[:_MAX_OUTPUT_CHARS],
        )
    except subprocess.TimeoutExpired:
        logger.warning(f"Hook command timed out after {spec.timeout}s: {spec.command[:80]}")

        return 124, "", f"Hook timed out after {spec.timeout}s"
    except Exception as error:
        logger.opt(exception=True).warning(f"Hook command failed: {error}")

        return 1, "", f"{type(error).__name__}: {error}"


def _run_http_hook(*, spec: HookSpec, payload_json: str) -> tuple[int, str, str]:
    """Send a JSON payload to an HTTP hook and return its result"""
    try:
        headers = {"Content-Type": "application/json"}

        for key, value in spec.headers.items():
            headers[key] = os.path.expandvars(value)

        response = httpx.post(
            url=spec.url,
            content=payload_json,
            headers=headers,
            timeout=spec.timeout,
        )
        body = response.text[:_MAX_OUTPUT_CHARS]

        if response.is_success:
            return 0, body, ""

        return 1, body, f"HTTP {response.status_code}"
    except Exception as error:
        logger.opt(exception=True).warning(f"Hook HTTP request failed: {error}")

        return 1, "", f"{type(error).__name__}: {error}"


def _apply_output(
    *,
    code: int,
    stdout: str,
    stderr: str,
    outcome: HookOutcome,
) -> None:
    """Apply one hook result to a combined outcome"""
    parsed: dict[str, Any] | None = None
    text = stdout.strip()

    if text.startswith("{"):
        try:
            value = json.loads(text)

            if isinstance(value, dict):
                parsed = value
        except json.JSONDecodeError:
            parsed = None

    if parsed is not None:
        decision = str(parsed.get("decision", "")).lower()
        reason = str(parsed.get("reason", "")).strip()

        if decision == "block":
            outcome.blocked = True

            if reason:
                outcome.block_reason = reason

        if parsed.get("continue") is False:
            outcome.stop = True

        system_message = parsed.get("systemMessage")

        if isinstance(system_message, str) and system_message.strip():
            outcome.system_messages.append(system_message.strip())

        context = parsed.get("additionalContext")

        if isinstance(context, str) and context.strip():
            outcome.additional_context.append(context.strip())

        hook_specific_output = parsed.get("hookSpecificOutput")

        if isinstance(hook_specific_output, dict):
            hook_context = hook_specific_output.get("additionalContext")

            if isinstance(hook_context, str) and hook_context.strip():
                outcome.additional_context.append(hook_context.strip())

        return

    if code == 2:
        outcome.blocked = True
        message = stderr.strip() or text

        if message:
            outcome.block_reason = message

        return

    if code not in (0, 2):
        message = stderr.strip()

        if message:
            outcome.system_messages.append(f"Hook error: {message}")

        return

    if text:
        outcome.additional_context.append(text)


def run_hooks(
    event: str,
    *,
    payload: dict[str, Any] | None = None,
    working_dir: str | None = None,
) -> HookOutcome:
    """Execute all matching hooks for an event and return their combined outcome"""
    outcome = HookOutcome()

    try:
        from config.hooks import load_hooks

        configuration = load_hooks()
    except Exception as error:
        logger.opt(exception=True).warning(f"Hook configuration loading failed: {error}")

        return outcome

    matchers = configuration.get(event)

    if not matchers:
        return outcome

    if payload is None:
        payload = {}
    else:
        payload = dict(payload)

    payload.setdefault("event", event)
    tool_name = str(payload.get("tool_name", ""))
    raw_tool_input = payload.get("tool_input")

    if isinstance(raw_tool_input, dict):
        tool_input = raw_tool_input
    else:
        tool_input = {}

    payload_json = json.dumps(payload, ensure_ascii=False)

    for matcher in matchers:
        if not matcher_matches(matcher=matcher.matcher, tool_name=tool_name):
            continue

        for spec in matcher.hooks:
            try:
                spec.validate()
            except ValueError as error:
                logger.warning(f"Invalid hook specification skipped: {error}")

                continue

            if not if_matches(rule=spec.if_, tool_name=tool_name, tool_input=tool_input):
                continue

            if spec.is_async:
                _spawn_async(
                    spec=spec,
                    payload_json=payload_json,
                    working_dir=working_dir,
                )

                continue

            if spec.type == "http":
                code, stdout, stderr = _run_http_hook(spec=spec, payload_json=payload_json)
            else:
                code, stdout, stderr = _run_command_hook(
                    spec=spec,
                    payload_json=payload_json,
                    working_dir=working_dir,
                    event=event,
                )

            _apply_output(
                code=code,
                stdout=stdout,
                stderr=stderr,
                outcome=outcome,
            )

            if outcome.blocked:
                logger.info(
                    f"Hook blocked event={event} tool={tool_name}: {outcome.block_reason[:120]}"
                )

                return outcome

    return outcome


def _spawn_async(*, spec: HookSpec, payload_json: str, working_dir: str | None) -> None:
    """Start a hook in a background thread without waiting"""
    if spec.type == "http":
        thread = threading.Thread(
            target=_run_http_hook,
            kwargs={"spec": spec, "payload_json": payload_json},
            daemon=True,
        )
        thread.start()

        return

    def run_command_hook() -> None:
        """Run an asynchronous command hook and collect its process result"""
        command_working_dir = working_dir

        if command_working_dir is None:
            command_working_dir = str(BASE_DIR)

        process: subprocess.Popen[str] | None = None

        try:
            process = subprocess.Popen(
                args=spec.command,
                shell=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=command_working_dir,
                text=True,
            )
            process.communicate(input=payload_json, timeout=30)
        except subprocess.TimeoutExpired:
            if process is not None:
                process.kill()
                process.communicate()

            logger.warning("Asynchronous command hook timed out")
        except Exception as error:
            logger.opt(exception=True).warning(f"Asynchronous command hook failed: {error}")

    thread = threading.Thread(target=run_command_hook, daemon=True)
    thread.start()
