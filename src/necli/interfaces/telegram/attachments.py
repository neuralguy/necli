from pathlib import Path
from uuid import uuid4

from aiogram import Bot
from aiogram.types import Message

from necli.core.models.telegram import IncomingAttachment
from necli.interfaces.telegram.rich_input import rich_files


def message_files(*, message: Message) -> list[tuple[str, str, str | None]]:
    """Select the downloadable files and the largest variant of each photo"""
    files = []

    for kind in ("animation", "audio", "document", "live_photo", "sticker", "video", "video_note"):
        media = getattr(message, kind, None)

        if media is not None and not (kind == "document" and message.animation is not None):
            files.append((kind, media.file_id, getattr(media, "file_name", None)))

    if message.photo:
        files.append(("photo", message.photo[-1].file_id, None))

    live_photo = getattr(message, "live_photo", None)

    if live_photo is not None:
        files.append(("photo", live_photo.photo[-1].file_id, None))

    paid_media = getattr(message, "paid_media", None)

    if paid_media is not None:
        for item in paid_media.paid_media:
            if item.type == "photo":
                files.append(("photo", item.photo[-1].file_id, None))
            elif item.type == "video":
                files.append(("video", item.video.file_id, item.video.file_name))

    if message.rich_message is not None:
        files.extend(rich_files(blocks=message.rich_message.blocks))

    return files


async def download_attachment(*, bot: Bot, directory: Path, kind: str, file_id: str, filename: str | None) -> IncomingAttachment:
    """Stream one file to disk and publish its path only after download completes"""
    file = await bot.get_file(file_id=file_id)

    if file.file_path is None:
        raise ValueError("Telegram did not provide a download path")

    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(character for character in name if character.isprintable())

    if name in {"", ".", ".."}:
        suffix = Path(file.file_path).suffix

        if not suffix and kind == "photo":
            suffix = ".jpg"

        name = f"{kind}{suffix}"

    upload = directory / uuid4().hex
    upload.mkdir(parents=True)
    path = upload / name
    pending = upload / f"{uuid4().hex}.part"

    try:
        await bot.download_file(file_path=file.file_path, destination=pending)
        pending.replace(target=path)
    except BaseException:
        pending.unlink(missing_ok=True)
        upload.rmdir()
        raise

    return IncomingAttachment(path=path, name=name, is_image=kind == "photo")
