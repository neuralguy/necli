from __future__ import annotations

import asyncio
import json
import marshal
import os
import secrets
import subprocess
import sys
from pathlib import Path

import necli.workflow as sdk
from necli.infrastructure.tools.shell_process import (
    attach_windows_job,
    close_windows_job,
    resume_windows_process,
    terminate_process_tree,
    windows_suspended_creation_flags,
)


def _python_environment() -> dict[str, str]:
    """Pass only basic OS, locale and temporary-directory settings to Python"""
    return {
        **{key: value for key, value in os.environ.items() if key.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
        }},
        "PYTHONHASHSEED": "0",
    }


async def run_python(*, source, directory: Path, dispatch) -> None:
    """Run the approved snapshot in an owned Python process and drain its RPC handler"""
    env = _python_environment()
    spec = sdk.__spec__
    code = None
    if spec is not None and hasattr(spec.loader, "get_code"):
        code = spec.loader.get_code(spec.name)
    if code is None:
        raise RuntimeError("Could not load the Python workflow SDK")

    bootstrap = (
        "import sys; sys.path.pop(0)\n"
        "import asyncio,marshal,sys,types\n"
        "package=types.ModuleType('necli'); package.__path__=[]; sys.modules['necli']=package\n"
        "sdk=types.ModuleType('necli.workflow'); sys.modules[sdk.__name__]=sdk; package.workflow=sdk\n"
        "size=int(sys.stdin.buffer.readline()); exec(marshal.loads(sys.stdin.buffer.read(size)),sdk.__dict__)\n"
        "sys.path.append('')\n"
        "asyncio.run(sdk._run_child(port=int(sys.argv[1])))\n"
    )
    token = secrets.token_hex(32).encode()
    handler: asyncio.Task | None = None
    clients: set[asyncio.Task] = set()
    channel_error: Exception | None = None

    async def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Authenticate one run-owned RPC connection and dispatch ordered requests"""
        nonlocal handler, channel_error
        client = asyncio.current_task()
        clients.add(client)
        try:
            identity = await asyncio.wait_for(reader.readline(), timeout=5)
            if handler is not None or not secrets.compare_digest(identity.rstrip(b"\n"), token):
                return

            handler = client
            header = {"size": len(source.content), "filename": str(source.filename)}
            writer.write(json.dumps(obj=header).encode() + b"\n")
            writer.write(source.content)
            await writer.drain()
            while line := await reader.readline():
                try:
                    answer = {"value": await dispatch(request=json.loads(s=line))}
                except ValueError as error:
                    answer = {"error": str(error)}

                writer.write(json.dumps(obj=answer, allow_nan=False).encode() + b"\n")
                await writer.drain()
        except Exception as error:
            if handler is client:
                channel_error = error
        finally:
            clients.discard(client)
            writer.close()

    server = await asyncio.start_server(connected, host="127.0.0.1", port=0, limit=32_000_000)
    process = None
    try:
        port = server.sockets[0].getsockname()[1]
        flags = windows_suspended_creation_flags()
        with (directory / "stdout.log").open(mode="wb") as stdout, (directory / "stderr.log").open(mode="wb") as stderr:
            process = subprocess.Popen(
                [sys.executable, "-s", "-B", "-u", "-c", bootstrap, str(port)],
                cwd=source.project, env=env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                start_new_session=os.name != "nt", creationflags=flags,
            )
            process._necli_suspended = bool(flags)
            attach_windows_job(process=process)
            resume_windows_process(process=process)
            payload = marshal.dumps(code)
            await asyncio.to_thread(process.stdin.write, str(len(payload)).encode() + b"\n" + payload + token + b"\n")
            process.stdin.close()
            exit_code = await asyncio.to_thread(process.wait)

        if isinstance(channel_error, asyncio.TimeoutError):
            raise channel_error
        if channel_error is not None:
            raise RuntimeError(f"Workflow communication failed: {channel_error}") from channel_error
        if exit_code:
            raise RuntimeError(f"Python workflow exited with code {exit_code}; see stderr.log")
        if handler is None:
            raise RuntimeError("Python did not connect to the workflow host; see stderr.log")
    finally:
        server.close()
        if process is not None:
            try:
                terminate_process_tree(process=process, force=True)
                await asyncio.to_thread(process.wait)
            finally:
                process.stdin.close()
                close_windows_job(process=process)

        pending = tuple(clients)
        for client in pending:
            client.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await server.wait_closed()
