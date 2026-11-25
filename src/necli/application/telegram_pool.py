from necli.core.models.telegram import TelegramBot, TelegramOwner, TelegramPoolEntry
from necli.core.ports.telegram_pool import TelegramLease, TelegramPoolRepository


class TelegramPoolService:
    """Manage shared bot identities and reservations for one terminal instance"""

    def __init__(self, *, repository: TelegramPoolRepository, instance_id: str, pid: int, workdir: str) -> None:
        """Bind catalog access to the identity of this process"""
        self.repository = repository
        self.instance_id = instance_id
        self.pid = pid
        self.workdir = workdir

    def list_bots(self) -> list[TelegramPoolEntry]:
        """Return the current shared catalog and ownership"""
        return self.repository.list_bots()

    def save(self, *, token: str, name: str, chat_id: str) -> None:
        """Normalize manual bot credentials before persisting the shared entry"""
        token = token.strip()
        prefix, separator, secret = token.partition(":")

        if not separator or not prefix.isascii() or not prefix.isdecimal() or not secret or int(prefix) <= 0:
            raise ValueError("Invalid bot token")

        parsed_chat_id = None
        chat_id = chat_id.strip()

        if chat_id:
            parsed_chat_id = int(chat_id)

            if parsed_chat_id == 0:
                raise ValueError("Chat ID must not be zero")

        self.repository.save(bot=TelegramBot(
            bot_id=int(prefix), name=name.strip() or prefix, token=token, chat_id=parsed_chat_id,
        ))

    def delete(self, *, bot_id: int) -> None:
        """Remove an unowned bot from the pool"""
        self.repository.delete(bot_id=bot_id)

    def acquire(self, *, bot_id: int) -> TelegramLease | None:
        """Reserve a bot on behalf of this instance"""
        return self.repository.acquire(bot_id=bot_id, owner=TelegramOwner(
            instance_id=self.instance_id, pid=self.pid, workdir=self.workdir, state="connecting",
        ))

    def migrate(self, *, token: str, chat_id: str) -> None:
        """Import a valid legacy configuration once without blocking an empty pool"""
        bot = None
        token = token.strip()

        if token:
            prefix, separator, secret = token.partition(":")

            if not separator or not prefix.isascii() or not prefix.isdecimal() or not secret or int(prefix) <= 0:
                raise ValueError("Invalid legacy bot token")

            parsed_chat_id = None

            if chat_id.strip():
                parsed_chat_id = int(chat_id.strip())

            bot = TelegramBot(bot_id=int(prefix), name=prefix, token=token, chat_id=parsed_chat_id)

        self.repository.migrate(bot=bot)
