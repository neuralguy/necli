from __future__ import annotations

import re

from .models import NoteInfo
from .text_patch import _decoded, _para_slices, patch_entry_paragraphs
from .xml_utils import escape_xml_attr, escape_xml_text, unescape_xml_text

ROOT = {"footnote": "w:footnotes", "endnote": "w:endnotes"}
ENTRY = {"footnote": "w:footnote", "endnote": "w:endnote"}
NOTE_PART_PATH = {"footnote": "word/footnotes.xml", "endnote": "word/endnotes.xml"}
NOTE_REL_TYPE = {
    "footnote": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
    "endnote": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes",
}
NOTE_CONTENT_TYPE = {
    "footnote": "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
    "endnote": "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
}
NOTE_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)


def _entry_matches(xml, entry):
    return re.finditer(rf"<{entry}\b(?P<attrs>[^>]*?)(?:/\s*>|>(?P<body>[\s\S]*?)</{entry}\s*>)", xml)


def _entries(xml: str, kind: str):
    out = []
    entry = ENTRY[kind]
    seen = set()
    for m in _entry_matches(xml, entry):
        attrs = m.group("attrs") or ""
        if re.search(r"\bw:type\s*=", attrs):
            continue
        idm = re.search(r"\bw:id\s*=\s*(['\"])(.*?)\1", attrs)
        if not idm or not idm.group(2):
            raise ValueError("note is missing an id")
        note_id = unescape_xml_text(idm.group(2))
        if note_id in seen:
            raise ValueError(f"duplicate note id: {note_id}")
        seen.add(note_id)
        paras = []
        for para in _para_slices(m.group("body") or ""):
            p = para["xml"]
            text = _decoded(p)
            if not paras and re.search(r"<w:(?:footnoteRef|endnoteRef)\b", p):
                text = re.sub(r"^ ", "", text, count=1)
            paras.append(text)
        out.append({"id": note_id, "text": "\n".join(paras), "xml": m.group(0)})
    return out


def parse_notes_xml(xml: str, kind: str) -> list[NoteInfo]:
    return [NoteInfo(id=e["id"], text=e["text"]) for e in _entries(xml, kind)]


def _separators(kind: str) -> str:
    e = ENTRY[kind]
    return (
        f'<{e} w:type="separator" w:id="-1"><w:p><w:pPr><w:spacing w:after="0" w:line="240" '
        f'w:lineRule="auto"/></w:pPr><w:r><w:separator/></w:r></w:p></{e}>'
        f'<{e} w:type="continuationSeparator" w:id="0"><w:p><w:pPr><w:spacing w:after="0" '
        f'w:line="240" w:lineRule="auto"/></w:pPr><w:r><w:continuationSeparator/></w:r></w:p></{e}>'
    )


def _note_xml(kind: str, n: NoteInfo) -> str:
    e = ENTRY[kind]
    ref = "w:footnoteRef" if kind == "footnote" else "w:endnoteRef"
    paras = []
    for i, line in enumerate(n.text.split("\n")):
        ref_run = (
            (
                f'<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><{ref}/></w:r>'
                '<w:r><w:t xml:space="preserve"> </w:t></w:r>'
            )
            if i == 0
            else ""
        )
        text_run = (
            ""
            if line == ""
            else f'<w:r><w:t xml:space="preserve">{escape_xml_text(line)}</w:t></w:r>'
        )
        paras.append(f"<w:p>{ref_run}{text_run}</w:p>")
    return f'<{e} w:id="{escape_xml_attr(n.id)}">{"".join(paras)}</{e}>'


def build_notes_xml(kind: str, notes: list[NoteInfo], original_xml=None) -> str:
    entry = ENTRY[kind]
    structural = ""
    originals = {}
    if original_xml:
        structural = "".join(m.group(0) for m in _entry_matches(original_xml, entry) if re.search(r"\bw:type\s*=", m.group("attrs") or ""))
        for e in _entries(original_xml, kind):
            originals[e["id"]] = e
    if not structural and not original_xml:
        structural = _separators(kind)
    reserved = set()
    for match in _entry_matches(structural, entry):
        idm = re.search(r"\bw:id\s*=\s*(['\"])(.*?)\1", match.group("attrs") or "")
        if idm:
            reserved.add(unescape_xml_text(idm.group(2)))
    body = []
    seen = set()
    for n in notes:
        if not n.id or n.id in seen:
            raise ValueError(f"missing or duplicate note id: {n.id!r}")
        if n.id in reserved:
            raise ValueError(f"note id reserved for separator: {n.id}")
        seen.add(n.id)
        orig = originals.get(n.id)
        if not orig:
            body.append(_note_xml(kind, n))
        elif orig["text"] == n.text:
            body.append(orig["xml"])
        else:
            has_ref = bool(re.search(r"<w:(?:footnoteRef|endnoteRef)\b", orig["xml"]))
            patched = patch_entry_paragraphs(
                orig["xml"], n.text, strip_first_leading_space=has_ref
            )
            if patched is None and re.search(r'/\s*>$', orig["xml"]):
                generated = _note_xml(kind, n)
                inner = generated[generated.index('>') + 1:generated.rfind(f'</{entry}>')]
                patched = re.sub(r'/\s*>$', '>' + inner + f'</{entry}>', orig["xml"], count=1)
            if patched is None:
                raise ValueError(f"cannot safely edit note {n.id} without losing formatting")
            body.append(patched)
    root = f'<{ROOT[kind]} {NOTE_NS}>'
    if original_xml:
        opening = re.search(rf'<{ROOT[kind]}\b[^>]*>', original_xml)
        if opening:
            root = re.sub(r'/\s*>$', '>', opening.group(0))
            for declaration in NOTE_NS.split(' '):
                if declaration.split('=')[0] + '=' not in root:
                    root = root[:-1] + ' ' + declaration + '>'

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f"{root}{structural}{''.join(body)}</{ROOT[kind]}>"
    )
