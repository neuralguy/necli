from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path

from necli.application.agent.subagent_api import (
    _ApiSubagentRunner,
    resolve_subagent_task_model,
    run_api_subagents,
)
from necli.application.agent.subagents.changes import TaskChanges
from necli.application.agent.subagents.integration_review import assess_integration_review
from necli.application.agent.subagents.scheduler import (
    MIN_SUBAGENT_NETWORK_TIMEOUT,
    SubagentScheduler,
)
from necli.application.model_request_scope import model_request_scope
from necli.application.model_routes import ModelRouteResolver
from necli.application.presets.service import AgentPresetService
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.application.prompts.runtime_events import runtime_user_message
from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.agent_events import SubagentProgressEvent, SubagentWorkerRegistered
from necli.core.models.subagents import SubagentResult, SubagentTask
from necli.core.models.workspace import WorkspaceHandoff, WorkspaceLease, WorkspaceSetupError
from necli.core.ports.cancellation import SubagentControlPort
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.events import EventSink
from necli.core.ports.model_access import ModelAccess
from necli.core.ports.subagents import SubagentStoreFactory
from necli.core.ports.tools import ToolCatalog, ToolExecutor
from necli.core.ports.workspace import WorkspaceProvisioner


class SubagentOrchestrator:
    """Coordinate auxiliary model loops with optional isolated workspaces"""

    def __init__(
        self, *, model: ModelSelection, working_dir: str, event_sink: EventSink,
        run_id: str, controls: list[SubagentControlPort], max_concurrency: int,
        provisioner: WorkspaceProvisioner, preset_service: AgentPresetService,
        scheduler: SubagentScheduler, store_factory: SubagentStoreFactory,
        model_access: ModelAccess, routes: ModelRouteResolver, providers: ProviderService,
        prompt_assembler_factory: Callable[..., PromptContextAssembler],
        prompt_builder: PromptBuilder, build_system_extension: Callable[..., tuple[str, ...]],
        catalog: ToolCatalog, executor_factory: Callable[..., ToolExecutor],
        foreground_timeout_seconds: float, diagnostics: DiagnosticSink, isolate: bool = False,
        start_from: str = "latest", aux_control_factory: Callable[[], SubagentControlPort] | None = None,
    ) -> None:
        """Store required prompt, execution, and run state collaborators"""
        self._model = model
        self._working_dir = working_dir
        self._event_sink = event_sink
        self._run_id = run_id
        self._controls = controls
        self._aux_control_factory = aux_control_factory or (lambda: controls[0])
        self._max_concurrency = max_concurrency
        self._provisioner = provisioner
        self._preset_service = preset_service
        self._scheduler = scheduler
        self._store_factory = store_factory
        self._diagnostics = diagnostics
        self._model_access = model_access
        self._routes = routes
        self._providers = providers
        self._prompt_assembler_factory = prompt_assembler_factory
        self._prompt_builder = prompt_builder
        self._build_system_extension = build_system_extension
        self._catalog = catalog
        self._executor_factory = executor_factory
        self._foreground_timeout_seconds = foreground_timeout_seconds
        self._isolate = isolate
        self._start_from = start_from
        self._handoff: WorkspaceHandoff | None = None
        self._base_sha: str | None = None
        self.run_dir: str | None = None
        self.merge_status: str = ""
        self._merge_transcripts: list[str] = []
        self._integration_leases: list[WorkspaceLease] = []
        self.integration_branch: str = ""
        self.integration_worktree: str = ""
        self.integration_review: str = ""
        self.integration_revision: str | None = None
        self._integration_slot = 1000
        self._next_worker_index = 0
        self._retained_worktrees: dict[str, dict[str, str]] = {}
        self._store = None
        self._task_leases: dict[int, WorkspaceLease] = {}
        self._proof = (
            f"Working directory: {Path(self._working_dir).absolute()}\n"
            f"Today's date: {datetime.now().strftime('%a %b %d %H:%M:%S %Y')}"
        )

    def _register_worker(self, *, worker: _ApiSubagentRunner, label: str, phase: str) -> None:
        """Give an automatic worker a unique visible slot before any model request."""
        self._event_sink.emit(event=SubagentWorkerRegistered(
            run_id=self._run_id, index=worker.index, label=label, role=worker.role,
            phase=phase, model_label=worker.model_id, prompt=worker.prompt[:12000],
            control=worker.control,
        ))
        self._event_sink.emit(event=SubagentProgressEvent(
            run_id=self._run_id, index=worker.index, kind="started", model_label=worker.model_id,
        ))

    def _finish_worker(self, *, worker: _ApiSubagentRunner, response: str = "", error: str = "") -> None:
        """Publish a terminal event after Git or review validation, not model text alone."""
        self._event_sink.emit(event=SubagentProgressEvent(
            run_id=self._run_id, index=worker.index, kind="error" if error else "done",
            text=error or response, model_label=worker.model_id,
        ))

    async def _create_workspace(self, *, slot: int, register: Callable[[WorkspaceLease], None],
                                base_sha: str | None = None) -> WorkspaceLease:
        """Record a Git checkout even if the workflow was cancelled while creating it"""
        job = asyncio.create_task(coro=asyncio.to_thread(
            self._provisioner.create_integration, working_directory=Path(self._working_dir), run_id=self._run_id,
            slot=slot, base_sha=base_sha or self._base_sha,
        ))

        try:
            lease = await asyncio.shield(arg=job)
        except asyncio.CancelledError:
            register(await job)
            raise

        register(lease)
        return lease

    async def _new_integration(self) -> WorkspaceLease:
        """Allocate a fresh integration branch, separate from all task and user branches."""
        self._integration_slot += 1
        return await self._create_workspace(slot=self._integration_slot, register=self._integration_leases.append)

    async def _run_bound_worker(self, *, worker: _ApiSubagentRunner, start: Callable[[], Awaitable[tuple[str, int, str | None]]]) -> tuple[str, int, str | None]:
        """Run one inline auxiliary worker as a task bound to its control"""
        job = asyncio.create_task(coro=start())
        worker.control.bind_task(task=job)

        try:
            return await job
        finally:
            worker.control.bind_task(task=None)

            if not job.done():
                job.cancel()

    async def _merge_branches(
        self, *, target: WorkspaceLease, sources: list[WorkspaceLease],
        results: list[SubagentResult], store, proof: str, phase: str = "Merge",
    ) -> None:
        """Let the merge worker run Git, then independently verify the resulting DAG."""
        if not sources:
            raise WorkspaceSetupError("No branches supplied to integration")
        worker = self._make_merge_runner(store=store, proof=proof)
        worker.working_dir = str(target.path.resolve())
        worker.lease = target
        worker.changes = TaskChanges(root=target.path)
        worker.prompt = self._merge_context(target=target, sources=sources, results=results)
        self._register_worker(worker=worker, label="Merge branches", phase=phase)
        try:
            async with model_request_scope(min_network_timeout=MIN_SUBAGENT_NETWORK_TIMEOUT):
                last_error = "No integrated commits"

                for attempt in range(4):
                    if worker.control.cancel_requested:
                        raise asyncio.CancelledError

                    if attempt == 0:
                        response, _iterations, error = await self._run_bound_worker(worker=worker, start=worker.run)
                    else:
                        worker.messages.append(runtime_user_message("integration_validation_failed", (
                            "Integration validation failed. Complete the pending merge in YOUR integration "
                            "worktree, using Git as needed. Do not touch the user checkout. "
                            f"Attempt {attempt}/3. Last error: {last_error}"
                        )))
                        response, _iterations, error = await self._run_bound_worker(worker=worker, start=worker._run_kernel)

                    self._merge_transcripts.append(
                        f"Integration branch {target.branch}, source branches "
                        f"{', '.join(source.branch for source in sources)}, attempt {attempt + 1}: "
                        f"{error or response or 'no response'}"
                    )

                    if error:
                        last_error = error
                        continue

                    try:
                        await asyncio.to_thread(self._provisioner.validate_integration, lease=target, predecessors=sources)
                        self._finish_worker(worker=worker, response=response)
                        return
                    except WorkspaceSetupError as exc:
                        last_error = str(exc)

                self._finish_worker(worker=worker, error=f"merge agent failed: {last_error}")
                raise WorkspaceSetupError(f"merge agent failed after 3 nudges: {last_error}")
        except asyncio.CancelledError:
            self._finish_worker(worker=worker, error="Merge was interrupted")
            raise

    async def _review_integration(
        self, *, target: WorkspaceLease, tasks: list[SubagentTask],
        results: list[SubagentResult], store, proof: str,
    ) -> tuple[bool, str]:
        """Review the merged *code* on a disposable branch, before handoff publication.

        This is a distinct final integration check, not the per-implementer verify
        layer. No changes made by this worker can enter the published branch.
        """
        self._integration_slot += 1
        review_lease = self._provisioner.create_integration_review(
            source=target, slot=self._integration_slot,
        )
        self._integration_leases.append(review_lease)
        criteria = tuple(
            (f"{index + 1}.{number}", criterion)
            for index, task in enumerate(tasks)
            if task.role in {"implement", "verify"}
            for number, criterion in enumerate(task.acceptance, start=1)
        )
        details = "\n".join(
            f"Task {index + 1} ({task.label or task.role}), acceptance: "
            + "; ".join(task.acceptance)
            + "\nChanged files: "
            + ", ".join(sorted(result.changed_ranges))
            for index, (task, result) in enumerate(zip(tasks, results))
            if task.role == "implement"
        )
        preset = self._preset_service.load(name="verify")

        if preset is not None and preset.path.parent != self._preset_service.repository.directory:
            preset = None

        preset_model = None
        preset_provider = None

        if preset is not None:
            preset_model = preset.model
            preset_provider = preset.provider

        provider_id, model_id = resolve_subagent_task_model(
            requested_model=None, requested_provider=None, preset_model=preset_model,
            preset_provider=preset_provider, role="verify", model_route=None,
            default_provider_id=self._model.provider_id, default_model_id=self._model.model_id,
            routes=self._routes, providers=self._providers,
        )
        control = self._aux_control_factory()
        index = self._next_worker_index
        self._next_worker_index += 1
        worker = _ApiSubagentRunner(
            index=index, role="verify", lease=review_lease, preset=preset,
            prompt=(
                "INTEGRATION REVIEW. Independently test the FINAL combined code in your "
                "assigned worktree. Focus on cross-component behavior and regressions "
                "introduced by integration, not the history of how branches were merged. "
                "Read the relevant changed files and run targeted integration/regression "
                "checks. Mark any untested criterion ❌. Do not modify code. "
                "Report evidence in CHECKED, GOAL, OUTSTANDING.\n" + details
            ),
            goal_items=criteria, provider_id=provider_id, model_id=model_id,
            proof=proof, event_sink=self._event_sink, run_id=self._run_id,
            control=control, project_root=self._working_dir,
            model_access=self._model_access,
            prompt_assembler=self._prompt_assembler_factory(),
            prompt_builder=self._prompt_builder,
            build_system_extension=self._build_system_extension,
            catalog=self._catalog,
            executor=self._executor_factory(control=control, role="verify", preset=preset),
            store=store, foreground_timeout_seconds=self._foreground_timeout_seconds,
            diagnostics=self._diagnostics, max_context_tokens=500_000,
            max_wall_sec=3600,
        )
        worker.emit_terminal_event = False
        self._register_worker(worker=worker, label="Integration verify", phase="Integration verify")
        report = ""
        try:
            async with model_request_scope(min_network_timeout=MIN_SUBAGENT_NETWORK_TIMEOUT):
                response, iterations, error = await self._run_bound_worker(worker=worker, start=worker.run)

            if error:
                report = f"review execution failed: {error}"
                passed = False
            else:
                passed, report = assess_integration_review(
                    response=response, criteria=criteria,
                    observed_checks=worker.observed_checks,
                )
            # The verifier may run commands, but cannot write to a branch which
            # will be handed to any other worker. Reject accidental writes even
            # when the LLM reports a successful check.
            if await asyncio.to_thread(self._provisioner.has_uncommitted_changes, lease=review_lease):
                passed = False
                report += "; review worktree was modified"
            self.integration_review = "ok" if passed else "failed"
            self._finish_worker(worker=worker, response=response, error="" if passed else report)
            self._write_integration_review(
                store=store, text=f"status: {self.integration_review}\nreason: {report}\n"
                f"model: {provider_id}/{model_id}\niterations: {iterations}\n"
                f"observed checks: {worker.observed_checks}\n\n{response}",
            )
            return passed, report
        except BaseException as exc:
            self.integration_review = "error"
            self._finish_worker(worker=worker, error=f"{type(exc).__name__}: {exc}")
            self._write_integration_review(
                store=store, text=f"status: error\nerror: {type(exc).__name__}: {exc}",
            )
            raise

    @staticmethod
    def _write_integration_review(*, store, text: str) -> None:
        directory = Path(store.run_directory) / "results"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "integration_verify.md").write_text(text, encoding="utf-8")

    async def _merge_final(
        self, *, eligible: list[WorkspaceLease], results: list[SubagentResult], store,
        proof: str, tasks: list[SubagentTask] | None = None, snapshots_only: bool = False,
        before_publish: Callable[[], None] | None = None,
    ) -> str:
        """Produce a clean integration branch without altering the user checkout."""
        if not eligible:
            return "merge: no committed implementation changes"
        if self._handoff is None:
            # Allow direct integration operations outside run() as well.
            self._handoff = self._provisioner.resolve_handoff(
                working_directory=Path(self._working_dir), start_from=self._start_from,
            )
            self._base_sha = self._handoff.base_sha
        target = await self._new_integration()
        if snapshots_only:
            self.integration_branch = target.branch
            self.integration_worktree = str(target.path)
        try:
            if snapshots_only:
                job = asyncio.create_task(coro=asyncio.to_thread(self._provisioner.inherit, lease=target, predecessors=eligible))

                try:
                    await asyncio.shield(arg=job)
                except asyncio.CancelledError:
                    await job
                    raise

                await asyncio.to_thread(self._provisioner.validate_integration, lease=target, predecessors=eligible)
            else:
                await self._merge_branches(
                    target=target, sources=eligible, results=results, store=store, proof=proof,
                    phase="Final merge",
                )
        except BaseException as exc:
            self._write_merge_log(store=store, lines=self._merge_transcripts)
            if not isinstance(exc, Exception):
                raise
            return (f"merge: failed in integration branch {target.branch}: {exc}; "
                    "user checkout unchanged; source branches retained")
        self.integration_branch = target.branch
        self.integration_worktree = str(target.path)
        if tasks is not None:
            try:
                approved, reason = await self._review_integration(
                    target=target, tasks=tasks, results=results, store=store, proof=proof,
                )
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    raise
                return (f"merge: not published; integration review error: {exc}; "
                        f"integration branch: {target.branch}; user checkout unchanged")
            if not approved:
                return (f"merge: not published; integration review failed: {reason}; "
                        f"integration branch: {target.branch}; "
                        f"review: {Path(store.run_directory) / 'results' / 'integration_verify.md'}; "
                        "user checkout unchanged")
        if before_publish is not None:
            await asyncio.sleep(0)
            before_publish()

        try:
            published = self._provisioner.publish_handoff(
                working_directory=Path(self._working_dir), lease=target,
                handoff=self._handoff,
            )
        except WorkspaceSetupError as exc:
            self._write_merge_log(store=store, lines=self._merge_transcripts)
            return (f"merge: not published; integration branch: {target.branch}; "
                    f"integration worktree: {target.path}; reason: {exc}")
        self.integration_revision = published
        self._write_merge_log(store=store, lines=self._merge_transcripts)
        return (f"merge: ok; published revision: {published[:12]}; "
                f"integration branch: {target.branch}; "
                f"integration worktree: {target.path}; "
                f"sources: {', '.join(lease.branch for lease in eligible)}; "
                + (f"integration review: {self.integration_review}; "
                   f"report: {Path(store.run_directory) / 'results' / 'integration_verify.md'}; "
                   if tasks is not None else "")
                + "user checkout unchanged")

    async def _merge_dependencies(
        self, *, sources: list[WorkspaceLease], results: list[SubagentResult], store,
        proof: str,
    ) -> WorkspaceLease:
        """Integrate explicit predecessors into a NEW branch for downstream work."""
        target = await self._new_integration()
        await self._merge_branches(
            target=target, sources=sources, results=results, store=store, proof=proof,
            phase="Dependency merge",
        )
        return target

    def _make_merge_runner(self, *, store, proof: str) -> _ApiSubagentRunner:
        """Run a merge worker with restricted Git access in its integration tree."""
        model = self._model
        control = self._aux_control_factory()
        index = self._next_worker_index
        self._next_worker_index += 1
        preset = self._preset_service.load(name="merge")

        if preset is not None and preset.path.parent != self._preset_service.repository.directory:
            preset = None

        preset_model = None
        preset_provider = None

        if preset is not None:
            preset_model = preset.model
            preset_provider = preset.provider

        provider_id, model_id = resolve_subagent_task_model(
            requested_model=None, requested_provider=None, preset_model=preset_model,
            preset_provider=preset_provider, role="merge", model_route=None, default_provider_id=model.provider_id,
            default_model_id=model.model_id, routes=self._routes, providers=self._providers,
        )
        worker = _ApiSubagentRunner(
            index=index, prompt="", provider_id=provider_id,
            model_id=model_id, proof=proof, event_sink=self._event_sink,
            run_id=self._run_id, control=control, lease=None, role="merge", preset=preset,
            project_root=self._working_dir, model_access=self._model_access,
            prompt_assembler=self._prompt_assembler_factory(),
            prompt_builder=self._prompt_builder,
            build_system_extension=self._build_system_extension,
            catalog=self._catalog, executor=self._executor_factory(control=control, role="merge", preset=preset),
            store=store, foreground_timeout_seconds=self._foreground_timeout_seconds,
            diagnostics=self._diagnostics, max_context_tokens=500_000,
            max_wall_sec=3600,
        )
        worker.emit_terminal_event = False
        return worker

    @staticmethod
    def _merge_context(
        *, target: WorkspaceLease, sources: list[WorkspaceLease], results: list[SubagentResult],
    ) -> str:
        """Supply explicit branch references and implementation reports to the merge agent."""
        reports = "\n".join(
            f"Task {result.task_index + 1} ({result.branch}): {result.response}\n"
            + "\n".join(f"{path}: {', '.join(ranges)}"
                        for path, ranges in result.changed_ranges.items())
            for result in results
        )
        branches = "\n".join(f"- {lease.branch}" for lease in sources)
        return (
            "Integrate ALL source branches into the NEW integration branch below. "
            "You own Git operations in this worktree, including merge and conflict resolution.\n"
            f"Integration branch: {target.branch}\n"
            f"Working directory: {target.path}\n"
            f"Source branches, in order:\n{branches}\n"
            "For each source run git merge --no-ff --no-edit <branch>. "
            "Resolve conflicts with patch_file; stage and commit using git add and git commit. "
            "Use Git only in this integration worktree. Never push, reset, checkout, rebase, "
            "delete branches or touch the user's workspace. At the end, every source "
            "must be an ancestor of HEAD, with no pending merge or working changes.\n"
            f"Implementation reports:\n{reports or 'Not available'}"
        )

    @staticmethod
    def _write_merge_log(*, store, lines: list[str]) -> None:
        """Keep merge transcripts outside the user's project directory."""
        if lines:
            directory = Path(store.run_directory) / "results"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "merge.md").write_text("\n\n".join(lines), encoding="utf-8")

    def _retain_workspace(self, *, lease: WorkspaceLease, kind: str, reason: str) -> None:
        """Record a recoverable checkout without touching its files or Git state."""
        self._retained_worktrees[str(lease.path)] = {
            "kind": kind, "path": str(lease.path), "branch": lease.branch,
            "reason": reason,
        }

    def _write_recovery_report(self) -> None:
        """Persist interrupted checkouts even when cancellation prevented task results."""
        if not self._retained_worktrees or self.run_dir is None:
            return
        try:
            directory = Path(self.run_dir)
            directory.mkdir(parents=True, exist_ok=True)
            checkouts = list(self._retained_worktrees.values())
            report = directory / "recovery.json"
            payload = {"run_id": self._run_id, "project": self._working_dir,
                       "retained_worktrees": checkouts}
            temporary = report.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(report)
            lines = ["# Subagent recovery", "", "Some isolated worktrees were retained to avoid losing changes.",
                     "Inspect and copy or commit needed changes before removing a worktree.",
                     "Do not run `git worktree remove --force` until you have recovered its files.", ""]
            for item in checkouts:
                lines.extend([f"## {item['kind']}: {item['branch']}",
                              f"- Path: `{item['path']}`", f"- Reason: {item['reason']}",
                              f"- Inspect: `git -C {shlex.quote(item['path'])} status --short`", ""])
            (directory / "RECOVERY.md").write_text("\n".join(lines), encoding="utf-8")
            self._diagnostics.record(
                level="warning", event_name="subagents.workspace.recovery_report",
                message="Subagent worktrees retained for manual recovery",
                values={"report": str(report), "count": len(checkouts)},
            )
        except Exception as error:
            # This is called from a cancellation cleanup path. Never replace
            # the original cancellation/error with a reporting failure.
            self._diagnostics.record(
                level="warning", event_name="subagents.workspace.recovery_report_failed",
                message="Could not write worktree recovery report",
                values={"error": str(error)},
            )

    def _release_if_clean(self, *, lease: WorkspaceLease, kind: str) -> None:
        """Never destroy uncommitted edits during cancellation or partial failure.

        Git branches preserve commits, but `worktree remove --force` discards
        unstaged, staged and untracked work. A cancelled workflow may have no
        results at all, so result.status is not a reliable cleanup signal.
        """
        try:
            if self._provisioner.has_uncommitted_changes(lease=lease):
                self._retain_workspace(lease=lease, kind=kind, reason="uncommitted changes")
                self._diagnostics.record(
                    level="warning", event_name="subagents.workspace.retained",
                    message="Preserving worktree with unfinished changes",
                    values={"kind": kind, "branch": lease.branch, "worktree": str(lease.path)},
                )
                return
        except Exception as error:
            self._retain_workspace(lease=lease, kind=kind, reason=f"inspection failed: {error}")
            # Inspection failure must not become irreversible data loss.
            self._diagnostics.record(
                level="warning", event_name="subagents.workspace.inspection_failed",
                message="Keeping worktree because clean state cannot be confirmed",
                values={"kind": kind, "branch": lease.branch, "error": str(error)},
            )
            return
        try:
            self._provisioner.release(lease=lease)
        except Exception as error:
            self._retain_workspace(lease=lease, kind=kind, reason=f"cleanup failed: {error}")
            self._diagnostics.record(
                level="warning", event_name="subagents.workspace.cleanup",
                message="Worktree cleanup failed",
                values={"kind": kind, "branch": lease.branch, "error": str(error)},
            )

    async def open(self, *, store, isolate: bool, start_from: str) -> None:
        """Open a dynamic worker session and pin its Git base before the first phase"""
        self._store = store
        self.run_dir = str(store.run_directory)
        self._isolate = isolate
        self._start_from = start_from

        if isolate:
            self._handoff = await asyncio.to_thread(
                self._provisioner.resolve_handoff, working_directory=Path(self._working_dir), start_from=start_from, require_existing=True,
            )
            self._base_sha = self._handoff.base_sha

    async def execute_phase(self, *, tasks: list[SubagentTask], controls: list[SubagentControlPort],
                            previous_tasks: tuple[SubagentTask, ...], previous_results: dict[int, SubagentResult],
                            workspace_from: dict[int, tuple[int, ...]]) -> list[SubagentResult]:
        """Run one batch with globally registered workers and explicit workspace sources"""
        offset = len(previous_tasks)
        self._next_worker_index = offset + len(tasks)
        leases: list[WorkspaceLease | None] = [None] * len(tasks)
        cached_results = {}

        for index, task in enumerate(tasks, start=offset):
            self._event_sink.emit(event=SubagentWorkerRegistered(
                run_id=self._run_id, index=index, label=task.label or "", role=task.role,
                phase=task.phase or "", model_label="", prompt=task.prompt[:12000], control=controls[index - offset], task=task,
            ))

        try:
            for local_index, task in enumerate(tasks):
                index = offset + local_index
                hit = self._store.lookup(index=index, task=task, settings=(self._isolate, self._start_from),
                                         base=self._base_sha or "", workspace_from=workspace_from[index])

                if hit is not None:
                    result, origin = hit

                    if self._isolate:
                        if not result.commit_sha or not await asyncio.to_thread(
                            self._provisioner.has_snapshot, working_directory=Path(self._working_dir),
                            base_sha=self._base_sha, snapshot_sha=result.commit_sha,
                        ):
                            hit = None
                        else:
                            lease = await self._create_workspace(slot=index, base_sha=result.commit_sha,
                                                                 register=partial(self._task_leases.__setitem__, index))
                            result = replace(result, branch=lease.branch, worktree_path=str(lease.path))

                    if hit is not None:
                        await self._store.append(result=result, cached_from=origin)
                        cached_results[index] = result
                        self._event_sink.emit(event=SubagentProgressEvent(
                            run_id=self._run_id, index=index, kind="done", text=result.response,
                            model_label=result.model_label,
                        ))
                        continue

                if self._isolate and all(previous_results[number - 1].status == "ok" for number in task.depends_on):
                    leases[local_index] = await self._create_workspace(slot=index, register=partial(self._task_leases.__setitem__, index))

            sources = {
                index: [self._snapshot(result=previous_results[source]) for source in indexes]
                for index, indexes in workspace_from.items()
            }
            return await self._execute_workers(
                tasks=tasks, controls=controls, leases=leases,
                previous_tasks=previous_tasks, previous_results=previous_results, workspace_sources=sources,
                cached_results=cached_results,
            )
        except WorkspaceSetupError as error:
            results = []
            for index, task in enumerate(tasks, start=offset):
                if index in cached_results:
                    results.append(cached_results[index])
                    continue

                result = SubagentResult(task_index=index, response="", error=str(error), status="error", phase=task.phase or "", label=task.label or "")
                if task.role == "verify" and task.schema is None:
                    result.verdict = "fail"
                self._event_sink.emit(event=SubagentProgressEvent(run_id=self._run_id, index=index, kind="error", text=result.error))
                await self._store.append(result=result)
                results.append(result)
            return results

    def _snapshot(self, *, result: SubagentResult) -> WorkspaceLease:
        """Pin a predecessor to its recorded checkpoint rather than its mutable HEAD"""
        return replace(self._task_leases[result.task_index], snapshot_sha=result.commit_sha or "")

    async def finalize(self, *, tasks: list[SubagentTask], results: list[SubagentResult],
                       before_publish: Callable[[], None]) -> str:
        """Integrate and independently review only the selected implementation snapshots"""
        if results:
            self.merge_status = await self._merge_final(
                eligible=[self._snapshot(result=result) for result in results],
                results=results, tasks=tasks, store=self._store, proof=self._proof, snapshots_only=True,
                before_publish=before_publish,
            )
        return self.merge_status

    def close(self, *, cancelled: bool = False) -> None:
        """Close the worker session, retaining worktrees needed for recovery"""
        if self._merge_transcripts:
            self._write_merge_log(store=self._store, lines=self._merge_transcripts)

        if not self._isolate:
            return

        for lease in self._integration_leases:
            if cancelled or (lease.branch == self.integration_branch and not self.merge_status.startswith("merge: ok")):
                self._retain_workspace(lease=lease, kind="integration", reason="cancelled or unpublished integration")
            else:
                self._release_if_clean(lease=lease, kind="integration")

        for lease in self._task_leases.values():
            if cancelled:
                self._retain_workspace(lease=lease, kind="task", reason="workflow cancelled")
            else:
                self._release_if_clean(lease=lease, kind="task")

        self._write_recovery_report()

    async def _execute_workers(self, *, tasks, controls, leases, **options) -> list[SubagentResult]:
        """Invoke the common model/tool loop with run-owned collaborators"""
        store = self._store
        return await run_api_subagents(
            tasks=tasks, proof=self._proof, default_provider_id=self._model.provider_id,
            default_model_id=self._model.model_id, event_sink=self._event_sink,
            run_id=self._run_id, controls=controls, max_concurrency=self._max_concurrency,
            leases=leases, project_root=self._working_dir, provisioner=self._provisioner,
            preset_service=self._preset_service, scheduler=self._scheduler, store=store,
            model_access=self._model_access, routes=self._routes, providers=self._providers,
            prompt_assembler_factory=self._prompt_assembler_factory, prompt_builder=self._prompt_builder,
            build_system_extension=self._build_system_extension, catalog=self._catalog,
            executor_factory=self._executor_factory,
            foreground_timeout_seconds=self._foreground_timeout_seconds, diagnostics=self._diagnostics,
            **options,
        )

    async def run(self, tasks: list[SubagentTask]) -> list[SubagentResult]:
        """Prepare scratch persistence and workspaces before executing task waves"""
        tasks = tasks[:100]
        self._next_worker_index = len(tasks)

        if not tasks:
            return []

        store = self._store_factory(run_id=self._run_id)
        self._store = store
        store.initialize(total=len(tasks))
        briefs = {}
        for task in tasks:
            if task.brief:
                briefs.setdefault(task.phase_index, task.brief)
        if briefs:
            directory = Path(store.run_directory) / "briefs"
            directory.mkdir(parents=True, exist_ok=True)
            for index, brief in briefs.items():
                (directory / f"phase-{index}.md").write_text(brief, encoding="utf-8")
        self.run_dir = str(store.run_directory)
        leases: list[WorkspaceLease | None] = [None] * len(tasks)

        if self._isolate:
            try:
                self._handoff = self._provisioner.resolve_handoff(
                    working_directory=Path(self._working_dir), start_from=self._start_from,
                )
                self._base_sha = self._handoff.base_sha
                leases = list(self._provisioner.prepare(
                    working_directory=Path(self._working_dir), run_id=self._run_id,
                    count=len(tasks), base_sha=self._base_sha,
                ))
            except WorkspaceSetupError as error:
                results = []

                for index, task in enumerate(tasks):
                    result = SubagentResult(task_index=index, response="", error=str(error), status="error", phase=task.phase or "", label=task.label or "")
                    self._event_sink.emit(event=SubagentProgressEvent(run_id=self._run_id, index=index, kind="error", text=result.error))
                    await store.append(result=result)
                    results.append(result)

                return results

        proof = self._proof
        results: list[SubagentResult] = []
        try:
            results = await self._execute_workers(
                tasks=tasks, controls=self._controls, leases=leases,
                merge_dependencies=(
                    lambda sources, completed: self._merge_dependencies(
                        sources=sources, results=completed, store=store, proof=proof,
                    )
                ) if self._isolate else None,
            )
            if self._isolate and any(result.error for result in results):
                self.merge_status = "merge: not published; task execution or verification failed"
                return results

            if self._isolate:
                eligible = [
                    leases[index] for index, result in enumerate(results)
                    if tasks[index].role == "implement"
                    and result.status == "ok" and result.has_changes
                    and result.commits_count > 0 and leases[index] is not None
                ]
                self.merge_status = await self._merge_final(
                    eligible=eligible, results=results, store=store, proof=proof, tasks=tasks,
                )
            return results
        finally:
            if self._merge_transcripts:
                self._write_merge_log(store=store, lines=self._merge_transcripts)
            if self._isolate:
                for integration in self._integration_leases:
                    if integration.branch == self.integration_branch:
                        # A clean final branch is intentionally retained; a dirty
                        # final branch also needs an explicit recovery record.
                        try:
                            if self._provisioner.has_uncommitted_changes(lease=integration):
                                self._retain_workspace(lease=integration, kind="final-integration",
                                                       reason="unfinished integration changes")
                        except Exception as error:
                            self._retain_workspace(lease=integration, kind="final-integration",
                                                   reason=f"inspection failed: {error}")
                        continue
                    self._release_if_clean(lease=integration, kind="integration")
                for lease in leases:
                    if lease is not None:
                        self._release_if_clean(lease=lease, kind="task")
                self._write_recovery_report()
