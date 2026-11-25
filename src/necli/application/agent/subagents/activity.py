import time
from copy import deepcopy
from dataclasses import asdict
from threading import RLock

from necli.core.models.agent_events import (
    SubagentProgressEvent,
    SubagentRunArchiveCompleted,
    SubagentRunFinished,
    SubagentRunStarted,
    SubagentWorkerRegistered,
)
from necli.core.models.archive import ArchivedMapping
from necli.core.models.events import AgentEvent
from necli.core.ports.cancellation import SubagentControlPort


class SubagentActivity:
    """Project delegation events into session-owned inspectable run state"""

    def __init__(self) -> None:
        """Initialize run ownership and synchronized event projection"""
        self._runs: dict[str, dict] = {}
        self._controls: dict[tuple[str, int], SubagentControlPort] = {}
        self._lock = RLock()
        self._session = None

    def bind_session(self, *, session) -> None:
        """Bind finished inspection archives to their application-owned session"""
        with self._lock:
            if self._session is session:
                return

            self._session = session
            self._runs = {run["id"]: run for run in session.task_runs}
            self._controls.clear()

    def emit(self, *, event: AgentEvent) -> None:
        """Update run and worker facts from lifecycle events"""
        with self._lock:
            if isinstance(event, SubagentRunStarted):
                workers = []

                for index, task in enumerate(event.tasks):
                    worker = asdict(obj=task)
                    worker.pop("preset_snapshot")
                    worker.update(index=index + 1, status="pending", model_label=event.model_labels[index], calls=[], started_at=None, finished_at=None, iteration=0, usage={}, output="")
                    workers.append(worker)
                    self._controls[(event.run_id, index)] = event.controls[index]

                if event.run_control is not None:
                    self._controls[(event.run_id, -1)] = event.run_control

                self._runs[event.run_id] = dict(id=event.run_id, name=event.name, phased=event.phased, status="running", started_at=time.time(), finished_at=None, workers=workers, results=[])
                return

            if isinstance(event, SubagentRunArchiveCompleted) and event.saved and self._session is not None:
                self._runs[event.run_id] = next(run for run in self._session.task_runs if run["id"] == event.run_id)
                return

            if not isinstance(event, (SubagentWorkerRegistered, SubagentProgressEvent, SubagentRunFinished)):
                return

            run = self._runs.get(event.run_id)

            if run is None:
                return

            if isinstance(event, SubagentRunFinished):
                run["status"] = "finished"
                run["finished_at"] = time.time()
                run["results"] = [asdict(obj=result) for result in event.results]

                for worker in run["workers"]:
                    if worker["status"] in {"pending", "queued", "running", "waiting"}:
                        worker["status"] = "cancelled"
                        worker["finished_at"] = run["finished_at"]

                for result in event.results:
                    worker = next(item for item in run["workers"] if item["index"] == result.task_index + 1)
                    worker["status"] = result.status
                    worker["output"] = result.response
                    worker["error"] = result.error

                for worker in run["workers"]:
                    control = self._controls[(event.run_id, worker["index"] - 1)]
                    worker["cancel_requested"] = control.cancel_requested
                    worker["in_tool_thread"] = control.in_tool_thread

                if self._session is not None:
                    self._session.pending_subagent_runs.setdefault(event.run_id, {})["task"] = run

                for worker in run["workers"]:
                    self._controls.pop((event.run_id, worker["index"] - 1))
                self._controls.pop((event.run_id, -1), None)

                return

            if isinstance(event, SubagentWorkerRegistered):
                worker = {}
                if event.task is not None:
                    worker = asdict(obj=event.task)
                    worker.pop("preset_snapshot")
                worker.update(index=event.index + 1, label=event.label, role=event.role, phase=event.phase, model_label=event.model_label, prompt=event.prompt, status="pending", calls=[], started_at=None, finished_at=None, iteration=0, usage={}, output="")
                run["workers"].append(worker)
                self._controls[(event.run_id, event.index)] = event.control
                return

            worker = next(item for item in run["workers"] if item["index"] == event.index + 1)

            if event.model_label:
                worker["model_label"] = event.model_label

            worker["iteration"] = max(worker["iteration"], event.iteration)

            if event.kind == "queued":
                worker["status"] = "queued"
            elif event.kind == "started":
                worker["status"] = "running"
                worker["started_at"] = time.time()
            elif event.kind == "waiting":
                worker["status"] = "waiting"
            elif event.kind == "resumed":
                worker["status"] = "running"
            elif event.kind == "chunk":
                worker["output"] = event.text
            elif event.kind == "usage":
                for key, value in (event.usage or {}).items():
                    if isinstance(value, (int, float)):
                        worker["usage"][key] = worker["usage"].get(key, 0) + value

            elif event.kind == "tool_started":
                worker["calls"].append(dict(call=asdict(obj=event.call), started_at=time.time(), finished_at=None, result=None))
            elif event.kind == "tool_finished":
                activity = next(item for item in reversed(worker["calls"]) if item["call"]["id"] == event.call.id and item["finished_at"] is None)
                activity.update(finished_at=time.time(), elapsed_seconds=event.elapsed, result=event.result.to_dict())
            elif event.kind in {"done", "error"}:
                worker.update(status=event.kind, finished_at=time.time(), elapsed_seconds=event.elapsed, output=event.text)

    def request_cancel(self, *, run_id: str, worker_index: int | None = None) -> bool | None:
        """Cancel active workers in one owned run or one public worker index"""
        with self._lock:
            run = self._runs.get(run_id)

            if run is None:
                return None

            if run["status"] == "finished":
                if worker_index is not None:
                    workers = run["workers"]

                    if not any(worker["index"] == worker_index for worker in workers):
                        return None

                return False

            if worker_index is None and (run_id, -1) in self._controls:
                return self._controls[(run_id, -1)].request_cancel()

            workers = run["workers"]

            if worker_index is not None:
                workers = [worker for worker in workers if worker["index"] == worker_index]

                if not workers:
                    return None

            requested = False

            for worker in workers:
                if worker["status"] in {"pending", "queued", "running", "waiting"}:
                    accepted = self._controls[(run_id, worker["index"] - 1)].request_cancel()
                    requested = accepted or requested

            return requested

    def snapshots(self, *, run_id: str | None = None, include_finished: bool = True) -> list[dict]:
        """Read isolated run snapshots with live cancellation and phase facts"""
        with self._lock:
            runs = []

            for owned in self._runs.values():
                if run_id is not None and owned["id"] != run_id:
                    continue

                if run_id is None and not include_finished and owned["status"] != "running":
                    continue

                if isinstance(owned, ArchivedMapping):
                    runs.append(owned.materialize())
                else:
                    runs.append(deepcopy(x=owned))

            for run in runs:
                phases = {}

                for worker in run["workers"]:
                    if run["status"] == "running":
                        control = self._controls[(run["id"], worker["index"] - 1)]
                        worker["cancel_requested"] = control.cancel_requested
                        worker["in_tool_thread"] = control.in_tool_thread
                    phase = worker.get("phase") or "default"
                    phases.setdefault(phase, []).append(worker)

                run["phases"] = []

                for name, workers in phases.items():
                    states = {worker["status"] for worker in workers}
                    status = "finished"

                    if states & {"running", "queued", "waiting"}:
                        status = "running"
                    elif "pending" in states:
                        status = "pending"
                    elif states & {"error", "failed", "cancelled"}:
                        status = "failed"

                    run["phases"].append(dict(name=name, status=status, workers=[worker["index"] for worker in workers]))

            return runs
