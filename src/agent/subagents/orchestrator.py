"""Coordinate subagent execution with optional isolated worktrees.

Classes:
    SubagentOrchestrator - Prepares subagent runs, optional worktrees, and progress reporting
        __init__ - Stores dependencies and run state for one orchestration
        run - Executes a bounded collection of subagent tasks

Functions:
    _fail_buffers - Marks unfinished UI buffers as failed after setup errors
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from os import path
from typing import Any

from agent.subagent_git import (
    GitError,
    cleanup_stale_branches,
    cleanup_worktree,
    create_worktree,
    ensure_git_repo,
    gen_run_id,
)
from agent.subagents.models import SubagentResult, SubagentTask
from agent.subagents.progress import ProgressRepository
from config.logger import logger
from ui.agent.subagent_view import SubagentBuffer


def _fail_buffers(buffers: list[SubagentBuffer], error: str) -> None:
    """Mark unfinished UI buffers as failed after setup errors"""

    for buffer in buffers:
        if buffer.status not in ("done", "error"):
            buffer.on_error(error)


class SubagentOrchestrator:
    """Coordinate API subagents with optional isolated worktrees"""

    def __init__(
        self,
        model: str,
        working_dir: str,
        on_status: Callable[[int, str], None] | None = None,
        buffers: list[SubagentBuffer] | None = None,
        isolate: bool = False,
        api_session: Any | None = None,
        scheduler: Any | None = None,
        preset_repository: Any | None = None,
    ) -> None:
        """Store dependencies and run state for one orchestration"""

        if on_status is None:
            self._on_status = lambda index, message: None
        else:
            self._on_status = on_status

        if buffers is None:
            self._buffers = []
        else:
            self._buffers = buffers

        self._model = model
        self._working_dir = working_dir
        self._isolate = isolate
        self._api_session = api_session
        self._scheduler = scheduler
        self._preset_repository = preset_repository
        self.run_dir: str | None = None

    async def run(self, tasks: list[SubagentTask]) -> list[SubagentResult]:
        """Execute at most one hundred subagent tasks and return their results"""

        tasks = tasks[:100]

        if not tasks:
            return []

        api_session = self._api_session

        if api_session is None:
            error = "API session not initialized for subagents."
            _fail_buffers(self._buffers, error)
            return [
                SubagentResult(
                    task_index=index,
                    response="",
                    error=error,
                )
                for index, task in enumerate(tasks)
            ]

        run_id = gen_run_id()
        base_sha = ""
        handles: list[Any] = [None] * len(tasks)

        if self._isolate:
            try:
                base_sha = ensure_git_repo(root=self._working_dir)
            except GitError as error:
                message = f"Git setup failed: {error}"
                logger.warning(f"subagent_git: ensure_git_repo failed: {error}")
                _fail_buffers(self._buffers, message)
                return [
                    SubagentResult(
                        task_index=index,
                        response="",
                        error=message,
                    )
                    for index, task in enumerate(tasks)
                ]

            cleanup_stale_branches(root=self._working_dir, current_run_id=run_id)
            handles = []

            try:
                for index, _task in enumerate(tasks):
                    self._on_status(index, "Preparing worktree...")
                    handles.append(
                        create_worktree(
                            root=self._working_dir,
                            sub_idx=index,
                            run_id=run_id,
                            base_sha=base_sha,
                        )
                    )
            except GitError as error:
                message = f"Worktree setup failed: {error}"
                logger.warning(f"subagent_git: create_worktree failed: {error}")

                for handle in handles:
                    cleanup_worktree(root=self._working_dir, handle=handle)

                _fail_buffers(self._buffers, message)
                return [
                    SubagentResult(
                        task_index=index,
                        response="",
                        error=message,
                    )
                    for index, task in enumerate(tasks)
                ]

        scratch_dir = path.join(self._working_dir, ".data", "subagents", run_id)
        self.run_dir = scratch_dir
        progress_repository = ProgressRepository(run_directory=scratch_dir)
        progress_repository.initialize(total=len(tasks))
        proof = (
            f"Working directory: {path.abspath(self._working_dir)}\n"
            f"Today's date: {datetime.now().strftime('%a %b %d %H:%M:%S %Y')}"
        )

        for index, _task in enumerate(tasks):
            self._on_status(index, "Initializing API...")

        from agent.subagent_api import run_api_subagents

        return await run_api_subagents(
            tasks=tasks,
            proof=proof,
            default_provider_id=api_session.provider_id,
            default_model_id=self._model,
            buffers=self._buffers,
            status_cb=self._on_status,
            handles=handles,
            project_root=self._working_dir,
            run_dir=scratch_dir,
            isolate=self._isolate,
            scheduler=self._scheduler,
            progress_repository=progress_repository,
            preset_repository=self._preset_repository,
        )
