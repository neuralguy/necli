"""Execute validated shell commands in foreground or managed background processes.

Functions:
    _utf8_env - Builds a UTF-8 child environment using the working directory virtual environment.
    _strip_quoted - Removes closed quoted literals before shell policy matching.
    _is_blocked - Returns the rejection message for a destructive or privileged command.
    _is_file_write_via_shell - Returns guidance when a command bypasses native file tools.
    _terminate_process_group - Stops a foreground shell and every process it started.
    execute_shell - Executes a validated shell command under safety and cancellation policies.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys

from agent.workspace import get_working_dir
from config.logger import debug, logger
from tools.runtime.background import start_background, wait_background_result
from tools.runtime.cancellation import current_cancellation_scope
from tools.runtime.models import ToolCall, ToolResult

_FOREGROUND_TIMEOUT_SECONDS = 60


def _utf8_env(working_dir: str) -> dict[str, str]:
    """Build a UTF-8 environment that activates a virtual environment in the working directory."""
    env = dict(os.environ)
    inherited_virtualenv = env.pop("VIRTUAL_ENV", None)
    path_parts = [entry for entry in env.get("PATH", "").split(sep=os.pathsep) if entry]
    if inherited_virtualenv:
        inherited_bindir = os.path.join(
            inherited_virtualenv,
            "Scripts" if sys.platform == "win32" else "bin",
        )
        inherited_norm = os.path.normcase(s=os.path.normpath(path=inherited_bindir))
        path_parts = [
            entry
            for entry in path_parts
            if os.path.normcase(s=os.path.normpath(path=entry)) != inherited_norm
        ]

    env["PATH"] = os.pathsep.join(path_parts)
    for name in (".venv", "venv"):
        virtualenv = os.path.join(working_dir, name)
        bindir = os.path.join(
            virtualenv,
            "Scripts" if sys.platform == "win32" else "bin",
        )
        if os.path.isdir(s=bindir):
            env["VIRTUAL_ENV"] = virtualenv
            bindir_norm = os.path.normcase(s=os.path.normpath(path=bindir))
            existing = [
                entry
                for entry in path_parts
                if os.path.normcase(s=os.path.normpath(path=entry)) != bindir_norm
            ]
            env["PATH"] = os.pathsep.join([bindir, *existing])
            break

    if sys.platform == "win32":
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
    else:
        env["LC_ALL"] = "C.UTF-8"
        env["LANG"] = "C.UTF-8"

    return env


def _strip_quoted(command: str) -> str:
    """Remove closed quoted literals while preserving unmatched input for fail-safe policy checks."""
    try:
        shlex.split(s=command, posix=True)
    except ValueError:
        return command

    # Match complete single-quoted or double-quoted shell literals, including multiline contents.
    return re.sub(
        pattern="'[^']*'|\"[^\"]*\"",
        repl="",
        string=command,
        flags=re.DOTALL,
    )


def _is_blocked(command: str) -> str | None:
    """Return an explanation when a command matches a destructive or privileged pattern."""
    lowered_command = command.lower()
    for blocked_command in (
        "rm -rf /*",
        "mkfs",
        "dd if=/dev/zero",
        ":(){ :|:& };:",
        "> /dev/sda",
    ):
        if blocked_command in lowered_command:
            return f"Blocked destructive command: '{blocked_command}'"

    # Match rm with recursive and force flags targeting the filesystem root.
    if re.search(
        pattern=r"\brm\b\s+.*?(?:-rf|-r\s+-f)\s+/(?:\s|$|[;&|>`\n#])",
        string=command,
        flags=re.IGNORECASE,
    ):
        return "Blocked destructive command: 'rm -rf /'"

    # Match sudo at command start or after a shell command separator.
    if re.search(
        pattern=r"(?:^|[;&|`\n(])\s*sudo\b",
        string=_strip_quoted(command=command),
        flags=re.IGNORECASE,
    ):
        return "Blocked sudo command. Use necli tools directly without sudo."

    return None


def _is_file_write_via_shell(command: str) -> str | None:
    """Return native-tool guidance when a shell command writes files through cat or tee."""
    unquoted_command = _strip_quoted(command=command)
    # Match cat or tee commands that open a heredoc with an optionally quoted delimiter.
    if re.search(
        pattern=r"(?:cat|tee)\s+.*?<<\s*[\'\"]?\w+[\'\"]?",
        string=unquoted_command,
        flags=re.DOTALL,
    ):
        return (
            "REJECTED: Do not use heredoc (<<EOF) to write files. "
            "Use the native create_file tool instead."
        )

    # Match cat followed by a direct output redirection operator.
    if re.search(pattern=r"cat\s+>", string=unquoted_command):
        return "REJECTED: Do not use 'cat >' to write files. Use the create_file tool instead."

    # Match tee at command start or after a separator, with optional flags and an output target.
    if re.search(
        pattern=r"(?:^|\||&&|;)\s*tee\b(?:\s+-\w+)*\s+\S",
        string=unquoted_command,
    ):
        return "REJECTED: Do not use 'tee' to write files. Use the create_file tool instead."

    return None


def _terminate_process_group(
    process: subprocess.Popen,
    *,
    force: bool = False,
) -> None:
    """Terminate a foreground shell and every child process in its process group."""
    try:
        if sys.platform != "win32":
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        elif force:
            process.kill()
        else:
            process.terminate()
    except ProcessLookupError:
        return


def execute_shell(call: ToolCall) -> ToolResult:
    """Execute a validated shell command under safety, timeout, and cancellation policies."""
    command = call.args["command"]
    blocked = _is_blocked(command=command)
    if blocked is not None:
        return ToolResult(
            name=call.tool_name,
            status="error",
            output=blocked,
            exit_code=-1,
            command=command,
        )

    file_write_hint = _is_file_write_via_shell(command=command)
    if file_write_hint is not None:
        return ToolResult(
            name=call.tool_name,
            status="error",
            output=file_write_hint,
            exit_code=-1,
            command=command,
        )

    working_dir = get_working_dir()
    env = _utf8_env(working_dir=working_dir)
    if call.args["background"]:
        job_id = start_background(
            command=command,
            cwd=working_dir,
            env=env,
            source_tool_call_id=call.id,
        )
        return ToolResult(
            name=call.tool_name,
            status="ok",
            output=json.dumps(
                {"task_id": job_id, "status": "running"},
                ensure_ascii=False,
            ),
            exit_code=0,
            command=command,
        )

    # Run the foreground command as a hidden managed job so external cancellation can stop its process.
    cancel_scope = current_cancellation_scope()
    if cancel_scope is not None:
        job_id = start_background(
            command=command,
            cwd=working_dir,
            env=env,
            visible=False,
            deliver_result=False,
            timeout=_FOREGROUND_TIMEOUT_SECONDS,
        )
        cancel_scope.bind_job(job_id=job_id)
        try:
            result = wait_background_result(job_id=job_id)
            result.name = call.tool_name
            return result
        finally:
            cancel_scope.clear_job(job_id=job_id)

    debug(event_name="tool.shell.start", command=command[:100], cwd=working_dir)
    run_kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "cwd": working_dir,
        "env": env,
    }
    if sys.platform != "win32":
        run_kwargs["executable"] = "/bin/bash"
        run_kwargs["start_new_session"] = True

    try:
        process = subprocess.Popen(args=command, shell=True, **run_kwargs)
        try:
            stdout, stderr = process.communicate(timeout=_FOREGROUND_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _terminate_process_group(process=process)
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                _terminate_process_group(process=process, force=True)
                process.communicate()

            logger.warning(
                f"Shell timed out after {_FOREGROUND_TIMEOUT_SECONDS} seconds: {command[:200]!r}"
            )
            return ToolResult(
                name=call.tool_name,
                status="error",
                output=f"Timeout: {_FOREGROUND_TIMEOUT_SECONDS}s",
                exit_code=-1,
                command=command,
            )

        debug(
            event_name="tool.shell.end",
            exit_code=process.returncode,
            stdout_len=len(stdout),
            stderr_len=len(stderr),
        )
        parts: list[str] = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append(f"[stderr]\n{stderr}")

        return ToolResult(
            name=call.tool_name,
            status="ok" if process.returncode == 0 else "error",
            output="\n".join(parts) if parts else "(no output)",
            exit_code=process.returncode,
            command=command,
        )
    except Exception as error:
        logger.opt(exception=True).warning(f"shell crashed: {error}")
        return ToolResult(
            name=call.tool_name,
            status="error",
            output=f"Error: {error}",
            exit_code=-1,
            command=command,
        )
