from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from necli.core.models.workspace import (
    WorkspaceLease,
    WorkspaceOutcome,
    WorkspaceRequest,
    WorkspaceSetupError,
)
from necli.core.ports.workspace import WorkspaceProvisioner
from necli.infrastructure.configuration.logger import logger

_RUNTIME_LINK_NAMES = (".venv", "venv", "node_modules")
_RUNTIME_LINK_MARKER = ".necli_symlinks"
_SUBAGENT_INDEX_OFFSET = 1


class GitWorktreeProvisioner(WorkspaceProvisioner):
    """Own worktree setup, commit, summary, and cleanup"""

    def __init__(self, *, scratch_root: Path) -> None:
        """Store the scratch root for isolated worktrees"""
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

    def prepare(self, *, working_directory: Path, run_id: str, count: int) -> list[WorkspaceLease]:
        """Prepare one lease per task index and roll back partial setup on failure"""
        if count <= 0:
            return []

        root_path = working_directory.resolve()
        self._project_roots[run_id] = root_path

        try:
            base_sha = self._ensure_git_repo(root=root_path)
        except WorkspaceSetupError as error:
            raise WorkspaceSetupError(f"Git setup failed: {error}") from error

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

    def cleanup_stale_branches(
        self, *, working_directory: Path, current_run_id: str | None = None
    ) -> int:
        """Remove old inactive subagent branches"""
        return self._cleanup_stale_branches(
            root=working_directory.resolve(),
            current_run_id=current_run_id,
        )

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
        worktree_path = self.scratch_root / run_id / f"sub-{index + _SUBAGENT_INDEX_OFFSET}"
        worktree_path.parent.mkdir(parents=True, exist_ok=True)

        if worktree_path.exists():
            _run_git(
                args=["worktree", "remove", "--force", str(worktree_path)],
                cwd=str(root),
                check=False,
            )

            if worktree_path.exists():
                shutil.rmtree(worktree_path)

        branch = f"subagent/{run_id}-{index + _SUBAGENT_INDEX_OFFSET}"
        _run_git(args=["branch", "-D", branch], cwd=str(root), check=False)
        _run_git(
            args=["worktree", "add", "-b", branch, str(worktree_path), base_sha],
            cwd=str(root),
        )
        _setup_symlinks(worktree=worktree_path, root=root)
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
                args=["branch", "-D", branch], cwd=str(root), check=False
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
        if sys.platform != "win32" or not source.is_dir():
            logger.warning(f"Runtime link {destination} failed: {error}")

            return False

    result = subprocess.run(
        args=["cmd", "/c", "mklink", "/J", str(destination), str(source)],
        capture_output=True,
        text=True,
        timeout=10,
    )

    if result.returncode == 0:
        logger.debug(f"Runtime junction {destination} -> {source}")

        return True

    detail = result.stderr.strip() or result.stdout.strip()
    logger.warning(f"Runtime junction {destination} failed: {detail}")

    return False


def _read_runtime_link_names(worktree: Path) -> list[str]:
    """Read runtime links created for a worktree"""
    marker = worktree / _RUNTIME_LINK_MARKER

    if not marker.is_file():
        return []

    try:
        return [
            name.strip() for name in marker.read_text(encoding="utf-8").splitlines() if name.strip()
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
                text=True,
                timeout=10,
            )

            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip()
                raise WorkspaceSetupError(f"Failed to remove runtime junction {target}: {detail}")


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
