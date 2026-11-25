from dataclasses import dataclass, field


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


@dataclass(slots=True)
class IncomingMessage:
    text: str
    chat_id: int
    user_id: int
    username: str
    images: list[bytes] = field(default_factory=list)
    message_id: int | None = None
