from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True, kw_only=True)
class TelegramBot:
    """Store one shared bot identity and its authorized chat"""

    bot_id: int
    name: str
    token: str = field(repr=False)
    chat_id: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class TelegramOwner:
    """Identify the process holding a bot transport reservation"""

    instance_id: str
    pid: int
    workdir: str
    state: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TelegramPoolEntry:
    """Describe a bot and its current exclusive ownership"""

    bot: TelegramBot
    occupied: bool
    owner: TelegramOwner | None


@dataclass(frozen=True, slots=True, kw_only=True)
class IncomingAttachment:
    """Identify a Telegram file already saved in the receiving session"""

    path: Path
    name: str
    is_image: bool = False

    def to_history(self) -> dict:
        """Store a photo or file reference without embedding its contents"""
        if self.is_image:
            return {"name": self.name, "path": str(self.path), "is_image": True}

        return {"name": self.name, "path": str(self.path), "uploaded_file": True}


@dataclass(slots=True)
class IncomingMessage:
    """Carry one accepted chat message and its attachments"""

    text: str
    chat_id: int
    user_id: int
    username: str
    message_id: int | None = None
    attachments: tuple[IncomingAttachment, ...] = ()
