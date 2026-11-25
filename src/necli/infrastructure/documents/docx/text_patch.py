from __future__ import annotations

import difflib
import re

from .scan import NAME_RE, TAG_RE
from .symbol_fonts import decode_symbol_char
from .xml_utils import escape_xml_text, unescape_xml_text


def _para_slices(xml: str):
    out = []
    stack = []
    start = None
    for match in TAG_RE.finditer(xml):
        tag = match.group()
        named = NAME_RE.match(tag)
        if not named:
            continue
        name = named.group(1)
        closing = tag.startswith("</")
        self_closing = tag.rstrip().endswith("/>")
        if closing:
            if not stack or stack[-1] != name:
                return []
            stack.pop()
            if name == "w:p" and start is not None and "w:p" not in stack:
                out.append({"start": start, "end": match.end(), "xml": xml[start:match.end()]})
                start = None
        else:
            if name == "w:p" and "w:p" not in stack and not any(
                parent in stack for parent in ("w:tbl", "w:txbxContent", "mc:Fallback")
            ):
                if self_closing:
                    out.append({"start": match.start(), "end": match.end(), "xml": tag})
                else:
                    start = match.start()
            if not self_closing:
                stack.append(name)
    return out


def _visible_tokens(xml: str):
    tokens = []
    stack = []
    text_start = None
    for match in TAG_RE.finditer(xml):
        tag = match.group()
        named = NAME_RE.match(tag)
        if not named:
            continue
        name = named.group(1)
        closing = tag.startswith("</")
        self_closing = tag.rstrip().endswith("/>")
        if closing:
            if name in ("w:t", "w:delText") and text_start is not None:
                tokens.append({"start": text_start[0], "end": match.end(), "text": unescape_xml_text(xml[text_start[1]:match.start()]), "tag": name})
                text_start = None
            if stack:
                stack.pop()
            continue
        blocked = any(parent in stack for parent in ("w:txbxContent", "mc:Fallback", "w:rt"))
        if not blocked and "w:r" in stack:
            if name in ("w:t", "w:delText"):
                if self_closing:
                    tokens.append({"start": match.start(), "end": match.end(), "text": "", "tag": name})
                else:
                    text_start = (match.start(), match.end())
            elif name in ("w:tab", "w:br", "w:cr", "w:noBreakHyphen", "w:sym") and self_closing:
                value = {"w:tab": "\t", "w:br": "\n", "w:cr": "\n", "w:noBreakHyphen": "\u2011", "w:sym": ""}[name]
                if name == "w:br" and re.search(r"\bw:type\s*=\s*(['\"])page\1", tag):
                    value = "\f"
                if name == "w:sym":
                    code = re.search(r"\bw:char\s*=\s*(['\"])([0-9a-fA-F]+)\1", tag)
                    font = re.search(r"\bw:font\s*=\s*(['\"])(.*?)\1", tag)
                    if code:
                        number = int(code.group(2), 16)
                        font_name = ""
                        if font:
                            font_name = font.group(2)
                        value = decode_symbol_char(font_name, number) or ""
                        if not value and 0 <= number <= 0x10FFFF and not 0xD800 <= number <= 0xDFFF:
                            value = chr(number)
                tokens.append({"start": match.start(), "end": match.end(), "text": value})
        if not self_closing:
            stack.append(name)
    return tokens


def _decoded(para_xml):
    return "".join(token["text"] for token in _visible_tokens(para_xml))


def _text_xml(text, tag="w:t"):
    parts = []
    buf = []

    def flush():
        if buf:
            parts.append(f'<{tag} xml:space="preserve">' + escape_xml_text("".join(buf)) + f'</{tag}>')
            buf.clear()

    for char in text:
        if char in "\t\n\f":
            flush()
            parts.append({"\t": "<w:tab/>", "\n": "<w:br/>", "\f": '<w:br w:type="page"/>'}[char])
        else:
            buf.append(char)
    flush()
    return "".join(parts)


