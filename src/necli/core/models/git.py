from dataclasses import dataclass


class GitError(RuntimeError):
    """Carry a repository operation failure"""


@dataclass(frozen=True)
class LineStats:
    """Store modified, added and deleted line counts"""

    modified: int = 0
    added: int = 0
    deleted: int = 0

    def __add__(self, other: "LineStats") -> "LineStats":
        """Combine line-count summaries"""
        return LineStats(
            modified=self.modified + other.modified,
            added=self.added + other.added,
            deleted=self.deleted + other.deleted,
        )


@dataclass(frozen=True)
class GitFile:
    """Store one changed path and its line counts"""

    path: str
    old_path: str | None = None
    status: str = "M"
    stats: LineStats = LineStats()


@dataclass(frozen=True)
class GitSnapshot:
    """Store repository branch and changed-file facts"""

    root: str
    branch: str
    files: list[GitFile]

    @property
    def total(self) -> LineStats:
        """Aggregate line counts across changed files"""
        result = LineStats()

        for file in self.files:
            result += file.stats

        return result


@dataclass(frozen=True)
class GitCommit:
    """Store commit identifiers and display metadata"""

    sha: str
    short_sha: str
    date: str
    subject: str
    author: str = ""
