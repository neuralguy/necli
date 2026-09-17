"""Manages Git worktrees used to isolate subagent changes.

Constants:
    _RUNTIME_LINK_NAMES - Names runtime directories linked into each worktree

Classes:
    GitError - Describes a Git command failure suitable for presentation to a caller
    WorktreeHandle - Stores the branch and change summary for one isolated worktree

Functions:
    _run_git - Executes a Git command and returns its status and captured output
    git_available - Reports whether the Git executable is available
    is_git_repo - Reports whether a path belongs to a Git worktree
    _get_head_sha - Reads the current commit identifier for a repository
    ensure_git_repo - Initializes a repository and ensures that it has an initial commit
    _link_runtime_target - Links a runtime directory into a worktree
    _read_runtime_link_names - Reads runtime links created for a worktree
    _remove_runtime_links_from_index - Removes runtime links and their marker from an index
    _setup_symlinks - Links available runtime directories and records the created links
    create_worktree - Creates an isolated branch and worktree for a subagent
    commit_worktree - Commits all subagent changes except generated runtime links
    summarize_changes - Records committed changes relative to a worktree base commit
    summarize_worktree_changes - Records uncommitted changes without modifying the real index
    _remove_windows_junctions - Removes Windows runtime junctions before worktree cleanup
    cleanup_worktree - Removes a worktree while retaining its branch
    cleanup_stale_branches - Removes old inactive subagent branches
    gen_run_id - Creates a unique identifier for an isolated run
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from config.logger import logger

_RUNTIME_LINK_NAMES = (".venv", "venv", "node_modules")


class GitError(RuntimeError):
    """Describes a Git command failure suitable for presentation to a caller"""


@dataclass
class WorktreeHandle:
    """Stores the branch and change summary for one isolated worktree"""

    sub_idx: int
    branch: str
    path: str
    base_sha: str
    run_id: str
    files_changed: list[str] = field(default_factory=list)
    diff_stat: str = ""
    commit_sha: str = ""
    commits_count: int = 0
    has_changes: bool = False


def _run_git(
    args: list[str],
    cwd: str,
    check: bool = True,
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Executes a Git command and returns its status and captured output"""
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
        raise GitError("Git executable was not found") from error
    except subprocess.TimeoutExpired as error:
        raise GitError(f"Git {args[0]} timed out") from error

    stdout = result.stdout.strip()
    stderr = result.stderr.strip()

    if check and result.returncode != 0:
        detail = stderr or stdout
        raise GitError(
            f"Git {' '.join(args)} failed with exit code {result.returncode}: {detail}"
        )

    return result.returncode, stdout, stderr


def git_available() -> bool:
    """Reports whether the Git executable is available"""
    return shutil.which("git") is not None


def is_git_repo(root: str) -> bool:
    """Reports whether a path belongs to a Git worktree"""
    if not git_available():
        return False

    return_code, _, _ = _run_git(
        args=["rev-parse", "--is-inside-work-tree"],
        cwd=root,
        check=False,
    )
    return return_code == 0


def _get_head_sha(root: str) -> str | None:
    """Reads the current commit identifier for a repository"""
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


def ensure_git_repo(root: str) -> str:
    """Initializes a repository and ensures that it has an initial commit"""
    if not git_available():
        raise GitError("Git executable was not found")

    root_path = Path(root).resolve()

    if not root_path.is_dir():
        raise GitError(f"Working directory does not exist: {root}")

    if not (root_path / ".git").exists() and not is_git_repo(root=str(root_path)):
        logger.info(f"Initializing Git repository at {root_path}")
        _run_git(args=["init"], cwd=str(root_path))

        return_code, name, _ = _run_git(
            args=["config", "user.name"], cwd=str(root_path), check=False
        )

        if return_code != 0 or not name:
            _run_git(
                args=["config", "user.name", "subagent"], cwd=str(root_path)
            )

        return_code, email, _ = _run_git(
            args=["config", "user.email"], cwd=str(root_path), check=False
        )

        if return_code != 0 or not email:
            _run_git(
                args=["config", "user.email", "subagent@local"], cwd=str(root_path)
            )

    head = _get_head_sha(root=str(root_path))

    if head is None:
        logger.info("Creating initial Git commit for isolated worktrees")
        _run_git(args=["add", "-A"], cwd=str(root_path), check=False)
        _run_git(
            args=["commit", "--allow-empty", "-m", "Initial commit for subagents"],
            cwd=str(root_path),
        )
        head = _get_head_sha(root=str(root_path))

        if head is None:
            raise GitError("Failed to create initial Git commit")

    return head


