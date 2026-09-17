"""Provide Git repository reads and mutations for the interactive Git menu

Classes:
    GitError: Represents a Git failure with text suitable for interactive display
    LineStats: Stores modified, added, and deleted line counts
        __add__: Combines two line-count summaries
    GitFile: Stores one changed path, optional previous path, status, and line counts
    GitSnapshot: Stores the repository root, branch, and changed files
        total: Aggregates line counts across all changed files
    GitCommit: Stores the identifiers and display metadata for one commit

Functions:
    _run: Executes one Git command and converts process failures into GitError
    _decode: Decodes Git's byte-oriented path output with surrogate preservation
    _parse_status: Parses porcelain status records into status and path tuples
    _line_stats: Converts added and deleted counts into modified, added-only, and deleted-only counts
    _parse_numstat: Parses NUL-delimited numstat output into per-path line counts
    _diff_stats: Loads staged or unstaged line counts for a repository
    _untracked_lines: Counts text lines in one untracked file while treating symlinks and binary files as zero
    load_snapshot: Loads the current repository branch and changed-file snapshot
    file_diff: Reads one page of the working-tree diff for one changed file
    list_commits: Loads recent commit metadata up to the requested limit
    commit_changes: Loads changed files and per-file diffs for one commit
    _pathspecs: Collects unique current and previous paths from selected files
    commit_files: Commits only the selected files and returns the new short commit identifier
    stash_files: Stashes only the selected changed files
    reset_to_commit: Resets the repository to one commit with the requested reset mode
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from config.i18n import t as tr


class GitError(RuntimeError):
    """Represent a Git failure with text suitable for interactive display"""


@dataclass(frozen=True)
class LineStats:
    """Store modified, added, and deleted line counts"""

    modified: int = 0
    added: int = 0
    deleted: int = 0

    def __add__(self, other: LineStats) -> LineStats:
        """Combine two line-count summaries"""
        return LineStats(
            modified=self.modified + other.modified,
            added=self.added + other.added,
            deleted=self.deleted + other.deleted,
        )


@dataclass(frozen=True)
class GitFile:
    """Store one changed path, optional previous path, status, and line counts"""

    path: str
    old_path: str | None = None
    status: str = "M"
    stats: LineStats = LineStats()


@dataclass(frozen=True)
class GitSnapshot:
    """Store the repository root, branch, and changed files"""

    root: str
    branch: str
    files: list[GitFile]

    @property
    def total(self) -> LineStats:
        """Aggregate line counts across all changed files"""
        result = LineStats()

        for file in self.files:
            result += file.stats

        return result


@dataclass(frozen=True)
class GitCommit:
    """Store the identifiers and display metadata for one commit"""

    sha: str
    short_sha: str
    date: str
    subject: str
    author: str = ""


def _run(
    *args: str,
    workdir: str,
    ok_codes: tuple[int, ...] = (0,),
    text: bool = True,
) -> str | bytes:
    """Execute one Git command and convert process failures into GitError"""

    try:
        result = subprocess.run(
            ["git", "--no-pager", *args],
            cwd=workdir,
            capture_output=True,
            text=text,
            timeout=20,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(tr(key="git.error.spawn_failed", error=exc)) from exc

    if result.returncode not in ok_codes:
        stderr = result.stderr

        if isinstance(stderr, bytes):
            stderr = stderr.decode(encoding="utf-8", errors="replace")

        detail = (stderr or tr(key="git.error.failed")).strip()
        raise GitError(detail)

    return result.stdout


def _decode(value: bytes) -> str:
    """Decode Git path bytes while preserving undecodable byte values"""
    return value.decode(encoding="utf-8", errors="surrogateescape")


def _parse_status(data: bytes) -> list[tuple[str, str, str | None]]:
    """Parse porcelain status records into status and path tuples"""
    entries: list[tuple[str, str, str | None]] = []
    fields = data.split(b"\0")
    index = 0

    while index < len(fields):
        field = fields[index]
        index += 1

        if not field:
            continue

        if len(field) < 3:
            continue

        xy = _decode(value=field[:2])

        if xy == "!!":
            continue

        path = _decode(value=field[3:])
        old_path = None

        if "R" in xy or "C" in xy:
            if index < len(fields) and fields[index]:
                old_path = _decode(value=fields[index])
                index += 1

        entries.append((xy, path, old_path))

    return entries


def _line_stats(added: int, deleted: int) -> LineStats:
    """Convert added and deleted counts into modified and one-sided counts"""
    modified = min(added, deleted)

    return LineStats(
        modified=modified,
        added=added - modified,
        deleted=deleted - modified,
    )


def _parse_numstat(data: bytes) -> dict[str, LineStats]:
    """Parse NUL-delimited numstat output into per-path line counts"""
    result: dict[str, LineStats] = {}
    fields = data.split(b"\0")
    index = 0

    while index < len(fields):
        field = fields[index]
        index += 1

        if not field:
            continue

        parts = field.split(b"\t", 2)

        if len(parts) != 3:
            continue

        try:
            added = int(parts[0])
            deleted = int(parts[1])
        except ValueError:
            continue

        if parts[2]:
            path = _decode(value=parts[2])
        else:
            if index + 1 >= len(fields):
                break

            index += 1
            path = _decode(value=fields[index])
            index += 1

        result[path] = result.get(path, LineStats()) + _line_stats(
            added=added,
            deleted=deleted,
        )

    return result


def _diff_stats(workdir: str, *, cached: bool) -> dict[str, LineStats]:
    """Load staged or unstaged line counts for a repository"""
    args = ["diff", "--numstat", "-z", "--no-ext-diff"]

    if cached:
        args.append("--cached")

    data = cast(bytes, _run(*args, workdir=workdir, text=False))
    return _parse_numstat(data=data)


def _untracked_lines(root: str, path: str) -> int:
    """Count text lines in one untracked file while treating symlinks and binary files as zero"""
    file_path = Path(root) / path

    if file_path.is_symlink():
        return 0

    try:
        lines = 0
        has_data = False
        ends_with_newline = False

        with file_path.open(mode="rb") as stream:
            while True:
                chunk = stream.read(64 * 1024)  # Read chunk size in bytes

                if not chunk:
                    break

                if b"\0" in chunk:
                    return 0

                has_data = True
                lines += chunk.count(b"\n")
                ends_with_newline = chunk.endswith(b"\n")

        return lines + int(has_data and not ends_with_newline)
    except OSError as exc:
        raise GitError(f"Failed to read untracked file {path}: {exc}") from exc


def load_snapshot(workdir: str) -> GitSnapshot:
    """Load the current repository branch and changed-file snapshot"""
    root = str(_run("rev-parse", "--show-toplevel", workdir=workdir)).strip()
    branch_result = _run(
        "symbolic-ref",
        "--short",
        "-q",
        "HEAD",
        workdir=root,
        ok_codes=(0, 1),
    )
    branch = str(branch_result).strip()

    if not branch:
        branch = str(
            _run(
                "rev-parse",
                "--short",
                "HEAD",
                workdir=root,
                ok_codes=(0, 128),
            )
        ).strip()

    branch = branch or "HEAD"

    raw_status = cast(
        bytes,
        _run(
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            workdir=root,
            text=False,
        ),
    )
    status_entries = _parse_status(data=raw_status)
    unstaged = _diff_stats(workdir=root, cached=False)
    staged = _diff_stats(workdir=root, cached=True)

    files: list[GitFile] = []

    for xy, path, old_path in status_entries:
        if xy == "??":
            stats = LineStats(added=_untracked_lines(root=root, path=path))
            status = "?"
        else:
            stats = unstaged.get(path, LineStats()) + staged.get(path, LineStats())

            if stats == LineStats() and old_path:
                stats = unstaged.get(old_path, LineStats()) + staged.get(old_path, LineStats())

            status = next((char for char in xy if char not in (" ", "?")), "M")

        files.append(GitFile(path=path, old_path=old_path, status=status, stats=stats))

    files.sort(key=lambda item: item.path.casefold())
    return GitSnapshot(root=root, branch=branch, files=files)


def file_diff(
    workdir: str,
    file: GitFile,
    offset: int = 0,
    limit: int = 500,
) -> str:
    """Read one page of the working-tree diff for a changed file"""

    if file.status == "?":
        commands = [
            (
                "diff",
                "--no-index",
                "--no-ext-diff",
                "--no-color",
                "--",
                os.devnull,
                file.path,
            )
        ]
    else:
        paths = [file.path]

        if file.old_path and file.old_path != file.path:
            paths.append(file.old_path)

        has_head = bool(
            str(
                _run(
                    "rev-parse",
                    "--verify",
                    "HEAD",
                    workdir=workdir,
                    ok_codes=(0, 128),
                )
            ).strip()
        )

        if has_head:
            commands = [("diff", "--no-ext-diff", "--no-color", "HEAD", "--", *paths)]
        else:
            commands = [
                ("diff", "--cached", "--no-ext-diff", "--no-color", "--", *paths),
                ("diff", "--no-ext-diff", "--no-color", "--", *paths),
            ]

    lines: list[str] = []
    skipped = 0

    for args in commands:
        try:
            process = subprocess.Popen(
                ["git", "--no-pager", *args],
                cwd=workdir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            )
        except OSError as exc:
            raise GitError(tr(key="git.error.spawn_failed", error=exc)) from exc

        assert process.stdout is not None

        for line in process.stdout:
            if skipped < offset:
                skipped += 1
                continue

            lines.append(line)

            if len(lines) == limit:
                process.terminate()
                process.communicate()
                return "".join(lines)

        stderr = process.communicate()[1]

        if process.returncode not in (0, 1):
            raise GitError((stderr or tr(key="git.error.failed")).strip())

    return "".join(lines)


def list_commits(workdir: str, limit: int = 100) -> list[GitCommit]:
    """Load recent commit metadata up to the requested limit"""
    limit = max(1, min(int(limit), 1000))
    output = str(
        _run(
            "log",
            f"--max-count={limit}",
            "--date=short",
            "--format=%H%x1f%h%x1f%ad%x1f%s%x1f%an%x1e",
            workdir=workdir,
            ok_codes=(0, 128),
        )
    )

    commits: list[GitCommit] = []

    for record in output.split("\x1e"):
        fields = record.strip().split("\x1f", 4)

        if len(fields) == 5:
            commits.append(
                GitCommit(
                    sha=fields[0],
                    short_sha=fields[1],
                    date=fields[2],
                    subject=fields[3],
                    author=fields[4],
                )
            )

    return commits


def commit_changes(workdir: str, sha: str) -> tuple[list[GitFile], dict[str, str]]:
    """Load changed files and per-file diffs for one commit"""
    sha = sha.strip()

    if not sha:
        raise GitError(tr(key="git.error.no_commit"))

    raw_status = str(
        _run(
            "show",
            "--format=",
            "--name-status",
            "-M",
            "--no-color",
            sha,
            workdir=workdir,
        )
    )
    raw_stats = cast(
        bytes,
        _run(
            "show",
            "--format=",
            "--numstat",
            "-M",
            "--no-color",
            "-z",
            sha,
            workdir=workdir,
            text=False,
        ),
    )
    stats = _parse_numstat(data=raw_stats)
    files: list[GitFile] = []

    for line in raw_status.splitlines():
        parts = line.split("\t")

        if not line.strip() or not parts or not parts[0]:
            continue

        status = parts[0][:1]
        old_path: str | None = None

        if status in ("R", "C") and len(parts) >= 3:
            old_path = parts[1]
            path = parts[2]
        else:
            path = parts[-1]

        if status == "T":
            status = "M"

        files.append(
            GitFile(
                path=path,
                old_path=old_path,
                status=status,
                stats=stats.get(path, LineStats()),
            )
        )

    diffs: dict[str, str] = {}

    for file in files:
        paths = [file.path]

        if file.old_path:
            paths.insert(0, file.old_path)

        diffs[file.path] = str(
            _run(
                "show",
                "--format=",
                "--no-ext-diff",
                "--no-color",
                "-M",
                sha,
                "--",
                *paths,
                workdir=workdir,
            )
        )

    return files, diffs


def _pathspecs(files: list[GitFile]) -> list[str]:
    """Collect unique current and previous paths from selected files"""
    paths: list[str] = []

    for file in files:
        for path in (file.path, file.old_path):
            if path and path not in paths:
                paths.append(path)

    return paths


def commit_files(workdir: str, files: list[GitFile], message: str) -> str:
    """Commit only the selected files and return the new short commit identifier"""
    message = message.strip()

    if not message:
        raise GitError(tr(key="git.error.empty_message"))

    paths = _pathspecs(files=files)

    if not paths:
        raise GitError(tr(key="git.error.no_files"))

    untracked = [file.path for file in files if file.status == "?"]

    if untracked:
        _run("add", "--", *untracked, workdir=workdir)

    _run("commit", "--only", "-m", message, "--", *paths, workdir=workdir)
    return str(_run("rev-parse", "--short", "HEAD", workdir=workdir)).strip()


def stash_files(workdir: str, files: list[GitFile]) -> str:
    """Stash only the selected changed files"""
    paths = _pathspecs(files=files)

    if not paths:
        raise GitError(tr(key="git.error.no_files"))

    if any(file.old_path for file in files):
        _run("reset", "-q", "HEAD", "--", *paths, workdir=workdir)

    output = str(_run("stash", "push", "-u", "--", *paths, workdir=workdir)).strip()
    return output


def reset_to_commit(workdir: str, sha: str, *, mode: str = "mixed") -> str:
    """Reset the repository to one commit with the requested reset mode"""
    sha = sha.strip()

    if not sha:
        raise GitError(tr(key="git.error.no_commit"))

    if mode not in {"mixed", "hard"}:
        raise GitError(tr(key="git.reset.unknown", mode=mode))

    _run("reset", f"--{mode}", sha, workdir=workdir)
    return str(_run("rev-parse", "--short", "HEAD", workdir=workdir)).strip()
