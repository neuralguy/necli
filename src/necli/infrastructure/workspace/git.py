from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from necli.core.models.workspace import (
    MergeConflict,
    WorkspaceHandoff,
    WorkspaceLease,
    WorkspaceOutcome,
    WorkspaceRequest,
    WorkspaceSetupError,
)
from necli.core.ports.workspace import WorkspaceProvisioner
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.workspace.ranges import git_changed_ranges

_RUNTIME_LINK_NAMES = (".venv", "venv", "node_modules")
_RUNTIME_LINK_MARKER = ".necli_symlinks"
_SUBAGENT_INDEX_OFFSET = 1


class GitWorktreeProvisioner(WorkspaceProvisioner):
    """Own worktree setup, commit, summary, and cleanup"""

    def __init__(self, *, scratch_root: Path | None = None) -> None:
        """Store an optional explicit scratch root for isolated worktrees"""
        self.scratch_root = scratch_root
        self._project_roots: dict[str, Path] = {}

    def acquire(self, request: WorkspaceRequest) -> WorkspaceLease:
        """Acquire a workspace lease for one task"""
        root_path = request.working_directory.resolve()
        self._project_roots[request.run_id] = root_path
        base_sha = self._ensure_git_repo(root=root_path)

        return self._create_worktree(
            root=root_path,
            index=request.index,
            run_id=request.run_id,
            base_sha=base_sha,
        )

    @staticmethod
    def _handoff_ref(root: Path) -> str:
        """Scope the handoff to the checkout branch and physical project directory."""
        code, branch, error = _run_git(
            args=["symbolic-ref", "--quiet", "HEAD"], cwd=str(root), check=False,
        )
        if code or not branch:
            code, sha, error = _run_git(
                args=["rev-parse", "--verify", "HEAD"], cwd=str(root), check=False,
            )
            if code:
                raise WorkspaceSetupError("Cannot identify checkout revision: " + error)
            # Detached HEAD has no moving branch identity. Scope the chain to
            # the exact checkout commit, so switching HEAD never inherits it.
            branch = "detached:" + sha.strip()
        key = hashlib.sha256(f"{root.resolve()}:{branch}".encode()).hexdigest()[:24]
        return f"refs/necli/subagents/handoff/{key}"

    def resolve_handoff(self, *, working_directory: Path,
                        start_from: str = "latest", require_existing: bool = False) -> WorkspaceHandoff:
        """Resume the last integrated checkpoint without changing the user's HEAD."""
        if start_from not in {"latest", "working"}:
            raise WorkspaceSetupError("start_from must be 'latest' or 'working'")
        root = working_directory.resolve()
        if require_existing:
            head = _get_head_sha(root=str(root))
            if not head:
                raise WorkspaceSetupError("Isolated workflow requires a Git repository with an existing commit")
        else:
            head = self._ensure_git_repo(root=root)
        ref = self._handoff_ref(root)
        code, previous, error = _run_git(
            args=["rev-parse", "--verify", ref + "^{commit}"], cwd=str(root), check=False,
        )
        if code:
            # Missing handoff is valid. A broken ref isn't.
            code, _raw, _ = _run_git(args=["show-ref", "--verify", ref], cwd=str(root), check=False)
            if code == 0:
                raise WorkspaceSetupError("Stored swarm handoff points to an invalid commit")
            previous = None
        else:
            previous = previous.strip()
        if start_from == "working" or previous is None:
            return WorkspaceHandoff(
                base_sha=head, previous_sha=previous, checkout_sha=head, ref=ref,
            )
        code, _, _ = _run_git(
            args=["merge-base", "--is-ancestor", head, previous],
            cwd=str(root), check=False,
        )
        if code:
            raise WorkspaceSetupError(
                "Working branch diverged from its saved swarm integration. "
                "Use start_from='working' to explicitly begin a new chain; "
                "the old integration commit will remain reachable until replaced."
            )
        return WorkspaceHandoff(
            base_sha=previous, previous_sha=previous, checkout_sha=head, ref=ref,
        )

    def publish_handoff(self, *, working_directory: Path, lease: WorkspaceLease,
                        handoff: WorkspaceHandoff) -> str:
        """Publish only a complete descendant of this run's initial integration base."""
        root = working_directory.resolve()
        ref = self._handoff_ref(root)
        current_checkout = _get_head_sha(root=str(root))
        if ref != handoff.ref or current_checkout != handoff.checkout_sha:
            raise WorkspaceSetupError(
                "Checkout branch or HEAD changed during the swarm run; "
                "the integration branch is preserved, but the handoff was not published"
            )
        code, sha, error = _run_git(
            args=["rev-parse", "--verify", "HEAD"], cwd=str(lease.path), check=False,
        )
        if code:
            raise WorkspaceSetupError("Cannot publish swarm integration: " + error)
        sha = sha.strip()
        code, _, _ = _run_git(
            args=["merge-base", "--is-ancestor", lease.base_sha, sha],
            cwd=str(lease.path), check=False,
        )
        if code:
            raise WorkspaceSetupError("Integration does not contain the original execution base")
        if self.has_uncommitted_changes(lease=lease):
            raise WorkspaceSetupError("Cannot publish a dirty integration worktree")
        old = handoff.previous_sha or "0" * len(sha)
        code, _, error = _run_git(
            args=["update-ref", ref, sha, old], cwd=str(root), check=False,
        )
        if code:
            raise WorkspaceSetupError(
                "Another swarm run advanced the integration handoff while this run was executing; "
                "your integration branch is preserved for recovery. " + error
            )
        return sha

    def prepare(self, *, working_directory: Path, run_id: str, count: int,
                base_sha: str | None = None) -> list[WorkspaceLease]:
        """Prepare one lease per task index and roll back partial setup on failure"""
        if count <= 0:
            return []

        root_path = working_directory.resolve()
        self._project_roots[run_id] = root_path

        try:
            checkout_sha = self._ensure_git_repo(root=root_path)
        except WorkspaceSetupError as error:
            raise WorkspaceSetupError(f"Git setup failed: {error}") from error

        base_sha = base_sha or checkout_sha
        if base_sha is not None:
            code, _, error = _run_git(
                args=["cat-file", "-e", base_sha + "^{commit}"], cwd=str(root_path), check=False,
            )
            if code:
                raise WorkspaceSetupError("Unknown swarm execution base: " + error)
        self._cleanup_stale_branches(root=root_path, current_run_id=run_id)
        leases: list[WorkspaceLease] = []

        try:
            for index in range(count):
                leases.append(
                    self._create_worktree(
                        root=root_path,
                        index=index,
                        run_id=run_id,
                        base_sha=base_sha,
                    )
                )
        except WorkspaceSetupError as error:
            for lease in leases:
                try:
                    self._cleanup_worktree(root=root_path, lease=lease)
                except Exception as cleanup_error:
                    logger.warning(
                        f"workspace: rollback cleanup failed for {lease.branch}: {cleanup_error}"
                    )

            raise WorkspaceSetupError(f"Worktree setup failed: {error}") from error

        return leases

    def create_integration(self, *, working_directory: Path, run_id: str, slot: int,
                           base_sha: str | None = None) -> WorkspaceLease:
        """Create a distinct integration branch from this run's inherited base."""
        root = working_directory.resolve()
        base = base_sha or self._ensure_git_repo(root=root)
        self._project_roots[run_id] = root
        return self._create_worktree(root=root, index=slot, run_id=run_id, base_sha=base)

    def has_snapshot(self, *, working_directory: Path, base_sha: str, snapshot_sha: str) -> bool:
        """Check whether the saved commit is still present and descends from the execution base"""
        code, _, _ = _run_git(args=["merge-base", "--is-ancestor", base_sha, snapshot_sha],
                              cwd=str(working_directory), check=False)
        return code == 0

    def create_integration_review(self, *, source: WorkspaceLease, slot: int) -> WorkspaceLease:
        """Create a disposable, independent worktree at the merged commit."""
        if self.has_uncommitted_changes(lease=source):
            raise WorkspaceSetupError("Cannot review a dirty integration worktree")
        revision = _get_head_sha(root=str(source.path))
        if not revision:
            raise WorkspaceSetupError("Cannot resolve integrated revision for review")
        return self.create_integration(
            working_directory=self._run_root(lease=source), run_id=source.run_id,
            slot=slot, base_sha=revision,
        )

    def validate_integration(self, *, lease: WorkspaceLease, predecessors: list[WorkspaceLease] | tuple[WorkspaceLease, ...]) -> None:
        """Prove the merge worker integrated every required commit on a clean branch."""
        cwd = str(lease.path)
        if not predecessors:
            raise WorkspaceSetupError("Integration requires at least one predecessor")
        code, _, _ = _run_git(args=["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=cwd, check=False)
        if code == 0:
            raise WorkspaceSetupError("Integration has an unfinished Git merge")
        code, unresolved, error = _run_git(args=["diff", "--name-only", "--diff-filter=U"], cwd=cwd, check=False)
        if code or unresolved:
            raise WorkspaceSetupError("Integration has unresolved index entries: " + (unresolved or error))
        code, dirty, error = _run_git(args=["status", "--porcelain", "--untracked-files=no"], cwd=cwd, check=False)
        if code or dirty:
            raise WorkspaceSetupError("Integration worktree has uncommitted tracked changes: " + (dirty or error))
        for source in predecessors:
            if source.run_id != lease.run_id:
                raise WorkspaceSetupError("Integration cannot mix workspaces from different runs")
            sha = source.snapshot_sha or _get_head_sha(root=str(source.path))
            if sha is None:
                raise WorkspaceSetupError("Missing predecessor commit: " + source.branch)
            code, _, _ = _run_git(args=["merge-base", "--is-ancestor", sha, "HEAD"], cwd=cwd, check=False)
            if code:
                raise WorkspaceSetupError("Integration is missing predecessor: " + source.branch)
        code, paths, error = _run_git(args=["diff", "--name-only", f"{lease.base_sha}..HEAD"], cwd=cwd, check=False)
        if code:
            raise WorkspaceSetupError("Cannot inspect integrated files: " + error)
        for name in filter(None, paths.splitlines()):
            file = lease.path / name
            if file.is_file():
                for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith(("<<<<<<< ", "=======", ">>>>>>> ", "||||||| ")):
                        raise WorkspaceSetupError("Conflict markers remain in " + name)

    def inherit(self, *, lease: WorkspaceLease, predecessors: list[WorkspaceLease] | tuple[WorkspaceLease, ...]) -> WorkspaceLease:
        """Start an untouched task branch from its explicit implementation dependencies.

        No inherited changes count toward the new worker's diff. A conflicting
        dependency merge is aborted; the caller must not start that worker.
        """
        if not predecessors:
            return lease
        worktree = str(lease.path)
        clean = _run_git(args=["status", "--porcelain", "--untracked-files=no"], cwd=worktree)[1]
        if clean:
            raise WorkspaceSetupError(f"Task {lease.index + 1} worktree is not clean")
        heads = []
        for predecessor in predecessors:
            if predecessor.run_id != lease.run_id:
                raise WorkspaceSetupError("Cross-run dependency worktree rejected")
            head = predecessor.snapshot_sha or _get_head_sha(root=str(predecessor.path))
            if head is None:
                raise WorkspaceSetupError(f"Dependency {predecessor.index + 1} has no commit")
            heads.append(head)
        _run_git(args=["reset", "--hard", heads[0]], cwd=worktree)
        for head in heads[1:]:
            code, _output, error = _run_git(
                args=["-c", "user.name=subagent", "-c", "user.email=subagent@local",
                      "merge", "--no-ff", "--no-edit", head],
                cwd=worktree, check=False,
            )
            if code:
                _run_git(args=["merge", "--abort"], cwd=worktree, check=False)
                _run_git(args=["reset", "--hard", heads[0]], cwd=worktree)
                raise WorkspaceSetupError(
                    f"Task {lease.index + 1}: conflicting predecessor branches: {error}"
                )
        base = _get_head_sha(root=worktree)
        if not base:
            raise WorkspaceSetupError("Cannot resolve merged dependency revision")
        return WorkspaceLease(path=lease.path, branch=lease.branch, run_id=lease.run_id,
                              index=lease.index, base_sha=base)

    def has_uncommitted_changes(self, *, lease: WorkspaceLease) -> bool:
        """Detect verifier writes even when they created only untracked files."""
        ignored = {*_read_runtime_link_names(worktree=lease.path), _RUNTIME_LINK_MARKER}
        code, output, error = _run_git(
            args=["status", "--porcelain", "--untracked-files=all"],
            cwd=str(lease.path), check=False,
        )
        if code:
            raise WorkspaceSetupError(f"Cannot inspect dependency worktree: {error}")
        return any(line[3:] not in ignored for line in output.splitlines() if len(line) >= 4)

    def checkpoint(self, *, lease: WorkspaceLease, prompt: str, failed: bool) -> WorkspaceOutcome:
        """Finish worker edits while preserving its tree for later verification."""
        if failed:
            return self._summarize_uncommitted(lease=lease)
        self._commit_worktree(lease=lease, prompt=prompt)
        return self._summarize_committed(lease=lease)

    def begin_merge(self, *, directory: Path, branch: str) -> MergeConflict | None:
        """Begin a merge without allowing Git failures to masquerade as conflicts."""
        root = directory.resolve()
        code, dirty, error = _run_git(
            args=["status", "--porcelain", "--untracked-files=no"], cwd=str(root), check=False,
        )
        if code or dirty:
            raise WorkspaceSetupError("Merge target has uncommitted tracked changes")
        code, output, error = _run_git(
            args=["-c", "user.name=subagent", "-c", "user.email=subagent@local",
                  "merge", "--no-ff", "--no-edit", branch], cwd=str(root), check=False,
        )
        if code == 0:
            return None
        code_paths, raw_paths, paths_error = _run_git(
            args=["diff", "--name-only", "--diff-filter=U", "-z"],
            cwd=str(root), check=False,
        )
        code_head, merge_head, _ = _run_git(
            args=["rev-parse", "-q", "--verify", "MERGE_HEAD"],
            cwd=str(root), check=False,
        )
        paths = tuple(sorted(filter(None, raw_paths.split("\0"))))
        if code_paths or code_head or not paths or not merge_head:
            _run_git(args=["merge", "--abort"], cwd=str(root), check=False)
            raise WorkspaceSetupError(
                "Git merge failed without resolvable file conflicts: "
                + (error or paths_error or output)[:500]
            )
        return MergeConflict(directory=root, branch=branch, paths=paths)

    def complete_merge(self, *, conflict: MergeConflict) -> None:
        """Accept only resolved conflict files; keep Git commits in the infrastructure."""
        root = conflict.directory.resolve()
        code, _head, _ = _run_git(
            args=["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=str(root), check=False,
        )
        if code:
            raise WorkspaceSetupError("No merge in progress")
        for path in conflict.paths:
            file = root / path
            if file.is_file():
                # A remaining conflict marker means the model did not resolve the file.
                for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith(("<<<<<<< ", "=======", ">>>>>>> ", "||||||| ")):
                        raise WorkspaceSetupError(f"Unresolved conflict markers in {path}")
        code, unstaged, error = _run_git(
            args=["diff", "--name-only", "-z"], cwd=str(root), check=False,
        )
        if code:
            raise WorkspaceSetupError(error or "Cannot inspect merge changes")
        unrelated = set(filter(None, unstaged.split("\0"))) - set(conflict.paths)
        if unrelated:
            raise WorkspaceSetupError("Merge agent modified unrelated files: " + ", ".join(sorted(unrelated)))
        _run_git(args=["add", "-A", "--", *conflict.paths], cwd=str(root))
        code, unresolved, error = _run_git(
            args=["diff", "--name-only", "--diff-filter=U"], cwd=str(root), check=False,
        )
        if code or unresolved:
            raise WorkspaceSetupError("Unresolved Git index entries: " + (unresolved or error))
        _run_git(args=["-c", "user.name=subagent", "-c", "user.email=subagent@local",
                       "commit", "--no-edit"], cwd=str(root))

    def abort_merge(self, *, conflict: MergeConflict) -> None:
        """Abort only the pending merge; never rewind commits merged earlier."""
        root = conflict.directory.resolve()
        code, _head, _ = _run_git(
            args=["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=str(root), check=False,
        )
        if not code:
            _run_git(args=["merge", "--abort"], cwd=str(root))

    def merge_into_working_branch(self, *, working_directory: Path, leases: list[WorkspaceLease] | tuple[WorkspaceLease, ...]) -> str:
        """Compatibility API for unattended merges: roll back any conflict."""
        if not leases:
            return "merge: no implementation changes"
        completed: list[str] = []
        for lease in leases:
            try:
                conflict = self.begin_merge(directory=working_directory, branch=lease.branch)
            except WorkspaceSetupError as exc:
                return "merge: not performed (" + str(exc) + "); merged: " + (", ".join(completed) or "none")
            if conflict is not None:
                self.abort_merge(conflict=conflict)
                return ("merge: failed on " + lease.branch + "; merged: "
                        + (", ".join(completed) or "none") + "; remaining branches retained")
            completed.append(lease.branch)
        return "merge: ok; branches: " + ", ".join(completed)

    def changed_ranges(self, *, lease: WorkspaceLease) -> dict[str, tuple[str, ...]]:
        """Compute authoritative Git diff spans before finalization removes the worktree."""
        return git_changed_ranges(lease=lease)

    def finalize(self, *, lease: WorkspaceLease, prompt: str, failed: bool) -> WorkspaceOutcome:
        """Commit or summarize workspace changes and clean up the lease"""
        root_path = self._run_root(lease=lease)
        outcome = WorkspaceOutcome()

        try:
            if failed:
                outcome = self._summarize_uncommitted(lease=lease)

                if outcome.has_changes:
                    logger.warning(
                        f"workspace: keeping failed subagent worktree with changes: {lease.path}"
                    )

                    return outcome
            else:
                self._commit_worktree(lease=lease, prompt=prompt)
                outcome = self._summarize_committed(lease=lease)
        except WorkspaceSetupError as error:
            logger.warning(
                f"workspace: finalize sub={lease.index + _SUBAGENT_INDEX_OFFSET} failed: {error}"
            )

        self._cleanup_worktree(root=root_path, lease=lease)

        return outcome

    def release(self, lease: WorkspaceLease) -> None:
        """Release a workspace lease while retaining its branch"""
        self._cleanup_worktree(root=self._run_root(lease=lease), lease=lease)

    def _run_root(self, *, lease: WorkspaceLease) -> Path:
        """Resolve the Git root that owns the lease worktree"""
        return self._project_roots[lease.run_id]

    def _ensure_git_repo(self, root: Path) -> str:
        """Initialize a repository and ensure that it has an initial commit"""
        if not _git_available():
            raise WorkspaceSetupError("Git executable was not found")

        if not root.is_dir():
            raise WorkspaceSetupError(f"Working directory does not exist: {root}")

        if not (root / ".git").exists() and not _is_git_repo(root=str(root)):
            logger.info(f"Initializing Git repository at {root}")
            _run_git(args=["init"], cwd=str(root))
            _ensure_git_identity(root=root)

        head = _get_head_sha(root=str(root))

        if head is None:
            logger.info("Creating initial Git commit for isolated worktrees")
            _run_git(args=["add", "-A"], cwd=str(root), check=False)
            _run_git(
                args=["commit", "--allow-empty", "-m", "Initial commit for subagents"],
                cwd=str(root),
            )
            head = _get_head_sha(root=str(root))

            if head is None:
                raise WorkspaceSetupError("Failed to create initial Git commit")

        return head

    def _create_worktree(
        self, *, root: Path, index: int, run_id: str, base_sha: str
    ) -> WorkspaceLease:
        """Create an isolated branch and worktree for one task"""
        if self.scratch_root is None:
            _, git_directory, _ = _run_git(args=["rev-parse", "--git-common-dir"], cwd=str(root))
            scratch_root = (root / git_directory).resolve() / "subagents"
        else:
            scratch_root = self.scratch_root

        worktree_path = scratch_root / run_id / f"sub-{index + _SUBAGENT_INDEX_OFFSET}"
        worktree_path.parent.mkdir(parents=True, exist_ok=True)

        # A cancelled run may have preserved this directory with uncommitted
        # edits. Never force-delete a colliding run-id/slot to make room.
        if worktree_path.exists():
            raise WorkspaceSetupError(
                f"Subagent worktree already exists: {worktree_path}. "
                "Recover its files before reusing this run identifier."
            )

        branch = f"subagent/{run_id}-{index + _SUBAGENT_INDEX_OFFSET}"
        exists, _, _ = _run_git(
            args=["show-ref", "--verify", f"refs/heads/{branch}"],
            cwd=str(root), check=False,
        )
        if exists == 0:
            raise WorkspaceSetupError(
                f"Subagent branch already exists: {branch}. "
                "Use a different run identifier; existing commits are preserved."
            )
        _run_git(
            args=["worktree", "add", "-b", branch, str(worktree_path), base_sha],
            cwd=str(root),
        )
        try:
            _setup_symlinks(worktree=worktree_path, root=root)
        except Exception as setup_error:
            rollback_errors: list[str] = []
            lease = WorkspaceLease(
                path=worktree_path,
                branch=branch,
                run_id=run_id,
                index=index,
                base_sha=base_sha,
            )
            try:
                self._cleanup_worktree(root=root, lease=lease)
            except Exception as cleanup_error:
                rollback_errors.append(f"worktree cleanup failed: {cleanup_error}")

            if not worktree_path.exists():
                code, _, error = _run_git(
                    args=["branch", "-D", branch], cwd=str(root), check=False,
                )
                if code:
                    rollback_errors.append(f"branch cleanup failed: {error or branch}")
            else:
                rollback_errors.append(f"worktree remains at {worktree_path}")

            detail = f"Worktree setup failed for {branch}: {setup_error}"
            if rollback_errors:
                detail += "; rollback incomplete: " + "; ".join(rollback_errors)
            raise WorkspaceSetupError(detail) from setup_error
        logger.info(
            f"Created worktree for subagent {index + _SUBAGENT_INDEX_OFFSET}: {worktree_path} "
            f"on {branch} from {base_sha[:8]}"
        )

        return WorkspaceLease(
            path=worktree_path,
            branch=branch,
            run_id=run_id,
            index=index,
            base_sha=base_sha,
        )

    def _commit_worktree(self, *, lease: WorkspaceLease, prompt: str) -> None:
        """Commit all subagent changes except generated runtime links"""
        worktree = str(lease.path)
        _run_git(args=["add", "-A", "-f"], cwd=worktree)
        _remove_runtime_links_from_index(worktree=lease.path)
        return_code, output, error = _run_git(
            args=["diff", "--cached", "--name-only"],
            cwd=worktree,
            check=False,
        )

        if return_code != 0:
            detail = error or output
            raise WorkspaceSetupError(
                f"Failed to list staged changes with exit code {return_code}: {detail}"
            )

        if not output:
            logger.info(
                f"Subagent {lease.index + _SUBAGENT_INDEX_OFFSET} has no changes on {lease.branch}"
            )

            return

        safe_message = _commit_message(prompt=prompt)
        _run_git(args=["commit", "-m", safe_message], cwd=worktree)

    def _summarize_committed(self, *, lease: WorkspaceLease) -> WorkspaceOutcome:
        """Record committed changes relative to a worktree base commit"""
        commit_sha = _get_head_sha(root=str(lease.path)) or ""
        return_code, output, _ = _run_git(
            args=["rev-list", "--count", f"{lease.base_sha}..HEAD"],
            cwd=str(lease.path),
            check=False,
        )
        commits_count = 0

        if return_code == 0 and output.isdigit():
            commits_count = int(output)

        return_code, output, _ = _run_git(
            args=["diff", "--name-only", f"{lease.base_sha}..HEAD"],
            cwd=str(lease.path),
            check=False,
        )
        if return_code == 0:
            files_changed = _split_lines(text=output)
        else:
            files_changed = []

        return_code, output, _ = _run_git(
            args=["diff", "--stat", f"{lease.base_sha}..HEAD"],
            cwd=str(lease.path),
            check=False,
        )
        if return_code == 0:
            diff_stat = output
        else:
            diff_stat = ""

        return WorkspaceOutcome(
            commit_sha=commit_sha,
            commits_count=commits_count,
            files_changed=tuple(files_changed),
            diff_stat=diff_stat,
            has_changes=bool(files_changed),
        )

    def _summarize_uncommitted(self, *, lease: WorkspaceLease) -> WorkspaceOutcome:
        """Record uncommitted changes without modifying the real index"""
        commit_sha = _get_head_sha(root=str(lease.path)) or ""
        descriptor, index_path = tempfile.mkstemp(prefix="subagent-index-")
        os.close(descriptor)
        Path(index_path).unlink()
        environment = {"GIT_INDEX_FILE": index_path}

        try:
            return_code, _, _ = _run_git(
                args=["read-tree", "HEAD"],
                cwd=str(lease.path),
                check=False,
                env_extra=environment,
            )

            if return_code != 0:
                return WorkspaceOutcome(commit_sha=commit_sha)

            _run_git(
                args=["add", "-A", "-f"],
                cwd=str(lease.path),
                check=False,
                env_extra=environment,
            )
            _remove_runtime_links_from_index(worktree=lease.path, env_extra=environment)
            return_code, output, _ = _run_git(
                args=["diff", "--cached", "--name-only"],
                cwd=str(lease.path),
                check=False,
                env_extra=environment,
            )
            if return_code == 0:
                files_changed = _split_lines(text=output)
            else:
                files_changed = []

            return_code, output, _ = _run_git(
                args=["diff", "--cached", "--stat"],
                cwd=str(lease.path),
                check=False,
                env_extra=environment,
            )
            if return_code == 0:
                diff_stat = output
            else:
                diff_stat = ""

            return WorkspaceOutcome(
                commit_sha=commit_sha,
                files_changed=tuple(files_changed),
                diff_stat=diff_stat,
                has_changes=bool(files_changed),
            )
        finally:
            Path(index_path).unlink(missing_ok=True)

    def _cleanup_worktree(self, *, root: Path, lease: WorkspaceLease) -> None:
        """Remove a worktree while retaining its branch"""
        _run_git(
            args=["worktree", "remove", "--force", str(lease.path)],
            cwd=str(root),
            check=False,
        )
        worktree_path = Path(lease.path)

        if worktree_path.exists():
            if sys.platform == "win32":
                _remove_windows_junctions(path=worktree_path)

            shutil.rmtree(worktree_path)

        parent = worktree_path.parent

        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()

    def _cleanup_stale_branches(self, *, root: Path, current_run_id: str | None = None) -> int:
        """Remove old inactive subagent branches"""
        if not _is_git_repo(root=str(root)):
            return 0

        return_code, current_branch, _ = _run_git(
            args=["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(root), check=False
        )

        if return_code == 0:
            current_branch = current_branch.strip()
        else:
            current_branch = ""

        return_code, output, _ = _run_git(
            args=[
                "for-each-ref",
                "--format=%(refname:short) %(committerdate:unix)",
                "refs/heads/subagent/",
            ],
            cwd=str(root),
            check=False,
        )

        if return_code != 0 or not output:
            return 0

        run_marker = ""

        if current_run_id:
            run_marker = f"subagent/{current_run_id}-"

        removed = 0
        now = time.time()

        for line in output.splitlines():
            branch, separator, timestamp = line.strip().rpartition(" ")

            if not separator or not branch or not timestamp.isdigit():
                logger.warning(f"Skipping malformed subagent branch reference: {line}")
                continue

            if branch == current_branch:
                logger.info(f"Skipping active subagent branch {branch}")
                continue

            if run_marker and branch.startswith(run_marker):
                logger.info(f"Skipping current-run subagent branch {branch}")
                continue

            if now - float(timestamp) < 2 * 60 * 60:  # Two hours in seconds
                logger.info(f"Keeping recent subagent branch {branch}")
                continue

            return_code, _, error = _run_git(
                args=["branch", "-d", branch], cwd=str(root), check=False
            )

            if return_code == 0:
                removed += 1
            else:
                logger.warning(f"Failed to delete subagent branch {branch}: {error}")

        if removed:
            logger.info(f"Removed {removed} stale subagent branches")

        return removed


def _run_git(
    args: list[str],
    cwd: str,
    check: bool = True,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Execute a Git command and return its status and captured output"""
    environment = dict(os.environ)

    if sys.platform == "win32":
        environment["PYTHONUTF8"] = "1"
    else:
        environment["LC_ALL"] = "C.UTF-8"
        environment["LANG"] = "C.UTF-8"

    if env_extra:
        environment.update(env_extra)

    try:
        result = subprocess.run(
            args=["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env=environment,
        )
    except FileNotFoundError as error:
        raise WorkspaceSetupError("Git executable was not found") from error
    except subprocess.TimeoutExpired as error:
        raise WorkspaceSetupError(f"Git {args[0]} timed out") from error

    stdout = result.stdout.strip()
    stderr = result.stderr.strip()

    if check and result.returncode != 0:
        detail = stderr or stdout
        raise WorkspaceSetupError(
            f"Git {' '.join(args)} failed with exit code {result.returncode}: {detail}"
        )

    return result.returncode, stdout, stderr


def _git_available() -> bool:
    """Report whether the Git executable is available"""
    return shutil.which("git") is not None


def _is_git_repo(root: str) -> bool:
    """Report whether a path belongs to a Git worktree"""
    if not _git_available():
        return False

    return_code, _, _ = _run_git(
        args=["rev-parse", "--is-inside-work-tree"],
        cwd=root,
        check=False,
    )

    return return_code == 0


def _get_head_sha(root: str) -> str | None:
    """Read the current commit identifier for a repository"""
    return_code, output, _ = _run_git(
        args=["rev-parse", "HEAD"],
        cwd=root,
        check=False,
    )

    if return_code != 0:
        return None

    if output:
        return output

    return None


def _ensure_git_identity(root: Path) -> None:
    """Set local Git identity when the repository has none"""
    return_code, name, _ = _run_git(args=["config", "user.name"], cwd=str(root), check=False)

    if return_code != 0 or not name:
        _run_git(args=["config", "user.name", "subagent"], cwd=str(root))

    return_code, email, _ = _run_git(args=["config", "user.email"], cwd=str(root), check=False)

    if return_code != 0 or not email:
        _run_git(args=["config", "user.email", "subagent@local"], cwd=str(root))


def _link_runtime_target(source: Path, destination: Path) -> bool:
    """Link a runtime directory into a worktree"""
    try:
        os.symlink(
            src=os.path.join(str(source.parent), source.name),
            dst=destination,
            target_is_directory=source.is_dir(),
        )

        return True
    except OSError as error:
        if sys.platform != "win32":
            logger.warning(f"Runtime link {destination} failed: {error}")

            return False

        if not source.is_dir():
            raise WorkspaceSetupError(
                f"Cannot link live runtime file {source} in worktree; enable Windows "
                "Developer Mode or grant symbolic link privilege"
            ) from error

    result = subprocess.run(
        args=["cmd", "/c", "mklink", "/J", str(destination), str(source)],
        capture_output=True,
        timeout=10,
    )

    if result.returncode == 0:
        logger.debug(f"Runtime junction {destination} -> {source}")
        return True

    raise WorkspaceSetupError(
        f"Cannot provide live writable runtime directory {source} in worktree "
        f"(junction command exited {result.returncode})"
    )


def _read_runtime_link_names(worktree: Path) -> list[str]:
    """Read runtime links created for a worktree"""
    marker = worktree / _RUNTIME_LINK_MARKER

    if not marker.is_file():
        return []

    try:
        return [
            name.strip()
            for name in marker.read_text(encoding="utf-8").splitlines()
            if name.strip()
        ]
    except OSError as error:
        raise WorkspaceSetupError(
            f"Failed to read runtime link marker {marker}: {error}"
        ) from error


def _remove_runtime_links_from_index(
    worktree: Path, env_extra: dict[str, str] | None = None
) -> None:
    """Remove runtime links and their marker from an index"""
    for name in _read_runtime_link_names(worktree=worktree):
        _run_git(
            args=["rm", "--cached", "-f", "--ignore-unmatch", name],
            cwd=str(worktree),
            check=False,
            env_extra=env_extra,
        )

    _run_git(
        args=["rm", "--cached", "-f", "--ignore-unmatch", _RUNTIME_LINK_MARKER],
        cwd=str(worktree),
        check=False,
        env_extra=env_extra,
    )


def _setup_symlinks(worktree: Path, root: Path) -> None:
    """Link available runtime directories and record the created links"""
    created: list[str] = []

    for name in _RUNTIME_LINK_NAMES:
        source = root / name
        destination = worktree / name

        if not source.exists() or destination.exists() or destination.is_symlink():
            continue

        if _link_runtime_target(source=source, destination=destination):
            logger.debug(f"Runtime link {destination} -> {source}")
            created.append(name)

    if created:
        marker = worktree / _RUNTIME_LINK_MARKER

        try:
            marker.write_text("\n".join(created) + "\n", encoding="utf-8")
        except OSError as error:
            raise WorkspaceSetupError(
                f"Failed to write runtime link marker {marker}: {error}"
            ) from error


def _remove_windows_junctions(path: Path) -> None:
    """Remove Windows runtime junctions before worktree cleanup"""
    for name in _read_runtime_link_names(worktree=path):
        target = path / name

        if not target.exists():
            continue

        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            result = subprocess.run(
                args=["cmd", "/c", "rmdir", str(target)],
                capture_output=True,
                timeout=10,
            )

            if result.returncode != 0:
                raise WorkspaceSetupError(
                    f"Failed to remove runtime junction {target} (exit {result.returncode})"
                )


def _split_lines(text: str) -> list[str]:
    """Split captured Git output into non-empty lines"""
    return [line for line in text.splitlines() if line.strip()]


def _commit_message(*, prompt: str) -> str:
    """Build a worktree commit message from a task prompt"""
    lines = prompt.strip().splitlines()
    first = ""

    if lines:
        first = lines[0]

    if len(first) > 80:
        first = first[:77] + "..."

    if first:
        return f"subagent: {first}"

    return "subagent: task"
