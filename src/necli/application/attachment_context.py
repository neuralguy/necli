from collections.abc import Iterable, Mapping
from html import escape

from necli.core.models.session import Message


def sync_image_descriptions(*, messages: Iterable[Message], descriptions: Mapping[str, str]) -> bool:
    """Copy model descriptions onto active image references and report changes"""
    updated = False

    for message in messages:
        for attachment in message.attachments:
            if not attachment.get("is_image"):
                continue

            description = descriptions.get(attachment.get("path", ""))

            if description and attachment.get("description") != description:
                attachment["description"] = description
                updated = True

    return updated


def append_attachment_context(*, text: str, attachments: list) -> str:
    """Append file references after the user text without changing the stored caption"""
    parts = []

    if text:
        parts.append(text)

    for item in attachments:
        if not isinstance(item, dict) or not item.get("uploaded_file"):
            continue

        name = escape(s=item["name"])

        if "path" in item and not item.get("is_image"):
            path = escape(s=item["path"])
            parts.append(f'<attachment name="{name}" path="{path}" />')
        elif item.get("is_image"):
            parts.append(f'<attachment name="{name}" type="image" />')
        else:
            parts.append(f'<attachment name="{name}">\n{item["text"]}\n</attachment>')

    return "\n\n".join(parts)