def _link_runtime_target(source: Path, destination: Path) -> bool:
    """Links a runtime directory into a worktree"""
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
    """Reads runtime links created for a worktree"""
    marker = worktree / ".necli_symlinks"

    if not marker.is_file():
        return []

    try:
        return [
            name.strip()
            for name in marker.read_text(encoding="utf-8").splitlines()
            if name.strip()
        ]
    except OSError as error:
        raise GitError(f"Failed to read runtime link marker {marker}: {error}") from error


def _remove_runtime_links_from_index(
    worktree: Path, env_extra: dict[str, str] | None = None
) -> None:
    """Removes runtime links and their marker from an index"""
    for name in _read_runtime_link_names(worktree=worktree):
        _run_git(
            args=["rm", "--cached", "-f", "--ignore-unmatch", name],
            cwd=str(worktree),
            check=False,
            env_extra=env_extra,
        )

    _run_git(
        args=["rm", "--cached", "-f", "--ignore-unmatch", ".necli_symlinks"],
        cwd=str(worktree),
        check=False,
        env_extra=env_extra,
    )


def _setup_symlinks(worktree: Path, root: Path) -> None:
    """Links available runtime directories and records the created links"""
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
        marker = worktree / ".necli_symlinks"

        try:
            marker.write_text("\n".join(created) + "\n", encoding="utf-8")
        except OSError as error:
            raise GitError(f"Failed to write runtime link marker {marker}: {error}") from error


def create_worktree(
    root: str,
    sub_idx: int,
    run_id: str,
    base_sha: str,
) -> WorktreeHandle:
    """Creates an isolated branch and worktree for a subagent"""
    root_path = Path(root).resolve()
    worktree_path = root_path / ".data" / "subagents" / run_id / f"sub-{sub_idx + 1}"
    worktree_path.parent.mkdir(parents=True, exist_ok=True)

    if worktree_path.exists():
        _run_git(
            args=["worktree", "remove", "--force", str(worktree_path)],
            cwd=str(root_path),
            check=False,
        )

        if worktree_path.exists():
            shutil.rmtree(worktree_path)

    branch = f"subagent/{run_id}-{sub_idx + 1}"
    _run_git(args=["branch", "-D", branch], cwd=str(root_path), check=False)
    _run_git(
        args=["worktree", "add", "-b", branch, str(worktree_path), base_sha],
        cwd=str(root_path),
    )
    _setup_symlinks(worktree=worktree_path, root=root_path)
    logger.info(
        f"Created worktree for subagent {sub_idx + 1}: {worktree_path} "
        f"on {branch} from {base_sha[:8]}"
    )
    return WorktreeHandle(
        sub_idx=sub_idx,
        branch=branch,
        path=str(worktree_path),
        base_sha=base_sha,
        run_id=run_id,
    )


def commit_worktree(handle: WorktreeHandle, message: str) -> None:
    """Commits all subagent changes except generated runtime links"""
    worktree = handle.path
    _run_git(args=["add", "-A", "-f"], cwd=worktree)
    _remove_runtime_links_from_index(worktree=Path(worktree))
    return_code, output, error = _run_git(
        args=["diff", "--cached", "--name-only"],
        cwd=worktree,
        check=False,
    )

    if return_code != 0:
        detail = error or output
        raise GitError(f"Failed to list staged changes with exit code {return_code}: {detail}")

    if not output:
        handle.has_changes = False
        logger.info(
            f"Subagent {handle.sub_idx + 1} has no changes on {handle.branch}"
        )
        return

    handle.has_changes = True
    safe_message = message.strip()

    if not safe_message:
        safe_message = "Subagent work"

    if len(safe_message) > 200:
        safe_message = safe_message[:197] + "..."

    _run_git(args=["commit", "-m", safe_message], cwd=worktree)


