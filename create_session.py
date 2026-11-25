from uuid import uuid4

from telethon.sync import TelegramClient


def main() -> None:
    """Authorize a Telegram account and save a new session"""
    api_id = int(input("API ID: ").strip())
    api_hash = input("API hash: ").strip()
    session = f"userbot-{uuid4().hex}.session"
    client = TelegramClient(session=session, api_id=api_id, api_hash=api_hash)

    try:
        client.start()
    finally:
        client.disconnect()

    print(f"Сессия сохранена: {session}")


if __name__ == "__main__":
    main()
