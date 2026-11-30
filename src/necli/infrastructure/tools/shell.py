from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from necli.application.workspace_context import sandbox_roots
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.background import BackgroundProcessControl
from necli.core.ports.cancellation import CancellationSource
from necli.infrastructure.configuration.logger import debug, logger
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.infrastructure.tools.runtime.sandbox import sandbox_shell_args
from necli.infrastructure.tools.shell_process import (
    attach_windows_job,
    close_windows_job,
    resume_windows_process,
    shell_process_args,
    terminate_process_tree,
    windows_suspended_creation_flags,
)

_FOREGROUND_TIMEOUT_SECONDS = 60
SUBAGENT_FOREGROUND_TIMEOUT_SECONDS = 300

def shell_environment(working_dir: str) -> dict[str, str]:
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


def _is_file_write_via_shell(command: str) -> str | None:
    """Return native-tool guidance when a shell command writes files through cat or tee"""
    unquoted_command = _strip_quoted(command=command)
    # Match cat or tee commands that open a heredoc with an optionally quoted delimiter
    if re.search(
        pattern=r"(?:cat|tee)\s+.*?<<\s*[\'\"]?\w+[\'\"]?",
        string=unquoted_command,
        flags=re.DOTALL,
    ):
        return (
            "REJECTED: Do not use heredoc (<<EOF) to write files. "
            "Use the native create_file tool instead"
        )

    # Match cat followed by a direct output redirection operator
    if re.search(pattern=r"cat\s+>", string=unquoted_command):
        return "REJECTED: Do not use 'cat >' to write files. Use the create_file tool instead"

    # Match tee at command start or after a separator, with optional flags and an output target
    if re.search(
        pattern=r"(?:^|\||&&|;)\s*tee\b(?:\s+-\w+)*\s+\S",
        string=unquoted_command,
    ):
        return "REJECTED: Do not use 'tee' to write files. Use the create_file tool instead"

    if sys.platform == "win32" and (
        re.search(
            pattern=r"(?i)(?:\bset-content\b|\badd-content\b|\bout-file\b|\bnew-item\b|\bclear-content\b)\s+",
            string=unquoted_command,
        )
        or re.search(pattern=r"(?<![<>])>{1,2}\s*\S", string=unquoted_command)
    ):
        return "REJECTED: Do not write files through PowerShell shell commands. Use the create_file tool instead"

    return None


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
        return "Blocked sudo command. Use tools directly without sudo"

    if sys.platform == "win32":
        if re.search(pattern=r"(?i)\b(format|diskpart|bcdedit|cipher\s+/w)\b", string=command):
            return "Blocked destructive Windows system command"

        if re.search(pattern=r"(?i)\b(remove-item|rmdir|rd|del|erase|rm)\b[^\n;&|]*(?:[a-z]:[\\/](?:\*|(?=[\s'\";]|$))|\\\\[^\\\s]+\\[^\\\s]+\\\*)", string=command):
            return "Blocked destructive Windows root deletion command"

    return None


def _terminate_process_group(
    process: subprocess.Popen,
    *,
    force: bool = False,
) -> None:
    """Terminate a foreground shell and every child process in its process group."""
    try:
        terminate_process_tree(process=process, force=force)
    except ProcessLookupError:
        return


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the command's destructive risk for generic permission handling"""
    command = call.args["command"]
    # Match destructive shell operations that include recursive deletion, disk writes, privilege escalation, and irreversible system changes.
    danger_pattern = r"""(?xi)\b rm\s+(-\w*\s+)*-\w*[rf] | \bshred\b | \bmkfs | \bdd\s+if= | \bfdisk\b | :\(\)\s*\{ | \bchmod\s+-?R?\s*777 | \bchown\s+-R\b | >\s*/dev/(sd|nvme|disk) | \bkill\s+-9\b | \bpkill\b | \bkillall\b | \bsudo\b | \bsu\s+-\b | \bgit\s+(push\s+.*--force|reset\s+--hard|clean\s+-\w*[fd]) | \b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|)sh | \bshutdown\b | \breboot\b | \bsystemctl\s+(stop|disable|mask)\b | \bdocker\s+(rm|rmi|system\s+prune)\b | \bnpm\s+publish\b | \bDROP\s+(TABLE|DATABASE)\b | \bTRUNCATE\s+TABLE\b | \bhistory\s+-c\b | \bcrontab\s+-r\b"""
    destructive = bool(re.search(pattern=danger_pattern, string=command))

    if sys.platform == "win32" and re.search(
        pattern=r"(?i)\b(format|diskpart|bcdedit|remove-item|rmdir|rd|del|erase|stop-process|taskkill|clear-disk|initialize-disk|format-volume)\b|\bcipher\s+/w\b",
        string=command,
    ):
        destructive = True

    risk_level = "read_only"
    risk_facts: tuple[str, ...] = ()

    if destructive:
        risk_level = "destructive"
        risk_facts = ("Command may perform a destructive or privileged operation",)

    return PermissionRequest(
        risk=RiskAssessment(level=risk_level, facts=risk_facts),
        operation=call.tool_name,
        resources=(command,),
        parameters={"command": command, "background": call.args["background"]},
    )


