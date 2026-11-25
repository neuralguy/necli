from __future__ import annotations

import re

TAG_RE = re.compile(
    r"<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<\?[\s\S]*?\?>|</?(?:[^<>\"']|\"[^\"]*\"|'[^']*')*>"
)
NAME_RE = re.compile(r"^<\/?\s*([A-Za-z_][\w:.-]*)")


def scan_body(document_xml: str) -> dict:
    m = re.search(r"<w:body(?:\s(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)?>", document_xml)
    if not m:
        raise ValueError("document.xml has no <w:body> element")
    scan_from = m.end()
    elements: list[dict] = []
    stack: list[str] = []
    closed = False
    cur_start = -1
    cur_name = ""
    for t in TAG_RE.finditer(document_xml, scan_from):
        tag = t.group(0)
        if (
            tag.startswith("<!--")
            or tag.startswith("<![")
            or tag.startswith("<?")
            or tag.startswith("<!")
        ):
            continue
        is_closing = tag.startswith("</")
        is_self = (not is_closing) and tag.endswith("/>")
        nm = NAME_RE.match(tag)
        if not nm:
            raise ValueError("invalid tag in document body")
        name = nm.group(1)
        if is_closing:
            if not stack:
                if name == "w:body":
                    closed = True
                    break
                raise ValueError(f"unexpected closing tag </{name}> at body level")
            if stack[-1] != name:
                raise ValueError(f"mismatched closing tag </{name}>, expected </{stack[-1]}>")
            stack.pop()
            if not stack:
                elements.append({"name": cur_name, "start": cur_start, "end": t.end()})
        elif is_self:
            if not stack:
                elements.append({"name": name, "start": t.start(), "end": t.end()})
        else:
            if not stack:
                cur_start, cur_name = t.start(), name
            stack.append(name)
    if not closed:
        raise ValueError("document body is not closed")
    if not elements:
        return {"elements": [], "innerStart": scan_from, "innerEnd": scan_from}
    return {
        "elements": elements,
        "innerStart": elements[0]["start"],
        "innerEnd": elements[-1]["end"],
    }
