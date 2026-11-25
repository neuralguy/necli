from mimetypes import guess_type
from pathlib import Path
from uuid import uuid4

from necli.core.models.telegram import IncomingDocument


def save_telegram_documents(*, documents: tuple[IncomingDocument, ...], directory: Path) -> tuple[list[dict], list[Path]]:
    """Keep extracted text in history and save model images under the owning session"""
    attachments = []
    paths = []

    for document in documents:
        attachment = {"name": document.name, "uploaded_file": True}

        if document.image is None:
            attachment["text"] = document.text
        else:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{uuid4()}{document.image_suffix}"
            path.write_bytes(data=document.image)
            paths.append(path)
            attachment.update(path=str(path), mime=guess_type(url=path.name)[0], is_image=True)

        attachments.append(attachment)

    return attachments, paths