def summarize_changes(handle: WorktreeHandle, root: str) -> None:
    """Records committed changes relative to a worktree base commit"""
    handle.commit_sha = _get_head_sha(root=handle.path) or ""
    return_code, output, _ = _run_git(
        args=["rev-list", "--count", f"{handle.base_sha}..HEAD"],
        cwd=handle.path,
        check=False,
    )

    if return_code == 0 and output.isdigit():
        handle.commits_count = int(output)

    return_code, output, _ = _run_git(
        args=["diff", "--name-only", f"{handle.base_sha}..HEAD"],
        cwd=handle.path,
        check=False,
    )

    if return_code == 0:
        handle.files_changed = [line for line in output.splitlines() if line.strip()]

    return_code, output, _ = _run_git(
        args=["diff", "--stat", f"{handle.base_sha}..HEAD"],
        cwd=handle.path,
        check=False,
    )

    if return_code == 0:
        handle.diff_stat = output


def summarize_worktree_changes(handle: WorktreeHandle) -> None:
    """Records uncommitted changes without modifying the real index"""
    handle.commit_sha = _get_head_sha(root=handle.path) or ""
    descriptor, index_path = tempfile.mkstemp(prefix="subagent-index-")
    os.close(descriptor)
    Path(index_path).unlink()
    environment = {"GIT_INDEX_FILE": index_path}

    try:
        return_code, _, _ = _run_git(
            args=["read-tree", "HEAD"],
            cwd=handle.path,
            check=False,
            env_extra=environment,
        )

        if return_code != 0:
            return

        _run_git(
            args=["add", "-A", "-f"],
            cwd=handle.path,
            check=False,
            env_extra=environment,
        )
        _remove_runtime_links_from_index(
            worktree=Path(handle.path), env_extra=environment
        )
        return_code, output, _ = _run_git(
            args=["diff", "--cached", "--name-only"],
            cwd=handle.path,
            check=False,
            env_extra=environment,
        )

        if return_code == 0:
            handle.files_changed = [line for line in output.splitlines() if line.strip()]

        return_code, output, _ = _run_git(
            args=["diff", "--cached", "--stat"],
            cwd=handle.path,
            check=False,
            env_extra=environment,
        )

        if return_code == 0:
            handle.diff_stat = output

        handle.has_changes = bool(handle.files_changed)
    finally:
        Path(index_path).unlink(missing_ok=True)


def _remove_windows_junctions(path: Path) -> None:
    """Removes Windows runtime junctions before worktree cleanup"""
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
                raise GitError(f"Failed to remove runtime junction {target}: {detail}")


def cleanup_worktree(root: str, handle: WorktreeHandle) -> None:
    """Removes a worktree while retaining its branch"""
    _run_git(
        args=["worktree", "remove", "--force", handle.path],
        cwd=root,
        check=False,
    )
    worktree_path = Path(handle.path)

    if worktree_path.exists():
        if sys.platform == "win32":
            _remove_windows_junctions(path=worktree_path)

        shutil.rmtree(worktree_path)

    parent = worktree_path.parent

    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()


def cleanup_stale_branches(root: str, current_run_id: str | None = None) -> int:
    """Removes old inactive subagent branches"""
    if not is_git_repo(root=root):
        return 0

    return_code, current_branch, _ = _run_git(
        args=["rev-parse", "--abbrev-ref", "HEAD"], cwd=root, check=False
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
        cwd=root,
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
            args=["branch", "-D", branch], cwd=root, check=False
        )

        if return_code == 0:
            removed += 1
        else:
            logger.warning(f"Failed to delete subagent branch {branch}: {error}")

    if removed:
        logger.info(f"Removed {removed} stale subagent branches")

    return removed


def gen_run_id() -> str:
    """Creates a unique identifier for an isolated run"""
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{timestamp}-{uuid.uuid4().hex[:6]}"
