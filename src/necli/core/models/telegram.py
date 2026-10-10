from dataclasses import dataclass


@dataclass(slots=True)
class IncomingMessage:
    text: str
    chat_id: int
    user_id: int
    username: str
