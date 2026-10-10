from collections.abc import Callable


def _build_multimodal_content(
    *, text: str, image_paths: list, read_images: Callable[..., list[dict]]
) -> list[dict]:
    """Build neutral multimodal content through the supplied image acquisition boundary"""
    parts: list[dict] = []

    if text:
        parts.append({"type": "text", "text": text})

    parts.extend(read_images(image_paths=image_paths))
    return parts


def replace_images_with_text(messages: list, replacement: str) -> bool:
    """Replace multimodal image parts in messages with a text fallback"""
    replaced = False

    for message in list(messages):
        content = getattr(message, "content", None)

        if not isinstance(content, list):
            continue

        if not any(isinstance(part, dict) and part.get("type") == "image_url" for part in content):
            continue

        text_parts = [
            part
            for part in content
            if not (isinstance(part, dict) and part.get("type") == "image_url")
        ]
        text_parts.append({"type": "text", "text": replacement})
        message.content = text_parts
        replaced = True

    return replaced
