from __future__ import annotations

import asyncio
import inspect
import json
import socket
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from types import ModuleType
from typing import Literal


class WorkflowFailed(RuntimeError):
    """Stop the workflow and preserve its completed reports"""


@dataclass(frozen=True, slots=True, kw_only=True)
class Agent:
    """Describe a reusable worker profile without starting a worker"""

    role: str = "implement"
    model: str = "default"
    provider: str = "default"
    effort: str = "default"


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskResult:
    """Expose the worker outcome and its independent verification verdict"""

    task_id: str
    status: Literal["ok", "error", "skipped", "cancelled"]
    report: str
    error: str | None
    verdict: Literal["pass", "fail", "inconclusive"] | None
    criterion_results: dict[str, str]
    acceptance: tuple[str, ...]
    files_changed: tuple[str, ...]
    changed_ranges: dict[str, tuple[str, ...]]
    branch: str | None
    worktree_path: str | None
    commit_sha: str | None
    commits_count: int
    diff_stat: str
    has_changes: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Task:
    """Describe a single independent worker invocation"""

    agent: Agent
    label: str
    prompt: str
    acceptance: Sequence[str] = ()
    code: bool = False
    depends_on: Sequence[TaskResult] = ()
    workspace_from: Sequence[TaskResult] = ()

    def _request(self) -> dict:
        """Convert Python objects to the worker task and reference contracts"""
        return {
            "task": {**asdict(obj=self.agent), "label": self.label, "prompt": self.prompt,
                     "acceptance": list(self.acceptance), "code": self.code},
            "depends_on": [result.task_id for result in self.depends_on],
            "workspace_from": [result.task_id for result in self.workspace_from],
        }


@dataclass(frozen=True, slots=True)
class _Completion:
    """Carry a summary and the explicitly selected publication references"""

    publish: tuple[str, ...]
    summary: object


class _Phase:
    """Own the lifetime of a named, sequential phase"""

    def __init__(self, *, workflow: Workflow, name: str, brief: str) -> None:
        """Record the phase description until context entry"""
        self._workflow = workflow
        self._name = name
        self._brief = brief
        self._phase_id: int | None = None

    async def __aenter__(self) -> _Phase:
        """Enter the phase under host-side sequencing control"""
        await self._workflow._apply_configuration()
        self._phase_id = await self._workflow._request(op="begin", name=self._name, brief=self._brief)
        return self

    async def __aexit__(self, *_exception) -> None:
        """Close the phase and release the workflow for the next one"""
        await self._workflow._request(op="end", phase=self._phase_id)
        self._phase_id = None

    async def run(self, *, task: Task) -> TaskResult:
        """Run one worker in the current phase"""
        return (await self.parallel(tasks=(task,)))[0]

    async def parallel(self, *, tasks: Sequence[Task]) -> list[TaskResult]:
        """Run an ordered batch of independent workers in the current phase"""
        records = await self._workflow._request(op="tasks", phase=self._phase_id, tasks=[task._request() for task in tasks])
        return [TaskResult(**{
            **record, "acceptance": tuple(record["acceptance"]),
            "files_changed": tuple(record["files_changed"]),
            "changed_ranges": {path: tuple(ranges) for path, ranges in record["changed_ranges"].items()},
        }) for record in records]


class Workflow:
    """Control a single hosted workflow from an asynchronous Python entry point"""

    def __init__(self, *, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Bind the private request channel for the current run"""
        self._reader = reader
        self._writer = writer
        self._pending = False
        self._configured = False
        self._settings: dict = {"isolate": False}

    def configure(self, *, isolate: bool = False, start_from: Literal["latest", "working"] | None = None) -> None:
        """Set run-wide workspace settings before the first phase"""
        if self._configured:
            raise ValueError("Configure the workflow before its first phase")

        self._settings = {"isolate": isolate}
        if start_from is not None:
            self._settings["start_from"] = start_from

    async def _apply_configuration(self) -> None:
        """Send the workspace settings before opening the first phase"""
        if not self._configured:
            await self._request(op="configure", **self._settings)
            self._configured = True

    def phase(self, *, name: str, brief: str = "") -> _Phase:
        """Create an async context manager for a named phase"""
        return _Phase(workflow=self, name=name, brief=brief)

    def complete(self, *, publish: Sequence[TaskResult] = (), summary: object = None) -> _Completion:
        """Select committed implementation results to publish after Python exits"""
        return _Completion(publish=tuple(item.task_id for item in publish), summary=summary)

    async def _request(self, *, op: str, **payload):
        """Exchange one ordered RPC message, keeping stdout and stderr out of the protocol"""
        if self._pending:
            raise ValueError("Concurrent SDK calls are not supported; use phase.parallel")

        self._pending = True
        try:
            self._writer.write(json.dumps(obj={"op": op, **payload}, allow_nan=False).encode() + b"\n")
            await self._writer.drain()
            response = await self._reader.readline()
            if not response:
                raise WorkflowFailed("Workflow host closed the connection")

            envelope = json.loads(s=response)
            if "error" in envelope:
                raise ValueError(envelope["error"])

            return envelope["value"]
        finally:
            self._pending = False


async def _run_child(*, port: int) -> None:
    """Execute the host's immutable source snapshot and return only a completion envelope"""
    token = sys.stdin.buffer.readline().strip()
    with socket.create_connection(address=("127.0.0.1", port)) as connection:
        connection.sendall(token + b"\n")
        reader, writer = await asyncio.open_connection(sock=connection, limit=32_000_000)
        workflow = Workflow(reader=reader, writer=writer)
        try:
            header = json.loads(s=await reader.readline())
            source = await reader.readexactly(header["size"])
            filename = header["filename"]
            module = ModuleType("__workflow__")
            module.__file__ = filename
            sys.modules[module.__name__] = module
            sys.argv[:] = [filename]
            exec(compile(source, filename, "exec"), module.__dict__)
            entry = getattr(module, "run", None)
            if not inspect.iscoroutinefunction(entry):
                raise WorkflowFailed("Workflow must define async def run(workflow)")

            try:
                inspect.signature(obj=entry).bind(workflow)
            except TypeError as error:
                raise WorkflowFailed("Workflow entry point must accept one workflow argument") from error

            outcome = await entry(workflow)
            if not isinstance(outcome, _Completion):
                outcome = _Completion(publish=(), summary=outcome)

            await workflow._request(op="finish", publish=outcome.publish, summary=outcome.summary)
        except Exception as error:
            message = str(error)
            if not isinstance(error, WorkflowFailed):
                message = f"{type(error).__name__}: {error}"
            await workflow._request(op="failed", message=message[:4000])
            if not isinstance(error, WorkflowFailed):
                raise
        finally:
            writer.close()
            await writer.wait_closed()
