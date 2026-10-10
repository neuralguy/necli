from typing import Protocol

from necli.core.models.update import UpdateInfo


class UpdateService(Protocol):
    """Own update state, remote revision checks and explicit user actions."""

    def check(self) -> UpdateInfo:
        """Check the remote when the configured interval has elapsed."""

    def should_prompt(self, *, info: UpdateInfo) -> bool:
        """Decide whether the remote revision should be shown to this user."""

    def mark_skipped_until_next(self, *, remote_sha: str) -> None:
        """Defer another offer until the remote revision changes."""

    def apply_update(self, *, branch: str) -> tuple[bool, str]:
        """Fast-forward the current repository and synchronize dependencies."""
