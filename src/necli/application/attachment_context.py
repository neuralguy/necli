from html import escape


def append_attachment_context(*, text: str, attachments: list) -> str:
    """Append named file content after the user text without changing the stored caption"""
    parts = []

    if text:
        parts.append(text)

    for item in attachments:
        if not isinstance(item, dict) or not item.get("uploaded_file"):
            continue

        name = escape(s=item["name"])

        if item.get("is_image"):
            parts.append(f'<attachment name="{name}" type="image" />')
        else:
            parts.append(f'<attachment name="{name}">\n{item["text"]}\n</attachment>')

    return "\n\n".join(parts)