def _patch_one(para_xml: str, new_text: str, skip_leading: bool):
    tokens = _visible_tokens(para_xml)
    raw = "".join(token["text"] for token in tokens)
    lead = 0
    if skip_leading and raw.startswith(" "):
        lead = 1
    target = raw[:lead] + new_text
    if raw == target:
        return para_xml
    if not tokens:
        if re.search(r"<w:p\b[^>]*/>$", para_xml):
            return re.sub(r"/\s*>$", "><w:r>" + _text_xml(target) + "</w:r></w:p>", para_xml, count=1)
        end = para_xml.rfind("</w:p>")
        if end < 0:
            return None
        return para_xml[:end] + "<w:r>" + _text_xml(target) + "</w:r>" + para_xml[end:]
    bounds = []
    pos = 0
    for token in tokens:
        bounds.append((pos, pos + len(token["text"])))
        pos += len(token["text"])
    values = [token["text"] for token in tokens]
    changed = set()
    ops = difflib.SequenceMatcher(a=raw, b=target, autojunk=False).get_opcodes()
    for kind, start, end, new_start, new_end in reversed(ops):
        if kind == "equal":
            continue
        indexes = [i for i, (left, right) in enumerate(bounds) if left < end and right > start]
        if not indexes:
            indexes = [i for i, (left, right) in enumerate(bounds) if left <= start <= right]
            if not indexes:
                return None
            indexes = [indexes[-1]]
        first, last = indexes[0], indexes[-1]
        left = max(0, start - bounds[first][0])
        right = max(0, end - bounds[last][0])
        replacement = target[new_start:new_end]
        if first == last:
            values[first] = values[first][:left] + replacement + values[first][right:]
        else:
            values[first] = values[first][:left] + replacement
            for index in range(first + 1, last):
                values[index] = ""
            values[last] = values[last][right:]
        changed.update(range(first, last + 1))
    out = para_xml
    for index in sorted(changed, reverse=True):
        token = tokens[index]
        out = out[:token["start"]] + _text_xml(values[index], token.get("tag", "w:t")) + out[token["end"]:]
    if _decoded(out) != target:
        return None
    return out


def patch_paragraph_texts(entry_xml: str, new_text: str, strip_first_leading_space=False):
    paras = _para_slices(entry_xml)
    if not paras:
        return None
    old = [_decoded(p["xml"]) for p in paras]
    if strip_first_leading_space and old[0].startswith(" "):
        old[0] = old[0][1:]
    if "\n".join(old) == new_text:
        return entry_xml
    if len(paras) == 1:
        patched = _patch_one(paras[0]["xml"], new_text, strip_first_leading_space)
        if patched is None:
            return None
        return entry_xml[:paras[0]["start"]] + patched + entry_xml[paras[0]["end"]:]
    lines = new_text.split("\n")
    if len(lines) != len(paras):
        return None
    out = entry_xml
    for index in range(len(paras) - 1, -1, -1):
        para = paras[index]
        patched = _patch_one(para["xml"], lines[index], index == 0 and strip_first_leading_space)
        if patched is None:
            return None
        out = out[:para["start"]] + patched + out[para["end"]:]
    return out


def _additional_paragraph(template):
    """Copy paragraph and run formatting without duplicating content or identities"""
    properties = re.search(r'<w:pPr\b[^>]*(?:/>|>[\s\S]*?</w:pPr>)', template)
    p_pr = ''
    if properties:
        p_pr = re.sub(r'<w:(?:pPrChange|sectPr)\b[^>]*(?:/>|>[\s\S]*?</w:(?:pPrChange|sectPr)>)', '', properties.group(0))

    r_pr = ''
    for match in re.finditer(r'<w:r\b[^>]*>[\s\S]*?</w:r>', template):
        if not _decoded(match.group(0)):
            continue

        properties = re.search(r'<w:rPr\b[^>]*(?:/>|>[\s\S]*?</w:rPr>)', match.group(0))
        if properties:
            r_pr = re.sub(r'<w:rPrChange\b[^>]*(?:/>|>[\s\S]*?</w:rPrChange>)', '', properties.group(0))
        break

    return f'<w:p>{p_pr}<w:r>{r_pr}<w:t/></w:r></w:p>'


def patch_entry_paragraphs(entry_xml: str, new_text: str, strip_first_leading_space=False):
    paras = _para_slices(entry_xml)
    if not paras:
        return None
    old = [_decoded(p["xml"]) for p in paras]
    if strip_first_leading_space and old[0].startswith(" "):
        old[0] = old[0][1:]
    if "\n".join(old) == new_text:
        return entry_xml
    lines = new_text.split("\n")
    inline_count = sum(text.count("\n") for text in old)
    if len(lines) == len(paras) + inline_count:
        targets = []
        at = 0
        for text in old:
            count = text.count("\n") + 1
            targets.append("\n".join(lines[at:at + count]))
            at += count
    else:
        targets = lines
    result = []
    for index, text in enumerate(targets):
        template_index = min(index, len(paras) - 1)
        template = paras[template_index]["xml"]
        if index >= len(paras):
            template = _additional_paragraph(template=template)
        patched = _patch_one(template, text, strip_first_leading_space and index == 0)
        if patched is None:
            return None
        result.append(patched)
    out = entry_xml
    for index in range(len(paras) - 1, -1, -1):
        para = paras[index]
        replacement = ""
        if index < len(result):
            replacement = result[index]
        elif re.search(r'<w:(?:drawing|pict|object|fldChar|instrText|fldSimple|bookmarkStart|bookmarkEnd|commentRangeStart|commentRangeEnd)\b', para["xml"]):
            replacement = _patch_one(para["xml"], "", False)
            if replacement is None:
                return None
        if index == len(paras) - 1 and len(result) > len(paras):
            replacement += "".join(result[len(paras):])
        out = out[:para["start"]] + replacement + out[para["end"]:]
    return out
