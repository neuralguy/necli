from typing import Protocol

from necli.core.models.git import GitCommit, GitFile, GitSnapshot


class GitRepository(Protocol):
    """Read repository state and apply selected-file operations"""

    def load_snapshot(self, *, workdir: str) -> GitSnapshot:
        """Read branch and changed-file state"""

    def file_diff(self, *, workdir: str, file: GitFile, offset: int = 0, limit: int = 500) -> str:
        """Read one page of a changed-file diff"""

    def list_commits(self, *, workdir: str, limit: int = 100) -> list[GitCommit]:
        """Read recent commit metadata"""

    def commit_changes(self, *, workdir: str, sha: str) -> tuple[list[GitFile], dict[str, str]]:
        """Read changed files and diffs for one commit"""

    def commit_files(self, *, workdir: str, files: list[GitFile], message: str) -> str:
        """Commit selected files and return the new identifier"""

    def stash_files(self, *, workdir: str, files: list[GitFile]) -> str:
        """Stash selected files"""

    def reset_to_commit(self, *, workdir: str, sha: str, mode: str = "mixed") -> str:
        """Reset to a selected commit"""
