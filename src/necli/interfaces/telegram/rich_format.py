from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
from itertools import pairwise
from json import loads
from urllib.parse import urlsplit

from aiogram.types import InputRichMessage
from markdown_it import MarkdownIt
from markdown_it.token import Token

RICH_TEXT_LIMIT = 32_768
RICH_BLOCK_LIMIT = 500
RICH_DEPTH_LIMIT = 16
RICH_MEDIA_LIMIT = 50
RICH_TABLE_COLUMNS = 20

_MARKDOWN = MarkdownIt(config="commonmark", options_update={"html": True}).enable(names=["table", "strikethrough"])
_TAGS = {
    "a": {"href", "name"}, "b": set(), "strong": set(), "i": set(), "em": set(), "u": set(),
    "ins": set(), "s": set(), "strike": set(), "del": set(), "code": {"class"}, "pre": set(),
    "mark": set(), "sub": set(), "sup": set(), "tg-spoiler": set(), "tg-reference": {"name"},
    "tg-emoji": {"emoji-id"}, "tg-time": {"unix", "format"}, "tg-math": set(), "tg-math-block": set(),
    "p": set(), "br": set(), "hr": set(), "footer": set(), "ul": set(), "ol": {"start", "type", "reversed"},
    "li": {"value", "type"}, "input": {"type", "checked"}, "blockquote": {"expandable"}, "cite": set(),
    "aside": set(), "details": {"open"}, "summary": set(), "figure": set(), "figcaption": set(),
    "img": {"src", "alt", "tg-spoiler"}, "video": {"src", "tg-spoiler"}, "audio": {"src"},
    "tg-document": {"src"}, "tg-map": {"lat", "long", "zoom", "width", "height"},
    "tg-collage": set(), "tg-slideshow": set(), "table": {"bordered", "striped", "compact"},
    "thead": set(), "tbody": set(), "tfoot": set(), "caption": set(), "tr": set(),
    "td": {"align", "valign", "colspan", "rowspan"}, "th": {"align", "valign", "colspan", "rowspan"},
    **{f"h{size}": set() for size in range(1, 7)},
}
_VOID = {"br", "hr", "img", "input", "tg-map"}
_HTML_BLOCKS = {
    "p", "pre", "hr", "footer", "ul", "ol", "li", "blockquote", "aside", "details", "figure", "table", "tr",
    "tg-math-block", "tg-map", "tg-collage", "tg-slideshow", "img", "video", "audio", "tg-document",
    *(f"h{size}" for size in range(1, 7)),
}
_MEDIA = {"img", "video", "audio", "tg-document"}


@dataclass(frozen=True, slots=True)
class Answer:
    """Retain the original answer independently of Telegram's delivery format"""

    text: str
    cancelled: bool = False

    @classmethod
    def from_model(cls, *, text: str, cancelled: bool) -> Answer | None:
        """Recognize marker-only cancellations without losing actual partial text"""
        text = text.strip()

        if cancelled and text == "[Interrupted]":
            text = ""

        if text or cancelled:
            return cls(text=text, cancelled=cancelled)

        return None


@dataclass(slots=True)
class Size:
    """Track the independent Telegram limits of one rich fragment"""

    text: int = 0
    blocks: int = 0
    depth: int = 0
    media: int = 0
    columns: int = 0

    def __add__(self, other: Size) -> Size:
        """Combine sibling fragments without compounding their depth or width"""
        return Size(self.text + other.text, self.blocks + other.blocks, max(self.depth, other.depth), self.media + other.media, max(self.columns, other.columns))

    def fits(self) -> bool:
        """Report whether the fragment can fit one Telegram message"""
        return (self.text <= RICH_TEXT_LIMIT and self.blocks <= RICH_BLOCK_LIMIT and self.depth <= RICH_DEPTH_LIMIT
                and self.media <= RICH_MEDIA_LIMIT and self.columns <= RICH_TABLE_COLUMNS)


