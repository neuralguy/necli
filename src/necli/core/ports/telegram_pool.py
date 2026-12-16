from typing import Protocol

from necli.core.models.telegram import TelegramBot, TelegramOwner, TelegramPoolEntry


class TelegramLease(Protocol):
    """Hold exclusive ownership until all bot operations have finished"""

    bot: TelegramBot

    def set_state(self, *, state: str) -> None:
        """Publish the transport state while ownership is held"""

    def set_chat_id(self, *, chat_id: int) -> None:
        """Update the authorized chat while an idle reservation is held"""

    def release(self) -> None:
        """Release the reservation without deleting its lock file"""


class TelegramPoolRepository(Protocol):
    """Persist the shared catalog and coordinate independent processes"""

    def topics(self, *, bot_id: int, chat_id: int, workdir: str) -> dict[int, tuple[str, bool]]:
        """Read session identities and automatic naming flags by thread"""

    def bind_topic(self, *, bot_id: int, chat_id: int, workdir: str, thread: int, session_id: str | None, automatic: bool) -> None:
        """Assign a session to a thread or remove the association"""

    def list_bots(self) -> list[TelegramPoolEntry]:
        """Read a fresh catalog with live ownership information"""

    def save(self, *, bot: TelegramBot) -> None:
        """Insert or update a bot only while it is unowned"""

    def delete(self, *, bot_id: int) -> None:
        """Remove an unowned bot from the catalog"""

    def acquire(self, *, bot_id: int, owner: TelegramOwner) -> TelegramLease | None:
        """Atomically reserve a catalog bot or report contention"""

    def migrate(self, *, bot: TelegramBot | None) -> None:
        """Import the previous single-bot configuration exactly once"""
