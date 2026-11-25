from __future__ import annotations

import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.infrastructure.persistence.atomic import atomic_write_bytes, atomic_write_json
from necli.infrastructure.persistence.session_journal import lock_file


def _read_source(*, root: Path, source: Path) -> bytes:
    """Read the resolved regular file without following a replaced POSIX path component"""
    components = source.relative_to(root).parts
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        with source.open(mode="rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or source.resolve(strict=True) != source:
                raise ValueError("Workflow source must be a regular .py file inside .necli/workflow")
            return stream.read()

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path=root.anchor, flags=directory_flags)
    try:
        for component in (*root.parts[1:], *components[:-1]):
            next_directory = os.open(path=component, flags=directory_flags, dir_fd=directory)
            os.close(directory)
            directory = next_directory

        descriptor = os.open(path=components[-1], flags=os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("Workflow source must be a regular .py file inside .necli/workflow")
            return stream.read()
    finally:
        os.close(directory)


@dataclass(frozen=True, slots=True)
class WorkflowSource:
    """Capture the exact bytes proposed for this invocation before permission is requested"""

    project: Path
    filename: Path
    content: bytes
    workflow_id: str | None = None


class WorkflowRepository:
    """Resolve source snapshots and serialize durable script registration"""

    def __init__(self, *, root: Path) -> None:
        """Bind the storage root without modifying it"""
        self.root = root

    def read(self, *, reference: str, working_directory: Path) -> WorkflowSource:
        """Resolve a registered ID or a canonical project source path"""
        project = working_directory.resolve(strict=True)
        workflow_id = None

        if re.fullmatch(pattern=r"wf-[0-9a-f]{16}", string=reference):
            workflow_id = reference
            manifest = self.root / workflow_id / "manifest.json"

            try:
                record = json.loads(s=manifest.read_text(encoding="utf-8"))
            except FileNotFoundError as error:
                raise ValueError(f"Unknown workflow ID: {workflow_id}") from error

            path = Path(record["source_path"])
            root = next((parent for parent in path.parents
                         if parent.name == "workflow" and parent.parent.name == ".necli"), None)
        else:
            root = project / ".necli" / "workflow"
            path = project / reference

            if path.suffix != ".py":
                raise ValueError("Expected a workflow ID or a .py file inside .necli/workflow")

        source = path.resolve()

        if (root is None or root.resolve() != root or not source.is_relative_to(root) or source.suffix != ".py"
                or (workflow_id is not None and source != path)):
            raise ValueError("Workflow path must stay inside the project's .necli/workflow directory")

        try:
            content = _read_source(root=root, source=source)
        except OSError as error:
            raise ValueError(f"Cannot read workflow source {source}: {error.strerror}") from error

        return WorkflowSource(project=project, filename=source, content=content, workflow_id=workflow_id)

    def register(self, *, source: WorkflowSource) -> str:
        """Reuse the canonical source identity and atomically replace changed bytes"""
        self.root.mkdir(parents=True, exist_ok=True)

        with lock_file(path=self.root / ".registration.lock"):
            workflow_id = source.workflow_id

            if workflow_id is None:
                for manifest in self.root.glob(pattern="wf-*/manifest.json"):
                    record = json.loads(s=manifest.read_text(encoding="utf-8"))

                    if record["source_path"] == str(source.filename):
                        workflow_id = record["workflow_id"]
                        break

            if workflow_id is not None:
                destination = self.root / workflow_id / "workflow.py"

                if not destination.is_file() or destination.read_bytes() != source.content:
                    atomic_write_bytes(path=destination, data=source.content)

                return workflow_id

            workflow_id = f"wf-{uuid.uuid4().hex[:16]}"
            directory = self.root / workflow_id
            directory.mkdir()
            atomic_write_bytes(path=directory / "workflow.py", data=source.content)
            atomic_write_json(path=directory / "manifest.json", data={"workflow_id": workflow_id, "source_path": str(source.filename)})
            return workflow_id


class WorkflowRunStore:
    """Persist run metadata and finished tasks independently of subagent archives"""

    def __init__(self, *, directory: Path, workflow_id: str, run_id: str, source: WorkflowSource) -> None:
        """Write the running record before starting the interpreter"""
        self.run_directory = directory
        self.progress_path = directory / "progress.md"
        self.shared_path = directory / "shared.md"
        self.tasks: dict[int, tuple[str, SubagentTask, dict]] = {}
        self.results: dict[int, SubagentResult] = {}
        directory.mkdir(parents=True)
        (directory / "tasks").mkdir()
        self.metadata = {
            "workflow_id": workflow_id, "run_id": run_id, "project": str(source.project),
            "started_at": datetime.now(tz=timezone.utc).isoformat(), "finished_at": None,
            "status": "running", "script_sha256": sha256(source.content).hexdigest(),
        }
        self.report_path = directory / "run.json"
        atomic_write_json(path=self.report_path, data=self.metadata)

    def append_task(self, *, index: int, task_id: str, task: SubagentTask, dependencies: dict) -> None:
        """Register immutable metadata needed to archive the eventual result"""
        self.tasks[index] = (task_id, task, dependencies)

    def result_payload(self, *, result: SubagentResult) -> dict:
        """Use the same structured result in the SDK and the durable report"""
        task_id, task, _ = self.tasks[result.task_index]
        return {
            "task_id": task_id, "status": result.status, "report": result.response, "error": result.error,
            "verdict": result.verdict, "criterion_results": result.criterion_results, "acceptance": task.acceptance,
            "files_changed": result.files_changed, "changed_ranges": result.changed_ranges,
            "branch": result.branch, "worktree_path": result.worktree_path, "commit_sha": result.commit_sha,
            "commits_count": result.commits_count, "diff_stat": result.diff_stat, "has_changes": result.has_changes,
        }

    async def append(self, *, result: SubagentResult) -> None:
        """Write a durable worker record before returning its result to Python"""
        task_id, task, dependencies = self.tasks[result.task_index]
        atomic_write_json(path=self.run_directory / "tasks" / f"{task_id}.json", data={
            **self.result_payload(result=result), **dependencies, "role": task.role, "preset": task.preset,
            "phase": task.phase, "phase_index": task.phase_index, "brief": task.brief, "label": task.label,
            "model": result.model_label, "iterations": result.iterations, "elapsed": result.elapsed,
        })
        self.results[result.task_index] = result

    def finish(self, *, status: str, summary: object, error: str | None, git: dict | None) -> None:
        """Atomically publish the final run state"""
        self.metadata.update(status=status, summary=summary, error=error, git=git,
                             finished_at=datetime.now(tz=timezone.utc).isoformat())
        atomic_write_json(path=self.report_path, data=self.metadata)