def _url_allowed(*, value: str, media: bool) -> bool:
    """Accept only supported links and explicit public HTTP media references"""
    try:
        url = urlsplit(url=value)
    except ValueError:
        return False

    if url.scheme in {"http", "https"}:
        return bool(url.hostname) and url.username is None and url.password is None

    if media:
        return url.scheme == "tg" and url.netloc in {"emoji", "time"}

    return value.startswith("#") or url.scheme in {"mailto", "tel"} or (url.scheme == "tg" and url.netloc == "user")


class _RichHTML(HTMLParser):
    """Keep the Telegram formatting dialect without accepting user-defined actions"""

    def __init__(self) -> None:
        """Collect safe markup and independent rendering limits"""
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []
        self.size = Size()
        self.stack: list[str] = []
        self.rows: list[int] = []
        self.complete = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Keep supported tags and attributes, escaping everything else as text"""
        if tag not in _TAGS:
            self.handle_data(data=self.get_starttag_text())
            return

        clean = {}

        for key, value in attrs:
            if key not in _TAGS[tag]:
                continue

            if key in {"src", "href"} and (value is None or not _url_allowed(value=value, media=key == "src")):
                continue

            if tag == "input" and key == "type" and value != "checkbox":
                continue

            clean[key] = value

        if (tag in _MEDIA and "src" not in clean) or (tag == "input" and "type" not in clean):
            self.handle_data(data=self.get_starttag_text())
            return

        attributes = []

        for key, value in clean.items():
            if value is None:
                attributes.append(f" {key}")
            else:
                attributes.append(f' {key}="{escape(value)}"')

        self.parts.append(f"<{tag}{''.join(attributes)}>")

        if tag in _HTML_BLOCKS:
            self.size.blocks += 1

        if tag in _MEDIA and not str(clean["src"]).startswith("tg://"):
            self.size.media += 1

        if tag == "img":
            self.size.text += len((clean.get("alt") or "").encode())

        if tag == "tr":
            self.rows.append(0)

        if tag in {"td", "th"} and self.rows:
            span = clean.get("colspan") or "1"

            if span.isascii() and span.isdecimal():
                self.rows[-1] += int(span[:3])
            else:
                self.rows[-1] += 1

            self.size.columns = max(self.size.columns, self.rows[-1])

        if tag not in _VOID:
            self.stack.append(tag)
            self.size.depth = max(self.size.depth, len(self.stack))

    def handle_endtag(self, tag: str) -> None:
        """Balance nested markup without letting a fragment close its neighbors"""
        if tag not in self.stack:
            self.handle_data(data=f"</{tag}>")
            return

        while self.stack:
            opened = self.stack.pop()
            self.parts.append(f"</{opened}>")

            if opened == "tr":
                self.rows.pop()

            if opened == tag:
                break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Normalize self-closing tags for Telegram's rich parser"""
        depth = len(self.stack)
        self.handle_starttag(tag=tag, attrs=attrs)

        if len(self.stack) > depth:
            self.handle_endtag(tag=tag)

    def handle_data(self, data: str) -> None:
        """Preserve literal text without double escaping valid entities"""
        self.parts.append(escape(data, quote=False))
        self.size.text += len(data.encode())

    def handle_entityref(self, name: str) -> None:
        """Decode named entities and emit only escapes understood by Telegram"""
        self.handle_data(data=unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        """Normalize numeric entities to their literal text"""
        self.handle_entityref(name=f"#{name}")

    def finish(self) -> str:
        """Close open tags and mark unfinished input for draft rendering"""
        self.close()
        self.complete = not self.stack

        while self.stack:
            self.handle_endtag(tag=self.stack[-1])

        return "".join(self.parts)


def _measure(*, tokens: list[Token], markup: _RichHTML) -> None:
    """Check Markdown structure without translating away Telegram's native dialect"""
    columns = 0

    for token in tokens:
        if token.type in {"html_block", "html_inline"}:
            markup.feed(data=token.content)
            continue

        if token.type == "image":
            if _url_allowed(value=token.attrGet(name="src") or "", media=True):
                markup.size.media += 1

            markup.size.text += len(token.content.encode()) + len((token.attrGet(name="title") or "").encode())
            continue

        if token.type == "tr_open":
            columns = 0

        if token.type in {"th_open", "td_open"}:
            columns += 1
            markup.size.columns = max(markup.size.columns, columns)

        if token.type in {"paragraph_open", "heading_open", "blockquote_open", "list_item_open", "ordered_list_open", "bullet_list_open", "table_open", "tr_open", "hr", "fence", "code_block"}:
            markup.size.blocks += 1

        markup.size.depth = max(markup.size.depth, token.level + len(markup.stack))

        if token.children:
            _measure(tokens=token.children, markup=markup)
        else:
            markup.size.text += len(token.content.encode())


def _escape_action_tags(*, text: str) -> str:
    """Keep bot actions literal outside trusted card and attachment builders"""
    # Match the opening angle bracket of a Telegram action or draft-only tag, including closing tags
    return re.sub(pattern=r"<(?=/?tg-(?:button(?:-row)?|thinking)\b)", repl="&lt;", string=text, flags=re.IGNORECASE)


def _safe_markdown(*, source: str, tokens: list[Token], draft: bool) -> tuple[str, Size]:
    """Keep Telegram Markdown while sanitizing only actual embedded HTML tokens"""
    markup = _RichHTML()
    _measure(tokens=tokens, markup=markup)
    markup.finish()

    if draft and not markup.complete:
        return "", markup.size

    scan = 0
    parts = []
    tags = _RichHTML()

    for token in tokens:
        for candidate in token.children or [token]:
            if candidate.type not in {"html_block", "html_inline"}:
                if candidate.type in {"code_inline", "fence", "code_block"} and candidate.content:
                    position = source.find(candidate.content, scan)

                    if position >= 0:
                        parts.append(_escape_action_tags(text=source[scan:position]))
                        parts.append(source[position:position + len(candidate.content)])
                        scan = position + len(candidate.content)

                continue

            position = source.find(candidate.content, scan)

            if position < 0:
                literal = escape(source, quote=False)
                return f"<pre>{literal}</pre>\n\n", Size(text=len(source.encode()), blocks=1, depth=1)

            parts.append(_escape_action_tags(text=source[scan:position]))
            tags.feed(data=candidate.content)
            parts.extend(tags.parts)
            tags.parts.clear()
            scan = position + len(candidate.content)

    parts.append(_escape_action_tags(text=source[scan:]))
    parts.append(tags.finish())
    return "".join(parts), markup.size


def _table_sections(*, source: str, tokens: list[Token]) -> list[str]:
    """Split a long top-level Markdown table at rows and repeat its header"""
    lines = source.splitlines(keepends=True)
    rows = [token.map for token in tokens if token.type == "tr_open" and token.map is not None]

    if len(rows) < 3:
        return []

    header = "".join(lines[:rows[1][0]])
    sections = []
    part = header
    row_count = 0
    header_size = len(header.encode())
    page_size = header_size

    for start, end in rows[1:]:
        row = "".join(lines[start:end])

        row_size = len(row.encode())

        if header_size + row_size > RICH_TEXT_LIMIT:
            return []

        if row_count and (page_size + row_size > RICH_TEXT_LIMIT or row_count >= RICH_BLOCK_LIMIT - 2):
            sections.append(f"{part.rstrip()}\n\n")
            part = header
            row_count = 0
            page_size = header_size

        part += row
        row_count += 1
        page_size += row_size

    sections.append(f"{part.rstrip()}\n\n")
    return sections


def _draft_tail(*, text: str, tokens: list[Token]) -> bool:
    """Identify a trailing block that a later streaming snapshot may finish"""
    if text.endswith("\n\n"):
        return False

    if tokens and tokens[0].type == "fence":
        closing = text.rstrip().splitlines()[-1].strip()
        marker = tokens[0].markup
        return len(text.splitlines()) == 1 or closing.rstrip(marker[0]) != "" or len(closing) < len(marker)

    if tokens and tokens[0].type == "table_open":
        last = text.rstrip().splitlines()[-1]
        return not last.endswith("|")

    return (text.count("`") % 2 != 0 or text.count("$") % 2 != 0 or text.count("$$") % 2 != 0
            or text.count("[") > text.count("]") or text.count("](") > text.count(")")
            or text.count("**") % 2 != 0 or text.count("||") % 2 != 0)


def rich_answer(*, text: str, draft: bool = False) -> tuple[list[InputRichMessage], bool]:
    """Fit complete native blocks into pages and signal when original Markdown must accompany them"""
    if not text.strip():
        return [], False

    lines = text.splitlines(keepends=True)
    tokens = _MARKDOWN.parse(src=text)
    starts = sorted({token.map[0] for token in tokens if token.map and token.level == 0})
    boundaries = [0]
    balance = _RichHTML()
    math_open = False

    for left, right in pairwise(sorted({0, *starts, len(lines)})):
        fragment = "".join(lines[left:right])

        for token in _MARKDOWN.parse(src=fragment):
            for child in token.children or [token]:
                if child.type in {"html_block", "html_inline"}:
                    balance.feed(data=child.content)
                elif child.type == "text" and child.content.count("$$") % 2:
                    math_open = not math_open

        balance.parts.clear()

        if not (balance.stack or math_open) or right == len(lines):
            boundaries.append(right)
    pages = []
    parts = []
    size = Size()
    needs_source = False

    for start, end in pairwise(boundaries):
        source = "".join(lines[start:end])
        section = _MARKDOWN.parse(src=source)
        safe, measured = _safe_markdown(source=source, tokens=section, draft=draft)
        fragments = [(safe, measured)]

        if draft and (not safe or measured.media or (end == len(lines) and _draft_tail(text=source, tokens=section))):
            literal = escape(source, quote=False).replace("\n", "<br>")
            fragments = [(f"<p>{literal}</p>\n\n", Size(text=len(source.encode()), blocks=1, depth=1))]
        elif not draft and not measured.fits() and section and section[0].type == "table_open":
            table = _table_sections(source=source, tokens=section)

            if table:
                fragments = [_safe_markdown(source=value, tokens=_MARKDOWN.parse(src=value), draft=False) for value in table]

        if section and section[0].type == "table_open" and len(fragments) > 1 and parts:
            pages.append(InputRichMessage(markdown="".join(parts), skip_entity_detection=True))
            parts = []
            size = Size()

        for fragment_index, (safe, measured) in enumerate(fragments):
            if not measured.fits():
                needs_source = True
                continue

            if parts and (fragment_index or not (size + measured).fits()):
                if draft:
                    return [InputRichMessage(markdown="".join(parts), skip_entity_detection=True)], needs_source

                pages.append(InputRichMessage(markdown="".join(parts), skip_entity_detection=True))
                parts = []
                size = Size()

            parts.append(safe)
            size += measured

        if draft and (needs_source or not parts):
            break

    if parts and "".join(parts).strip():
        pages.append(InputRichMessage(markdown="".join(parts), skip_entity_detection=True))

    if len(pages) > 1 and any(marker in text for marker in ("[^", "](#", 'href="#')):
        needs_source = True

    if draft and not pages:
        prefix = text.encode()[:RICH_TEXT_LIMIT - len("…".encode())].decode(errors="ignore")
        literal = escape(prefix, quote=False).replace("\n", "<br>")
        pages.append(InputRichMessage(html=f"<p>{literal}…</p>", skip_entity_detection=True))

    return pages, needs_source


def _adapt_rich_response(*, value: object) -> None:
    """Keep nested quotes and TON address text readable with aiogram 3.31"""
    if isinstance(value, dict):
        if value.get("type") == "ton_address" and "address" in value:
            value["type"] = "code"

        if value.get("type") == "expandable_blockquote" and "blocks" in value and "text" not in value:
            value["text"] = ""

        for child in value.values():
            _adapt_rich_response(value=child)
    elif isinstance(value, list):
        for child in value:
            _adapt_rich_response(value=child)


def telegram_json(data: str) -> object:
    """Decode Telegram JSON with the current shape of expandable quotations"""
    payload = loads(data)

    if '"expandable_blockquote"' in data or '"ton_address"' in data:
        _adapt_rich_response(value=payload)

    return payload