def execute_shell(*, call: ToolCall, background: BackgroundProcessControl, working_directory: Path, cancel_source: CancellationSource | None, foreground_timeout_seconds: float) -> ToolResult:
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
            name=call.tool_name, status="error", output=file_write_hint,
            exit_code=-1, command=command,
        )

    working_dir = str(working_directory)
    roots = sandbox_roots()
    argv = None

    if roots is None or any(working_directory.resolve().is_relative_to(root) for root in roots):
        env = shell_environment(working_dir=working_dir)
    else:
        env = {"PATH": os.defpath}

    if roots is not None:
        argv = sandbox_shell_args(command=command, working_directory=working_directory, roots=roots, env=env)
        env = {}

    if call.args["background"]:
        job_id = background.start_background(
            command=command,
            cwd=working_dir,
            env=env,
            source_tool_call_id=call.id,
            argv=argv,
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
            result_kind="process",
            data={"background_task_id": job_id},
            effects=(ResourceEffect(kind="process", resource=job_id),),
        )

    # Run the foreground command as a hidden managed job so external cancellation can stop its process.
    foreground_timeout = foreground_timeout_seconds
    cancel_scope = cancel_source
    if cancel_scope is not None:
        job_id = background.start_background(
            command=command,
            cwd=working_dir,
            env=env,
            visible=False,
            deliver_result=False,
            timeout=foreground_timeout,
            argv=argv,
        )
        cancel_scope.bind_job(job_id=job_id)
        try:
            result = background.wait_background_result(job_id=job_id)
            result.name = call.tool_name
            result.result_kind = "process"
            result.effects = (ResourceEffect(kind="process", resource=job_id),)
            return result
        finally:
            cancel_scope.clear_job(job_id=job_id)

    debug(event_name="tool.shell.start", command=command[:100], cwd=working_dir)

    if argv is None:
        shell_command, use_shell = shell_process_args(command=command)
    else:
        shell_command, use_shell = argv, False

    run_kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": working_dir,
        "env": env,
    }
    if sys.platform != "win32":
        run_kwargs["start_new_session"] = True

        if use_shell:
            run_kwargs["executable"] = "/bin/bash"
    else:
        run_kwargs["creationflags"] = windows_suspended_creation_flags()

    try:
        process = subprocess.Popen(args=shell_command, shell=use_shell, **run_kwargs)
        if sys.platform == "win32":
            attach_windows_job(process=process)
            process._necli_suspended = True
            resume_windows_process(process=process)
        try:
            stdout, stderr = process.communicate(timeout=foreground_timeout)
        except subprocess.TimeoutExpired:
            _terminate_process_group(process=process)
            try:
                partial_stdout, partial_stderr = process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                _terminate_process_group(process=process, force=True)
                try:
                    partial_stdout, partial_stderr = process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    partial_stdout, partial_stderr = "", ""

            logger.warning(
                f"Shell timed out after {foreground_timeout} seconds: {command[:200]!r}"
            )
            if foreground_timeout_seconds == SUBAGENT_FOREGROUND_TIMEOUT_SECONDS:
                parts: list[str] = [
                    f"Command exceeded the {foreground_timeout}s foreground timeout and was killed"
                ]
            else:
                parts: list[str] = [
                    (
                        f"Command exceeded the {foreground_timeout}s foreground timeout and was killed. "
                        "Rerun it with background=true for long-running tasks"
                    )
                ]
            if partial_stdout:
                parts.append(f"[partial stdout]\n{partial_stdout}")
            if partial_stderr:
                parts.append(f"[partial stderr]\n{partial_stderr}")
            return ToolResult(
                name=call.tool_name,
                status="error",
                output="\n".join(parts),
                exit_code=-1,
                command=command,
                result_kind="process",
                effects=(ResourceEffect(kind="process", resource=str(process.pid)),),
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
            result_kind="process",
            effects=(ResourceEffect(kind="process", resource=str(process.pid)),),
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
    finally:
        if "process" in locals() and process is not None:
            close_windows_job(process=process)


class ShellTool:
    """Execute shell commands with explicit process ownership and run state"""

    def __init__(self, *, background: BackgroundProcessControl, foreground_timeout_seconds: float = _FOREGROUND_TIMEOUT_SECONDS) -> None:
        """Store process control and the foreground timeout policy"""
        self.background = background
        self.foreground_timeout_seconds = foreground_timeout_seconds

    def execute(self, *, call: ToolCall, working_directory: Path, cancel_source: CancellationSource | None) -> ToolResult:
        """Execute one command in the supplied run directory and cancellation scope"""
        return execute_shell(
            call=call, background=self.background, working_directory=working_directory,
            cancel_source=cancel_source, foreground_timeout_seconds=self.foreground_timeout_seconds,
        )


def execute_unbound_shell(*, call: ToolCall) -> ToolResult:
    """Reject execution without composed process control"""
    raise RuntimeError(f"Tool '{call.tool_name}' requires injected process control")


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="shell",
        description="Run a shell command",
        input_schema={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Shell command",
                },
                "background": {
                    "type": "boolean",
                    "description": "Run the command in the background for heavy/long tasks",
                    "default": False,
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT, AgentMode.SWARM}),
            scheduling="serial",
            stream_phase="inline",
            background_capable=True,
            read_only=False,
            allowed_roles=frozenset({"implement", "verify", "merge"}),
        ),
        category="process",
        result_kind="process",
        nonblank_arguments=("command",),
    ),
    handler=execute_unbound_shell,
    permission_assessor=assess_permission,
)
