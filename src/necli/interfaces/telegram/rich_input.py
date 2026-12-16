from collections.abc import Iterator

from aiogram.types import RichBlock, RichMessage, RichText, TextQuote
from aiogram.types.rich_text_union import RichTextUnion
from pydantic import TypeAdapter

_RICH_QUOTE_TEXT = TypeAdapter(RichTextUnion)


def _inline(*, value: str | list | RichText | None) -> str:
    """Preserve the visible text and the useful targets of rich inline entities"""
    if isinstance(value, str):
        return value

    if isinstance(value, list):
        return "".join(_inline(value=item) for item in value)

    if value is None:
        return ""

    if value.type == "custom_emoji":
        return value.alternative_text

    if value.type == "mathematical_expression":
        return f"${value.expression}$"

    text = _inline(value=getattr(value, "text", None))

    if value.type == "url" and text != value.url:
        return f"[{text}]({value.url})"

    if value.type == "code":
        return f"`{text}`"

    if value.type == "bold":
        return f"**{text}**"

    if value.type == "italic":
        return f"*{text}*"

    return text


def child_blocks(*, block: RichBlock) -> Iterator[RichBlock]:
    """Traverse nested sections and list items, including API 10.5 quotations"""
    if block.type == "list":
        for item in block.items:
            yield from item.blocks

        return

    children = getattr(block, "blocks", ())

    for child in children:
        if isinstance(child, dict):
            yield RichMessage.model_validate({"blocks": [child]}).blocks[0]
        else:
            yield child


def _block_text(*, block: RichBlock) -> str:
    """Represent the rich document as structured context for the agent"""
    match block.type:
        case "heading":
            return f"{'#' * block.size} {_inline(value=block.text)}"
        case "pre":
            fence = "```"

            code = _inline(value=block.text)

            while fence in code:
                fence += "`"

            return f"{fence}{block.language or ''}\n{code}\n{fence}"
        case "mathematical_expression":
            return f"$$\n{block.expression}\n$$"
        case "divider":
            return "---"
        case "table":
            rows = [" | ".join(_inline(value=cell.text) for cell in row) for row in block.cells]
            return "\n".join(rows)
        case "list":
            items = []

            for item in block.items:
                label = item.label or "-"

                if item.has_checkbox:
                    label = "- [ ]"

                    if item.is_checked:
                        label = "- [x]"

                body = "\n\n".join(filter(None, (_block_text(block=child) for child in item.blocks)))
                items.append(f"{label} {body.replace(chr(10), chr(10) + '  ')}")

            return "\n".join(items)
        case "details":
            title = _inline(value=block.summary)
        case "map":
            location = block.location
            return f"{location.latitude}, {location.longitude}"
        case "buttons":
            return ""
        case _:
            title = _inline(value=getattr(block, "text", None))

    caption = getattr(block, "caption", None)
    sections = [title]

    if caption is not None:
        sections.extend((_inline(value=caption.text), _inline(value=caption.credit)))

    sections.extend(_block_text(block=child) for child in child_blocks(block=block))
    return "\n\n".join(filter(None, sections))


def rich_text(*, message: RichMessage) -> str:
    """Extract a user-submitted rich document without interpreting its buttons as commands"""
    return "\n\n".join(filter(None, (_block_text(block=block) for block in message.blocks)))


def quote_context(*, text: TextQuote) -> str:
    """Keep the Telegram quote visually and semantically separate from user instructions"""
    values = getattr(text, "rich_texts", None)

    if values is None:
        return ""

    quote = _inline(value=_RICH_QUOTE_TEXT.validate_python(values))
    return "\n".join(f"> {line}" for line in quote.splitlines())


def rich_files(*, blocks: list[RichBlock]) -> Iterator[tuple[str, str, str | None]]:
    """Yield the largest photo and each usable rich attachment in display order"""
    for block in blocks:
        if block.type == "photo":
            yield "photo", block.photo[-1].file_id, None
        elif block.type in {"animation", "audio", "document", "video", "voice_note"}:
            media = getattr(block, block.type)
            yield block.type, media.file_id, getattr(media, "file_name", None)
        else:
            yield from rich_files(blocks=list(child_blocks(block=block)))
