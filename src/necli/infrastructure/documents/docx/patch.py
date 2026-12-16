from __future__ import annotations

import base64
import copy
import datetime
import io
import math
import mimetypes
import posixpath
import re
import zipfile

from necli.infrastructure.documents.docx.serialization import paragraph_format_from_json
from necli.infrastructure.documents.docx.table_format import table_styles_xml
from necli.infrastructure.documents.docx.table_layout import patch_table

from .blank import BLANK_NUMBERING_XML, abstract_num_xml
from .chart import (
    CHART_WORKBOOK_REL_TYPE,
    build_chart_part_xml,
    build_chart_workbook_xlsx,
)
from .generate import (
    allocate_revision_id,
    apply_image_wrap,
    generate_paragraph_xml,
    generate_table_model_xml,
    inline_runs_xml,
    merge_r_pr_model,
    revision_id,
    split_xml_children,
)
from .ink import (
    INK_MEDIA_PATH_RE,
    INK_MEDIA_PREFIX,
    INK_REL_RE,
    anchored_ink_run_xml,
    inject_ink_runs_into_paragraph,
    strip_ink_runs,
)
from .models import (
    TOTAL_PAGES_MARK,
    CommentInfo,
    GeneratedBlock,
    NoteInfo,
    RevisionInfo,
    Run,
    SourceInfo,
    normalize_note_ref,
)
from .notes import NOTE_CONTENT_TYPE, NOTE_PART_PATH, NOTE_REL_TYPE, build_notes_xml
from .protection import DEFAULT_SPIN_COUNT, MAX_SPIN_COUNT, _validated_spin
from .section import (
    apply_page_num_type,
    apply_section_settings,
    apply_section_start_type,
    section_text_width,
)
from .sources import (
    CUSTOM_XML_REL_TYPE,
    build_sources_item_props_xml,
    build_sources_xml,
)
from .text_patch import _decoded, _para_slices, _patch_one, patch_entry_paragraphs
from .theme import (
    THEME_CONTENT_TYPE,
    THEME_PART_PATH,
    THEME_REL_TYPE,
    apply_theme_colors,
    apply_theme_fonts,
    build_theme_xml,
)
from .watermark import WATERMARK_NS, watermark_paragraph_xml
from .xml_utils import EMU_PER_PX, escape_xml_attr, escape_xml_text, unescape_xml_text

HYPERLINK_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
)
IMAGE_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
)
HF_REL_TYPE = {
    "header": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header",
    "footer": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer",
}
NUMBERING_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering"
)
COMMENTS_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
)
COMMENTS_EXT_REL_TYPE = (
    "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"
)
SETTINGS_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings"
)
CHART_REL_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
)
CHART_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CORE_PROPS_PATH = "docProps/core.xml"
IMAGE_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/webp": "webp",
    "image/svg+xml": "svg",
    "image/tiff": "tiff",
    "image/emf": "emf",
    "image/wmf": "wmf",
}
IMAGE_CONTENT_TYPE = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "webp": "image/webp",
    "svg": "image/svg+xml",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "emf": "image/emf",
    "wmf": "image/wmf",
}


def _max_rel_id(rels_xml):
    if not rels_xml:
        return 1000
    mx = 0
    for m in re.finditer(r'\bId\s*=\s*([\'"])rId(\d+)\1', rels_xml):
        mx = max(mx, int(m.group(2)))
    return mx


def _next_image_seq(zf):
    mx = 0
    for name in zf.namelist():
        m = re.match(r"^word/media/necli(\d+)\.", name)
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


def _patch_core_props(xml, saved_at=None):
    if saved_at is None:
        dt = datetime.datetime.now(datetime.timezone.utc)
    else:
        raw = str(saved_at).strip()
        try:
            dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("savedAt must be a valid ISO-8601 timestamp") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
    iso = (
        dt.astimezone(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    modified = f'<dcterms:modified xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="dcterms:W3CDTF">{escape_xml_text(iso)}</dcterms:modified>'
    out, count = re.subn(
        r"<dcterms:modified\b[^>]*(?:/>|>[\s\S]*?</dcterms:modified>)",
        lambda m: modified,
        xml,
        count=1,
    )
    if not count:
        out = out.replace("</cp:coreProperties>", modified + "</cp:coreProperties>", 1)

    def bump(m):
        try:
            return f"{m.group(1)}{int(m.group(2)) + 1}{m.group(3)}"
        except ValueError:
            return m.group(0)

    out = re.sub(r"(<cp:revision>)(\d+)(</cp:revision>)", bump, out)
    return None if out == xml else out


def _build_comments_xml(comments, original_xml=None):
    originals = {}
    if original_xml:
        for m in re.finditer(r"<w:comment\s[^>]*>[\s\S]*?</w:comment>", original_xml):
            cid = re.search(r'w:id="([^"]+)"', m.group(0))
            if cid:
                paras = []
                for p in re.finditer(r"<w:p[\s>][\s\S]*?</w:p>|<w:p/>", m.group(0)):
                    texts = re.findall(r"<w:t(?:\s[^>]*)?>([\s\S]*?)</w:t>", p.group(0))
                    paras.append(
                        "".join(texts)
                        .replace("&lt;", "<")
                        .replace("&gt;", ">")
                        .replace("&quot;", '"')
                        .replace("&apos;", "'")
                        .replace("&amp;", "&")
                    )
                originals[cid.group(1)] = {"text": "\n".join(paras), "xml": m.group(0)}
    body = []
    for c in comments:
        orig = originals.get(c.id if hasattr(c, "id") else c["id"])
        c_id = c.id if hasattr(c, "id") else c["id"]
        c_author = c.author if hasattr(c, "author") else c["author"]
        c_text = c.text if hasattr(c, "text") else c["text"]
        c_initials = c.initials if hasattr(c, "initials") else c.get("initials")
        c_date = c.date if hasattr(c, "date") else c.get("date")
        c_para = c.para_id if hasattr(c, "para_id") else c.get("paraId")
        if orig:
            patched = patch_entry_paragraphs(orig["xml"], c_text)
            if patched is None:
                raise ValueError(f"cannot safely edit comment {c_id} without losing formatting")
            for name, value in (("author", c_author), ("initials", c_initials), ("date", c_date)):
                attr = f'w:{name}'
                pattern = rf'\s+{attr}\s*=\s*([\'"]).*?\1'
                patched = re.sub(pattern, '', patched, count=1)
                if value is not None:
                    patched = re.sub(r'(<w:comment\b)', lambda m, attr=attr, value=value: m.group(1) + f' {attr}="{escape_xml_attr(value)}"', patched, count=1)
            if c_para:
                paras = _para_slices(patched)
                if paras and not any(re.search(rf'\bw14:paraId\s*=\s*([\'"]){re.escape(c_para)}\1', p["xml"]) for p in paras):
                    para = paras[-1]
                    updated = re.sub(r'\s+w14:paraId\s*=\s*([\'"]).*?\1', '', para["xml"], count=1)
                    updated = re.sub(r'<w:p\b', f'<w:p w14:paraId="{escape_xml_attr(c_para)}"', updated, count=1)
                    patched = patched[:para["start"]] + updated + patched[para["end"]:]
            body.append(patched)
            continue
        attrs = f'w:id="{escape_xml_attr(c_id)}" w:author="{escape_xml_attr(c_author)}"'
        if c_initials:
            attrs += f' w:initials="{escape_xml_attr(c_initials)}"'
        if c_date:
            attrs += f' w:date="{escape_xml_attr(c_date)}"'
        lines = c_text.split("\n")
        paras = []
        for i, line in enumerate(lines):
            pid = (
                f' w14:paraId="{escape_xml_attr(c_para)}"'
                if i == len(lines) - 1 and c_para
                else ""
            )
            paras.append(
                f'<w:p{pid}><w:r><w:t xml:space="preserve">{escape_xml_text(line)}</w:t></w:r></w:p>'
            )
        body.append(f"<w:comment {attrs}>{''.join(paras)}</w:comment>")
    root = '<w:comments>'
    if original_xml:
        opening = re.search(r'<w:comments\b[^>]*>', original_xml)
        if opening:
            root = re.sub(r'/\s*>$', '>', opening.group(0))

    for declaration in ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"', 'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'):
        if declaration.split('=')[0] + '=' not in root:
            root = root[:-1] + ' ' + declaration + '>'

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f"{root}{''.join(body)}</w:comments>"
    )


def _build_comments_extended(comments):
    para_of = {}
    for c in comments:
        cid = c.id if hasattr(c, "id") else c["id"]
        pid = c.para_id if hasattr(c, "para_id") else c.get("paraId")
        para_of[cid] = pid
    body = []
    for c in comments:
        pid = c.para_id if hasattr(c, "para_id") else c.get("paraId")
        if not pid:
            continue
        parent = c.parent_id if hasattr(c, "parent_id") else c.get("parentId")
        done = c.done if hasattr(c, "done") else c.get("done", False)
        parent_attr = (
            f' w15:paraIdParent="{escape_xml_attr(para_of[parent])}"'
            if parent and para_of.get(parent)
            else ""
        )
        body.append(
            f'<w15:commentEx w15:paraId="{escape_xml_attr(pid)}"{parent_attr} w15:done="{"1" if done else "0"}"/>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        '<w15:commentsEx xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
        ' xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml" mc:Ignorable="w15">'
        f"{''.join(body)}</w15:commentsEx>"
    )


def _with_watermark_ns(open_tag):
    out = open_tag
    for ns in (
        'xmlns:v="urn:schemas-microsoft-com:vml"',
        'xmlns:o="urn:schemas-microsoft-com:office:office"',
        'xmlns:w10="urn:schemas-microsoft-com:office:word"',
    ):
        if ns.split("=")[0] + "=" not in out:
            out = out[:-1] + " " + ns + ">"
    return out


def _patch_hf_run_formats(xml, runs, field_styles=None):
    """Apply modeled run properties without rebuilding surrounding XML"""
    run_index = 0
    offset = 0

    def consume(text):
        """Map visible characters to the corresponding modeled runs"""
        nonlocal run_index, offset
        chunks = []
        while text:
            while run_index < len(runs) and offset >= len(runs[run_index].text):
                run_index += 1
                offset = 0

            if run_index >= len(runs):
                raise ValueError("header/footer run text does not match the patched paragraph")

            model = runs[run_index]
            count = min(len(text), len(model.text) - offset)
            chunks.append((model, text[:count]))
            text = text[count:]
            offset += count

        return chunks

    def walk(fragment, inside_link=False):
        """Keep container and non-text nodes intact while splitting styled runs"""
        opening = re.match(r'<([\w:.-]+)\b[^>]*>', fragment)
        if not opening or opening.group(0).endswith('/>'):
            return fragment

        name = opening.group(1)
        close = f'</{name}>'
        if not fragment.endswith(close):
            return fragment

        parts = split_xml_children(xml=fragment[opening.end():-len(close)])
        if name == 'w:r':
            if 'necli-opaque=' in fragment and len(parts) == 1:
                chunks = consume(text=_decoded(fragment))
                if chunks and chunks[0][0].note_ref:
                    props = merge_r_pr_model(raw_r_pr='<w:rPr></w:rPr>', run=chunks[0][0], inside_link=inside_link)
                    return opening.group(0) + props + parts[0][1] + close

                return fragment

            if 'necli-field=' in fragment:
                chunks = consume(text=_decoded(fragment))
                field = re.search(r'necli-field="(\d+)"', fragment)
                if field and chunks and field_styles is not None:
                    field_styles[int(field.group(1))] = chunks[0][0]

                return fragment

            raw_pr = next((part for child, part in parts if child == 'w:rPr'), '<w:rPr></w:rPr>')
            groups = []
            pending = ''
            for child, part in parts:
                if child == 'w:rPr':
                    continue

                text = _decoded(f'<w:r>{part}</w:r>')
                if not text:
                    if groups:
                        groups[-1][1] += part
                    else:
                        pending += part
                    continue

                chunks = consume(text=text)
                for model, chunk in chunks:
                    content = part
                    if child in ('w:t', 'w:delText') and chunk != text:
                        content = f'<{child} xml:space="preserve">{escape_xml_text(chunk)}</{child}>'

                    if groups and groups[-1][0] is model:
                        groups[-1][1] += content
                    else:
                        groups.append([model, pending + content])
                        pending = ''

            if not groups:
                return fragment

            if len(groups) > 1 and '<w:rPrChange' in raw_pr:
                raise ValueError("cannot split a run containing a tracked formatting change")

            output = []
            for model, content in groups:
                props = merge_r_pr_model(raw_r_pr=raw_pr, run=model, inside_link=inside_link)
                output.append(opening.group(0) + props + content + close)

            return ''.join(output)

        if name in ('w:pPr', 'w:rPr'):
            return fragment

        nested_link = inside_link or name == 'w:hyperlink'
        return opening.group(0) + ''.join(walk(fragment=part, inside_link=nested_link) for _, part in parts) + close

    result = walk(fragment=xml)
    if ''.join(run.text for run in runs) != _decoded(result):
        raise ValueError("header/footer run text does not match the patched paragraph")

    return result


def _style_hf_opaque(fragment, model):
    """Merge run properties into modeled ruby, math, or note fragments"""
    def style_run(match):
        """Update one run without replacing its contents"""
        xml = match.group(0)
        opening = re.match(r'<[wm]:r\b[^>]*>', xml)
        props = re.search(r'<w:rPr\b[^>]*(?:/>|>[\s\S]*?</w:rPr>)', xml)
        raw = '<w:rPr></w:rPr>'
        if props:
            raw = props.group(0)

        updated = merge_r_pr_model(raw_r_pr=raw, run=model, inside_link=False)
        if props:
            return xml[:props.start()] + updated + xml[props.end():]

        return xml[:opening.end()] + updated + xml[opening.end():]

    if model.math:
        return re.sub(r'<m:r\b[^>]*>[\s\S]*?</m:r>', style_run, fragment)

    if model.ruby:
        return re.sub(r'<w:rubyBase\b[^>]*>[\s\S]*?</w:rubyBase>', lambda match: re.sub(r'<w:r\b[^>]*>[\s\S]*?</w:r>', style_run, match.group(0)), fragment)

    return fragment


def _patch_hf_paragraph(original, desired, page_number, rich_xml=None, rich_runs=None):
    fields = []
    pattern = re.compile(r'<w:r\b[^>]*>(?:(?!</w:r>)[\s\S])*?<w:fldChar\b[^>]*\bw:fldCharType=["\']begin["\'][^>]*/>(?:(?!</w:r>)[\s\S])*?</w:r>[\s\S]*?<w:r\b[^>]*>(?:(?!</w:r>)[\s\S])*?<w:fldChar\b[^>]*\bw:fldCharType=["\']end["\'][^>]*/>(?:(?!</w:r>)[\s\S])*?</w:r>')

    def mask(match):
        """Represent page fields as their modeled placeholder"""
        xml = match.group(0)
        instruction = " ".join(re.findall(r'<w:instrText\b[^>]*>([\s\S]*?)</w:instrText>', xml))
        if len(re.findall(r'<w:fldChar\b[^>]*\bw:fldCharType=["\'](?:begin|end)["\']', xml)) != 2:
            return xml

        if re.search(r'\bNUMPAGES\b', instruction):
            marker = TOTAL_PAGES_MARK
        elif re.search(r'\bPAGE\b', instruction):
            marker = "#"
        else:
            return xml

        key = str(len(fields))
        fields.append(xml)
        return f'<w:r><w:t necli-field="{key}">{escape_xml_text(marker)}</w:t></w:r>'

    masked = pattern.sub(mask, original)
    original_fields = re.findall(r'<w:fldChar\b[^>]*\bw:fldCharType=["\'](?:begin|separate|end)["\'][^>]*/>', masked)
    opaque = []
    if rich_runs:
        models = []
        for run in rich_runs:
            model = copy.copy(run)
            fragment = None
            if run.math:
                fragment = run.math.get('omml')
            elif run.ruby:
                ruby = run.ruby.get('xml')
                if ruby and ruby in masked:
                    fragment = ruby
            elif run.note_ref:
                ref = normalize_note_ref(value=run.note_ref)
                tag = 'footnoteReference'
                if ref['kind'] == 'endnote':
                    tag = 'endnoteReference'
                match = re.search(r'<w:' + tag + r'\b[^>]*\bw:id=["\']' + re.escape(ref['id']) + r'["\'][^>]*/>', masked)
                if match:
                    fragment = match.group(0)

            if run.math or run.ruby or run.note_ref:
                if not fragment or fragment not in masked:
                    raise ValueError("header/footer rich content does not match the original")

                marker_code = 0xF0000 + len(opaque)
                while chr(marker_code) in masked or chr(marker_code) in desired:
                    marker_code += 1

                marker = chr(marker_code)
                if run.note_ref:
                    opaque.append((marker, fragment))
                else:
                    opaque.append((marker, _style_hf_opaque(fragment=fragment, model=run)))

                placeholder = f'<w:t necli-opaque="1">{marker}</w:t>'
                if run.math:
                    placeholder = f'<w:r>{placeholder}</w:r>'

                masked = masked.replace(fragment, placeholder, 1)
                model.text = marker

            models.append(model)

        rich_runs = models
        desired = ''.join(run.text for run in models)

    patched = _patch_one(masked, desired, False)
    if patched is None:
        raise ValueError("cannot safely edit header/footer paragraph")

    field_styles = {}
    if rich_runs:
        patched = _patch_hf_run_formats(xml=patched, runs=rich_runs, field_styles=field_styles)

    page_pending = page_number and not any(re.search(r'\bPAGE\b', field) for field in fields)
    if page_number or TOTAL_PAGES_MARK in desired:
        def add_fields(match):
            nonlocal page_pending
            if 'necli-field=' in match.group(1) or 'necli-opaque=' in match.group(1):
                return match.group(0)
            value = match.group(2)
            if page_pending and '#' in value:
                value = value.replace('#', '</w:t><w:fldChar w:fldCharType="begin"/><w:instrText xml:space="preserve"> PAGE </w:instrText><w:fldChar w:fldCharType="separate"/><w:t>1</w:t><w:fldChar w:fldCharType="end"/><w:t xml:space="preserve">', 1)
                page_pending = False
            value = value.replace(TOTAL_PAGES_MARK, '</w:t><w:fldChar w:fldCharType="begin"/><w:instrText xml:space="preserve"> NUMPAGES </w:instrText><w:fldChar w:fldCharType="separate"/><w:t>1</w:t><w:fldChar w:fldCharType="end"/><w:t xml:space="preserve">')
            return match.group(1) + value + '</w:t>'
        patched = re.sub(r'(<w:t(?:\s[^>]*)?>)([\s\S]*?)</w:t>', add_fields, patched)

    for marker, fragment in opaque:
        placeholder = f'<w:t necli-opaque="1">{marker}</w:t>'
        if '<m:oMath' in fragment:
            placeholder = f'<w:r>{placeholder}</w:r>'

        if placeholder not in patched:
            raise ValueError("cannot safely edit header/footer rich content")

        patched = patched.replace(placeholder, fragment, 1)

    for index, field_xml in enumerate(fields):
        marker = re.search(rf'<w:r><w:t necli-field="{index}">[\s\S]*?</w:t></w:r>', patched)
        if marker:
            if index in field_styles and _decoded(field_xml):
                model = copy.copy(field_styles[index])
                model.text = _decoded(field_xml)
                styled = _patch_hf_run_formats(xml=f'<w:p>{field_xml}</w:p>', runs=[model])
                field_xml = styled[len('<w:p>'):-len('</w:p>')]

            patched = patched[:marker.start()] + field_xml + patched[marker.end():]

    retained_fields = re.findall(r'<w:fldChar\b[^>]*\bw:fldCharType=["\'](?:begin|separate|end)["\'][^>]*/>', patched)
    position = 0
    for field in retained_fields:
        if position < len(original_fields) and field == original_fields[position]:
            position += 1

    if position != len(original_fields):
        raise ValueError("cannot safely edit header/footer text across field boundaries")

    if rich_xml:
        align = re.search(r'<w:jc\b[^>]*/>', rich_xml)
        if align:
            if re.search(r'<w:jc\b[^>]*/>', patched):
                patched = re.sub(r'<w:jc\b[^>]*/>', lambda m: align.group(0), patched, count=1)
            elif re.search(r'<w:pPr\b[^>]*/>', patched):
                patched = re.sub(r'<w:pPr\b[^>]*/>', lambda m: m.group(0)[:-2] + '>' + align.group(0) + '</w:pPr>', patched, count=1)
            elif re.search(r'<w:pPr\b[^>]*>', patched):
                patched = re.sub(r'(<w:pPr\b[^>]*>)', lambda m: m.group(1) + align.group(0), patched, count=1)
            else:
                patched = re.sub(r'(<w:p\b[^>]*>)', lambda m: m.group(1) + '<w:pPr>' + align.group(0) + '</w:pPr>', patched, count=1)
    return patched


def _header_footer_part_xml(kind, hf, watermark=None, original_xml=None, revision_context=None):
    root = "w:hdr" if kind == "header" else "w:ftr"

    def text_run(t):
        return (
            f'<w:r><w:t xml:space="preserve">{escape_xml_text(t)}</w:t></w:r>'
            if t
            else ""
        )

    page_field = (
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )
    num_pages_field = (
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> NUMPAGES </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )
    text = hf.get("text", "") if isinstance(hf, dict) else hf.text
    page_number = (
        hf.get("pageNumber")
        if isinstance(hf, dict)
        else getattr(hf, "page_number", None)
    )
    paras = hf.get("paras") if isinstance(hf, dict) else getattr(hf, "paras", None)
    if paras:
        page_emitted = not page_number
        parts = []
        for para in paras:
            align = (
                para.get("align")
                if isinstance(para, dict)
                else getattr(para, "align", None)
            )
            jc_val = "both" if align == "justify" else align
            jc = (
                f'<w:pPr><w:jc w:val="{escape_xml_attr(jc_val)}"/></w:pPr>'
                if jc_val
                else ""
            )
            runs_xml = ""
            runs = (
                para.get("runs", [])
                if isinstance(para, dict)
                else getattr(para, "runs", [])
            )
            for run in runs:
                run_model = (
                    run
                    if isinstance(run, Run)
                    else _coerce_generated_block(
                        {"type": "paragraph", "runs": [run]}
                    ).runs[0]
                )
                r_text = run_model.text
                if original_xml:
                    runs_xml += text_run(r_text)
                    if page_number and '#' in r_text:
                        page_emitted = True
                    continue

                def styled(text, _run_model=run_model):
                    clone = copy.copy(_run_model)
                    clone.text = text
                    clone.ref_field = None
                    clone.instr_field = None
                    clone.xe_term = None
                    clone.math = None
                    clone.ruby = None
                    if text:
                        return inline_runs_xml([clone], revision_context)
                    return ""

                if TOTAL_PAGES_MARK in r_text or (not page_emitted and "#" in r_text):
                    if any((run_model.ref_field, run_model.instr_field, run_model.xe_term, run_model.math, run_model.ruby)):
                        payload = copy.copy(run_model)
                        payload.text = ""
                        runs_xml += inline_runs_xml([payload], revision_context)
                    for k, seg in enumerate(r_text.split(TOTAL_PAGES_MARK)):
                        if k > 0:
                            runs_xml += num_pages_field
                        if not page_emitted and "#" in seg:
                            before, *rest = seg.split("#")
                            runs_xml += styled(before)
                            runs_xml += page_field
                            runs_xml += styled("#".join(rest))
                            page_emitted = True
                        else:
                            runs_xml += styled(seg)
                else:
                    runs_xml += inline_runs_xml([run_model], revision_context)
            parts.append(f"<w:p>{jc}{runs_xml}</w:p>")
        content = "".join(parts)
        if not page_emitted:
            content += f'<w:p><w:pPr><w:jc w:val="center"/></w:pPr>{page_field}</w:p>'
    else:

        def text_with_total(t):
            return "".join(
                text_run(seg) if i == 0 else num_pages_field + text_run(seg)
                for i, seg in enumerate(t.split(TOTAL_PAGES_MARK))
            )

        runs = []
        if page_number and "#" in text:
            before, *rest = text.split("#")
            runs.append(text_with_total(before))
            runs.append(page_field)
            runs.append(text_with_total("#".join(rest)))
        else:
            if text:
                runs.append(text_with_total(text + (" " if page_number else "")))
            if page_number:
                runs.append(page_field)
        content = f'<w:p><w:pPr><w:jc w:val="center"/></w:pPr>{"".join(runs)}</w:p>'
    watermark_xml = (
        watermark_paragraph_xml(watermark) if kind == "header" and watermark else ""
    )
    body = watermark_xml + content
    if original_xml:
        if kind == "header" and watermark is not None:
            original_xml = _patch_header_watermark(original_xml, watermark)
        opening = re.search(rf'<{root}\b[^>]*>', original_xml)
        closing = original_xml.rfind(f'</{root}>')
        if not opening or closing < opening.end():
            raise ValueError("malformed header/footer part")
        children = split_xml_children(original_xml[opening.end():closing])
        candidates = [i for i, (name, fragment) in enumerate(children) if name == 'w:p' and 'NecliWatermark' not in fragment and 'PowerPlusWaterMarkObject' not in fragment and (_decoded(fragment) or not re.search(r'<w:(?:drawing|pict|object)\b', fragment))]
        generated = _para_slices(content)
        desired = []
        rich_models = []
        if paras:
            for para in paras:
                if isinstance(para, dict):
                    runs = para.get('runs', [])
                else:
                    runs = para.runs
                models = []
                for run in runs:
                    if isinstance(run, Run):
                        models.append(run)
                    else:
                        models.append(_coerce_generated_block({'type': 'paragraph', 'runs': [run]}).runs[0])
                desired.append(''.join(run.text for run in models))
                rich_models.append(models)
            if page_number and not any('#' in t for t in desired):
                desired.append('#')
        else:
            desired = [text]
            if page_number and '#' not in text:
                desired[0] += ' #' if text else '#'
        for position, index in enumerate(candidates):
            target = ''
            rich = None
            if position < len(desired):
                target = desired[position]
                if paras and position < len(generated):
                    rich = generated[position]['xml']
            models = None
            if paras and position < len(rich_models):
                models = rich_models[position]
            children[index] = ('w:p', _patch_hf_paragraph(children[index][1], target, page_number, rich, models))
        for position in range(len(candidates), len(desired)):
            if paras and position < len(paras):
                fragment = _header_footer_part_xml(kind=kind, hf={'paras': [paras[position]], 'pageNumber': False}, revision_context=revision_context)
                children.append(('w:p', _para_slices(fragment)[0]['xml']))
            else:
                children.append(('w:p', generated[position]['xml']))
        if page_number and not any(re.search(r'\bPAGE\b', fragment) for _, fragment in children):
            paragraph = next((fragment for name, fragment in children if name == 'w:p' and _decoded(fragment)), None)
            if paragraph is not None:
                index = next(i for i, (name, fragment) in enumerate(children) if name == 'w:p' and fragment == paragraph)
                children[index] = ('w:p', paragraph.replace('</w:p>', page_field + '</w:p>', 1))
        return original_xml[:opening.end()] + ''.join(fragment for _, fragment in children) + original_xml[closing:]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
        f'<{root} xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        f"{WATERMARK_NS}>{body}</{root}>"
    )


def _patch_header_watermark(original_xml: str, watermark) -> str:
    """Add/replace/remove our VML watermark without rebuilding the header."""
    if not original_xml:
        return original_xml
    out = original_xml
    for para in reversed(_para_slices(xml=out)):
        fragment = para['xml']
        shape = re.search(r'''<v:shape\b[^>]*\bid=["']NecliWatermark["'][^>]*>''', fragment)
        text = re.search(r'''<v:textpath\b[^>]*\bstring=["']([^"']*)["']''', fragment)
        if not shape or not text:
            continue

        shape_id = re.search(r'''\bo:spid=["']([^"']+)["']''', shape.group(0))
        type_id = re.search(r'''\btype=["']#([^"']+)["']''', shape.group(0))
        if shape_id and type_id and fragment == watermark_paragraph_xml(text=unescape_xml_text(text.group(1)), shape_id=shape_id.group(1), type_id=type_id.group(1)):
            out = out[:para['start']] + out[para['end']:]

    out = re.sub(
        r'''<v:shape\b[^>]*\bid=["']NecliWatermark["'][^>]*>[\s\S]*?</v:shape>''',
        "",
        out,
    )
    if not watermark:
        return out
    m = re.search(r"<w:hdr\b[^>]*>", out)
    if not m:
        return out
    open_tag = _with_watermark_ns(m.group(0))
    out = out[: m.start()] + open_tag + out[m.end() :]
    insert_at = m.start() + len(open_tag)
    used_shapes = {int(value) for value in re.findall(r'_x0000_s(\d+)', out)}
    used_types = {int(value) for value in re.findall(r'_x0000_t(\d+)', out)}
    shape_id = 2049
    type_id = 136
    while shape_id in used_shapes:
        shape_id += 1

    while type_id in used_types:
        type_id += 1

    paragraph = watermark_paragraph_xml(text=str(watermark), shape_id=f'_x0000_s{shape_id}', type_id=f'_x0000_t{type_id}')
    return out[:insert_at] + paragraph + out[insert_at:]


def _apply_protection(xml, protection):
    out = re.sub(r"<w:documentProtection\b[^>]*(?:/>|>[\s\S]*?</w:documentProtection>)", "", xml)
    if protection:
        edit = str(protection.get("edit", "readOnly"))
        if edit not in {"readOnly", "comments", "trackedChanges", "forms"}:
            raise ValueError(
                "protection edit must be readOnly, comments, trackedChanges, or forms"
            )
        crypt = ""
        if protection.get("hash"):
            try:
                spin = _validated_spin(protection.get("spinCount", DEFAULT_SPIN_COUNT))
                sid = int(protection.get("algorithmSid", 14))
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "protection spinCount/algorithmSid must be integers"
                ) from exc
            if not 0 <= spin <= MAX_SPIN_COUNT:
                raise ValueError(f"protection spinCount must be between 0 and {MAX_SPIN_COUNT}")
            if sid < 0:
                raise ValueError("protection algorithmSid must be non-negative")
            for field in ("hash", "salt"):
                value = protection.get(field)
                if value:
                    try:
                        base64.b64decode(str(value), validate=True)
                    except Exception as exc:
                        raise ValueError(
                            f"protection {field} must be valid base64"
                        ) from exc
            crypt = (
                ' w:cryptProviderType="rsaAES" w:cryptAlgorithmClass="hash" w:cryptAlgorithmType="typeAny"'
                f' w:cryptAlgorithmSid="{sid}"'
                f' w:cryptSpinCount="{spin}"'
                f' w:hash="{escape_xml_attr(protection["hash"])}"'
                + (
                    f' w:salt="{escape_xml_attr(protection["salt"])}"'
                    if protection.get("salt")
                    else ""
                )
            )
        tag = (
            f'<w:documentProtection w:edit="{escape_xml_attr(edit)}"'
            + (' w:enforcement="1"' if protection.get("enforced") else "")
            + crypt
            + "/>"
        )
        out = re.sub(r"(<w:settings[^>]*>)", lambda m: m.group(1) + tag, out, count=1)
    return out


def _apply_title_pg(sect_pr_xml, on):
    xml = re.sub(r"<w:titlePg\b[^>]*(?:/>|>[\s\S]*?</w:titlePg>)", "", sect_pr_xml)
    if on:
        xml = re.sub(r"<w:sectPr([^>]*)/>", r"<w:sectPr\1></w:sectPr>", xml, count=1)
        if "<w:docGrid" in xml:
            xml = xml.replace("<w:docGrid", "<w:titlePg/><w:docGrid", 1)
        else:
            xml = xml.replace("</w:sectPr>", "<w:titlePg/></w:sectPr>", 1)
    return xml


def _apply_even_odd(xml, on):
    out = re.sub(r"<w:evenAndOddHeaders\b[^>]*(?:/>|>[\s\S]*?</w:evenAndOddHeaders>)", "", xml)
    return (
        re.sub(r"(<w:settings[^>]*>)", r"\1<w:evenAndOddHeaders/>", out, count=1)
        if on
        else out
    )


def _apply_page_color(document_xml, color):
    xml = re.sub(r"<w:background\b[^>]*(?:/>|>[\s\S]*?</w:background>)", "", document_xml)
    if color:
        value = str(color).strip()
        if value.lower() == "auto":
            value = "auto"
        elif not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
            raise ValueError("pageColor must be 'auto' or a 6-digit RGB hex color")
        else:
            value = value.upper()
        xml = re.sub(
            r"(<w:document[^>]*>)",
            lambda m: (
                m.group(1) + f'<w:background w:color="{escape_xml_attr(value)}"/>'
            ),
            xml,
            count=1,
        )
    return xml


def _build_style_xml(up):
    r_pr = []
    rpr = up.get("rPr") or {}
    if rpr.get("font"):
        f = escape_xml_attr(rpr["font"])
        r_pr.append(f'<w:rFonts w:ascii="{f}" w:hAnsi="{f}" w:eastAsia="{f}"/>')
    if rpr.get("bold"):
        r_pr.append("<w:b/>")
    if rpr.get("italic"):
        r_pr.append("<w:i/>")
    if rpr.get("strike"):
        r_pr.append("<w:strike/>")
    if rpr.get("color"):
        r_pr.append(f'<w:color w:val="{escape_xml_attr(rpr["color"])}"/>')
    if rpr.get("sizeHalfPoints"):
        size = int(rpr["sizeHalfPoints"])
        if size <= 0:
            raise ValueError("style sizeHalfPoints must be positive")
        r_pr.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    if rpr.get("underline"):
        r_pr.append('<w:u w:val="single"/>')
    p_pr = []
    sp = up.get("pPr") or {}
    if (
        sp.get("spaceBeforeTwips") is not None
        or sp.get("spaceAfterTwips") is not None
        or sp.get("lineSpacing") is not None
    ):
        attrs = []
        if sp.get("spaceBeforeTwips") is not None:
            attrs.append(f' w:before="{int(sp["spaceBeforeTwips"])}"')
        if sp.get("spaceAfterTwips") is not None:
            attrs.append(f' w:after="{int(sp["spaceAfterTwips"])}"')
        if sp.get("lineSpacing") is not None:
            attrs.append(
                f' w:line="{round(float(sp["lineSpacing"]) * 240)}" w:lineRule="auto"'
            )
        p_pr.append(f"<w:spacing{''.join(attrs)}/>")
    if sp.get("align"):
        jc = "both" if sp["align"] == "justify" else sp["align"]
        p_pr.append(f'<w:jc w:val="{escape_xml_attr(jc)}"/>')
    style_type = str(up["type"])
    if style_type not in ("paragraph", "character", "table", "numbering"):
        raise ValueError("style type must be paragraph, character, table, or numbering")
    return (
        f'<w:style w:type="{escape_xml_attr(style_type)}" w:styleId="{escape_xml_attr(up["styleId"])}" w:customStyle="1">'
        f'<w:name w:val="{escape_xml_attr(up["name"])}"/>'
        + (
            f'<w:basedOn w:val="{escape_xml_attr(up["basedOn"])}"/>'
            if up.get("basedOn")
            else ""
        )
        + "<w:qFormat/>"
        + (f"<w:pPr>{''.join(p_pr)}</w:pPr>" if p_pr else "")
        + (f"<w:rPr>{''.join(r_pr)}</w:rPr>" if r_pr else "")
        + "</w:style>"
    )


def save_docx(parsed, final_blocks: list[dict], options: dict | None = None) -> bytes:
    """final_blocks: [{'kind':'original','docxIndex':n} | {'kind':'generated','block':GeneratedBlock}
    | {'kind':'xml','xml':str} | {'kind':'image','image':{...}} | {'kind':'chart','chart':{...}}]"""
    options = options or {}
    internal = parsed.internal
    document_xml = internal["documentXml"]
    original_bytes = internal["originalBytes"]
    body_start, body_end = internal["bodyInnerStart"], internal["bodyInnerEnd"]
    elements = parsed.extras["elements"]
    visible_order = [b.docx_index for b in parsed.blocks if not b.hidden]

    def _opt_unset():
        keys = (
            "section",
            "sectionStartType",
            "pgNumType",
            "pageColor",
            "header",
            "footer",
            "headerFirst",
            "footerFirst",
            "headerEven",
            "footerEven",
            "titlePg",
            "numbering",
            "styleUpserts",
            "evenAndOddHeaders",
            "comments",
            "protection",
            "footnotes",
            "endnotes",
            "watermark",
            "inks",
            "sources",
            "themeFonts",
            "themeColors",
            "partXml",
            "partBinary",
            "partContentTypes",
            "savedAt",
        )
        return all(options.get(k) is None for k in keys)

    unchanged = (
        len(final_blocks) == len(visible_order)
        and all(
            fb.get("kind") == "original"
            and fb.get("docxIndex") == visible_order[i]
            and fb.get("revision") is None
            for i, fb in enumerate(final_blocks)
        )
        and options.get("sectionHf") is None
        and _opt_unset()
    )
    if unchanged:
        return original_bytes
    zf = zipfile.ZipFile(io.BytesIO(original_bytes))
    rels_path = "word/_rels/document.xml.rels"
    try:
        rels_xml = zf.read(rels_path).decode("utf-8")
    except KeyError:
        rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>'
        )
    new_rels = []
    rels_xml = re.sub(r'<Relationships([^>]*)/\s*>', r'<Relationships\1></Relationships>', rels_xml, count=1)
    next_rel = _max_rel_id(rels_xml) + 1

    def alloc_hyperlink(href):
        existing = next(
            (r for r in new_rels if r["external"] and r["target"] == href), None
        )
        if existing:
            return existing["rId"]
        nonlocal_holder[0] += 1
        r_id = f"rId{nonlocal_holder[0]}"
        new_rels.append(
            {"rId": r_id, "type": HYPERLINK_REL_TYPE, "target": href, "external": True}
        )
        return r_id

    nonlocal_holder = [next_rel - 1]
    revision_ids = set()
    revision_reserved = set()
    revision_pattern = re.compile(r'<w:(?:ins|del|moveFrom|moveTo|pPrChange|rPrChange|tblPrChange|trPrChange|tcPrChange|sectPrChange)\b[^>]*\bw:id\s*=\s*([\'"])(\d+)\1')
    for name in zf.namelist():
        if name.startswith("word/") and name.endswith(".xml") and name != "word/document.xml":
            revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(zf.read(name).decode("utf-8")))

    for name, value in (options.get('partXml') or {}).items():
        if name.startswith('word/') and name.endswith('.xml'):
            revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(value))

    for name, value in (options.get('partBinary') or {}).items():
        if name.startswith('word/') and name.endswith('.xml') and name not in (options.get('partXml') or {}):
            raw_xml = base64.b64decode(value).decode('utf-8')
            revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(raw_xml))

    for block in parsed.blocks:
        if block.hidden and block.original_xml:
            revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(block.original_xml))

    for fb in final_blocks:
        source = fb.get("xml", "")
        if fb.get("kind") == "original" and fb.get("docxIndex") in visible_order:
            element = elements[fb["docxIndex"]]
            source = document_xml[element["start"]:element["end"]]

        revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(source))
        rev = fb.get("revision") or {}
        if rev.get("id") is not None:
            revision_reserved.add(revision_id(value=rev["id"]))

        if fb.get("kind") == "generated":
            block = fb["block"]
            if not isinstance(block, GeneratedBlock):
                block = _coerce_generated_block(block)

            raw_fragments = [block.raw_p_pr or '', block.p_pr_change or '']
            for run in block.runs:
                raw_fragments.append(run.raw_r_pr or '')
                if run.math:
                    raw_fragments.append(run.math.get('omml', ''))
                if run.ruby:
                    raw_fragments.append(run.ruby.get('xml', ''))

                for info in (run.ins, run.del_):
                    if info and info.id is not None:
                        revision_reserved.add(revision_id(value=info.id))

            for fragment in raw_fragments:
                revision_ids.update(int(match.group(2)) for match in revision_pattern.finditer(fragment))

    for key in ("header", "footer", "headerFirst", "footerFirst", "headerEven", "footerEven"):
        hf = options.get(key)
        if not isinstance(hf, dict):
            continue

        for para in hf.get("paras") or []:
            if isinstance(para, dict):
                runs = para.get("runs") or []
            else:
                runs = para.runs

            for run in runs:
                if not isinstance(run, Run):
                    run = _coerce_generated_block({"type": "paragraph", "runs": [run]}).runs[0]

                for info in (run.ins, run.del_):
                    if info and info.id is not None:
                        revision_reserved.add(revision_id(value=info.id))

    gen_ctx = {
        "revisionIds": revision_ids,
        "revisionReserved": revision_reserved,
        "headingStyleIds": parsed.heading_style_ids,
        "listParagraphStyleId": parsed.list_paragraph_style_id,
        "allocateHyperlinkRel": alloc_hyperlink,
    }
    new_media = []
    used_ext = set()
    image_seq = _next_image_seq(zf)
    drawing_source = document_xml + ''.join(fb.get('xml', '') for fb in final_blocks if fb.get('kind') == 'xml')
    drawing_ids = [int(m.group(1)) for m in re.finditer(r'<wp:docPr\b[^>]*\bid=["\'](\d+)["\']', drawing_source)]
    next_drawing_id = [max(drawing_ids, default=0) + 1]

    def embed_image(image):
        nonlocal image_seq
        mime = str(image.get("mime") or "").lower()
        ext = IMAGE_EXT.get(mime)
        if not ext:
            raise ValueError(f"unsupported image MIME type: {mime or '<empty>'}")
        try:
            width_px = float(image["widthPx"])
            height_px = float(image["heightPx"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("image widthPx/heightPx must be numeric") from exc
        if (
            not math.isfinite(width_px)
            or not math.isfinite(height_px)
            or width_px <= 0
            or height_px <= 0
        ):
            raise ValueError("image widthPx/heightPx must be finite positive numbers")
        try:
            image_b64 = str(image["base64"])
            base64.b64decode(image_b64, validate=True)
        except (KeyError, ValueError, TypeError, base64.binascii.Error) as exc:
            raise ValueError("image base64 must be valid base64") from exc
        align = image.get("align")
        if align not in (None, "left", "center", "right"):
            raise ValueError("image align must be left, center, or right")
        media_path = f"word/media/necli{image_seq}.{ext}"
        image_seq += 1
        nonlocal_holder[0] += 1
        r_id = f"rId{nonlocal_holder[0]}"
        new_rels.append(
            {
                "rId": r_id,
                "type": IMAGE_REL_TYPE,
                "target": media_path.replace("word/", "", 1),
                "external": False,
            }
        )
        new_media.append({"path": media_path, "base64": image_b64})
        used_ext.add(ext)
        cx = max(1, round(width_px * EMU_PER_PX))
        cy = max(1, round(height_px * EMU_PER_PX))
        doc_pr_id = next_drawing_id[0]
        next_drawing_id[0] += 1
        p_pr = (
            f'<w:pPr><w:jc w:val="{align}"/></w:pPr>'
            if align and align != "left"
            else ""
        )
        xml = (
            f'<w:p>{p_pr}<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{doc_pr_id}" name="Picture {doc_pr_id}"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:nvPicPr><pic:cNvPr id="{doc_pr_id}" name="Picture {doc_pr_id}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        )
        return apply_image_wrap(xml, image["wrap"]) if image.get("wrap") else xml

    new_chart_parts = []
    new_chart_wbs = []

    def embed_chart(chart):
        """Embed an editable chart using the requested drawing dimensions in pixels"""
        try:
            width_px = float(chart.get("widthPx", 576))
            height_px = float(chart.get("heightPx", 336))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("chart widthPx/heightPx must be finite positive numbers") from exc

        if not all(math.isfinite(size * EMU_PER_PX) and size > 0 for size in (width_px, height_px)):
            raise ValueError("chart widthPx/heightPx must be finite positive numbers")

        n = 1
        while f"word/charts/chart{n}.xml" in zf.namelist() or any(
            p["path"] == f"word/charts/chart{n}.xml" for p in new_chart_parts
        ):
            n += 1
        path = f"word/charts/chart{n}.xml"
        nonlocal_holder[0] += 1
        r_id = f"rId{nonlocal_holder[0]}"
        new_rels.append(
            {
                "rId": r_id,
                "type": CHART_REL_TYPE,
                "target": f"charts/chart{n}.xml",
                "external": False,
            }
        )
        wb_b64 = build_chart_workbook_xlsx(categories=chart.get("categories", []), series=chart["series"], kind=chart.get("kind", "line"))
        wb_r_id = "rId1"
        chart_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="{wb_r_id}" Type="{CHART_WORKBOOK_REL_TYPE}" '
            f'Target="embeddings/workbook{n}.xlsx"/></Relationships>'
        )
        new_chart_parts.append(
            {"path": path, "xml": build_chart_part_xml(chart, wb_r_id)}
        )
        new_chart_wbs.append(
            {
                "xlsxPath": f"word/charts/embeddings/workbook{n}.xlsx",
                "relsPath": f"word/charts/_rels/chart{n}.xml.rels",
                "relsXml": chart_rels,
                "base64": wb_b64,
            }
        )
        doc_pr_id = next_drawing_id[0]
        next_drawing_id[0] += 1
        align = ""

        if chart.get("align"):
            align = f'<w:pPr><w:jc w:val="{escape_xml_attr(text=chart["align"])}"/></w:pPr>'

        return (
            f'<w:p>{align}<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{max(1, round(width_px * EMU_PER_PX))}" cy="{max(1, round(height_px * EMU_PER_PX))}"/>'
            f'<wp:docPr id="{doc_pr_id}" name="Chart {doc_pr_id}"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="{r_id}"/>'
            "</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        )

    inks_by_block = {}
    for ink in options.get("inks") or []:
        inks_by_block.setdefault(ink["blockIndex"], []).append(ink)
    ink_seq = [1]

    def ink_run_xml(ink):
        media_path = f"word/media/{INK_MEDIA_PREFIX}{ink_seq[0]}.png"
        ink_seq[0] += 1
        nonlocal_holder[0] += 1
        r_id = f"rId{nonlocal_holder[0]}"
        new_rels.append(
            {
                "rId": r_id,
                "type": IMAGE_REL_TYPE,
                "target": media_path.replace("word/", "", 1),
                "external": False,
            }
        )
        new_media.append({"path": media_path, "base64": ink["base64"]})
        used_ext.add("png")
        doc_pr_id = next_drawing_id[0]
        next_drawing_id[0] += 1
        return anchored_ink_run_xml(ink, r_id, doc_pr_id)

    sect_block = next(
        (
            b
            for b in parsed.blocks
            if b.hidden and b.original_xml and "<w:sectPr" in b.original_xml
        ),
        None,
    )
    trailing_sect = sect_block.original_xml if sect_block else ""
    rel_targets = {}
    for tag in re.findall(r"<Relationship\b[^>]*/>", rels_xml):
        rid = re.search(r'\bId\s*=\s*([\'"])(.*?)\1', tag)
        target = re.search(r'\bTarget\s*=\s*([\'"])(.*?)\1', tag)
        if rid and target:
            rel_targets[rid.group(2)] = target.group(2)
    hf_parts = []
    hf_ref_tags = []
    hf_overrides = []

    def plan_header_footer(
        kind, hf, watermark=None, hf_type="default", watermark_only=False
    ):
        if hf is None and watermark is None and not watermark_only:
            return
        refs = re.findall(rf"<w:{kind}Reference[^>]*/>", trailing_sect)
        existing = next((r for r in refs if re.search(rf'\bw:type\s*=\s*([\'"]){hf_type}\1', r)), None)
        if existing is None and hf_type == "default":
            existing = next((r for r in refs if not re.search(r'\bw:type\s*=', r)), None)
        rid_match = re.search(r'r:id\s*=\s*([\'"])(.*?)\1', existing or '')
        rid = rid_match.group(2) if rid_match else None
        target = rel_targets.get(rid) if rid else None
        if hf is None and not watermark_only:
            return
        if existing and not target:
            raise ValueError(f"invalid {kind} reference: missing relationship")
        if target:
            path = posixpath.normpath(
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.join("word", target)
            )
            try:
                original_xml = zf.read(path).decode("utf-8")
            except KeyError:
                original_xml = None
            if original_xml is None:
                raise ValueError(f"missing referenced header/footer part: {path}")
            if watermark_only:
                if kind != "header":
                    return
                part_xml = _patch_header_watermark(original_xml, watermark)
            else:
                if hf is None:
                    return
                part_xml = _header_footer_part_xml(kind, hf, watermark, original_xml, gen_ctx)
            if any(part["path"] == path for part in hf_parts):
                raise ValueError(f"multiple header/footer edits target the same part: {path}")
            hf_parts.append({"path": path, "xml": part_xml})
        else:
            if hf is None and not (watermark_only and watermark and kind == "header"):
                return
            if hf is None:
                hf = {"text": ""}
            part_xml = _header_footer_part_xml(kind, hf, watermark, revision_context=gen_ctx)
            n = 1
            while f"word/{kind}{n}.xml" in zf.namelist() or any(
                p["path"] == f"word/{kind}{n}.xml" for p in hf_parts
            ):
                n += 1
            filename = f"{kind}{n}.xml"
            nonlocal_holder[0] += 1
            new_r_id = f"rId{nonlocal_holder[0]}"
            new_rels.append(
                {
                    "rId": new_r_id,
                    "type": HF_REL_TYPE[kind],
                    "target": filename,
                    "external": False,
                }
            )
            hf_parts.append({"path": f"word/{filename}", "xml": part_xml})
            hf_ref_tags.append(
                f'<w:{kind}Reference w:type="{hf_type}" r:id="{new_r_id}"/>'
            )
            hf_overrides.append(
                f'<Override PartName="/word/{filename}" '
                f'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml"/>'
            )

    effective_watermark = options.get("watermark")
    if options.get("header") is not None:
        plan_header_footer(
            "header", options["header"], effective_watermark, "default", False
        )
    elif options.get("watermark") is not None:
        plan_header_footer("header", None, effective_watermark, "default", True)
    if options.get("footer") is not None:
        plan_header_footer("footer", options["footer"])
    for key, kind, t in (
        ("headerFirst", "header", "first"),
        ("footerFirst", "footer", "first"),
        ("headerEven", "header", "even"),
        ("footerEven", "footer", "even"),
    ):
        if options.get(key) is not None:
            plan_header_footer(kind, options[key], None, t)

    # Match default header/footer references, including references with no explicit type
    default_refs = re.findall(r'''<w:(?:header|footer)Reference\b(?![^>]*\bw:type\s*=\s*['"](?:first|even)['"])[^>]*/>''', trailing_sect + "".join(hf_ref_tags))

    numbering_path = "word/numbering.xml"
    numbering_out = None
    numbering_is_new = False
    if (options.get("numbering") or {}).get("newDefs") or (
        options.get("numbering") or {}
    ).get("restartNums"):
        try:
            xml = zf.read(numbering_path).decode("utf-8")
        except KeyError:
            xml = None
        if xml is None:
            xml = BLANK_NUMBERING_XML
            numbering_is_new = True
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": NUMBERING_REL_TYPE,
                    "target": "numbering.xml",
                    "external": False,
                }
            )
        xml = re.sub(r'<w:numbering([^>]*)/\s*>', r'<w:numbering\1></w:numbering>', xml, count=1)
        max_abs = -1
        for m in re.finditer(r'<w:abstractNum\b[^>]*\bw:abstractNumId\s*=\s*([\'"])(\d+)\1', xml):
            max_abs = max(max_abs, int(m.group(2)))
        existing_ids = {int(m.group(2)) for m in re.finditer(r'<w:num\b[^>]*\bw:numId\s*=\s*([\'"])(\d+)\1', xml)}
        abs_xmls, num_xmls = [], []
        for d in (options.get("numbering") or {}).get("newDefs") or []:
            max_abs += 1
            try:
                num_id = int(d["numId"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    "numbering numId must be a non-negative integer"
                ) from exc
            if num_id < 0:
                raise ValueError("numbering numId must be a non-negative integer")
            if num_id in existing_ids:
                raise ValueError(f"numbering numId already exists: {num_id}")
            existing_ids.add(num_id)
            kind = str(d.get("kind", "ordered"))
            if kind not in {"bullet", "ordered", "decimal"}:
                raise ValueError("numbering kind must be bullet or ordered")
            abs_xmls.append(abstract_num_xml(str(max_abs), kind, d.get("levels")))
            num_xmls.append(
                f'<w:num w:numId="{num_id}"><w:abstractNumId w:val="{max_abs}"/></w:num>'
            )
        if num_xmls:
            xml = xml.replace("</w:numbering>", "".join(num_xmls) + "</w:numbering>", 1)
            num_xmls.clear()
        for r in (options.get("numbering") or {}).get("restartNums") or []:
            try:
                num_id = int(r["numId"])
                abstract_id = int(r["abstractNumId"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    "restartNums numId/abstractNumId must be non-negative integers"
                ) from exc
            if num_id < 0 or abstract_id < 0:
                raise ValueError(
                    "restartNums numId/abstractNumId must be non-negative integers"
                )
            override_parts = []
            for ilvl, value in (r.get("startOverrides") or {}).items():
                try:
                    ilvl_i = int(ilvl)
                    start_i = int(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        "numbering override levels/starts must be integers"
                    ) from exc
                if not 0 <= ilvl_i <= 8 or start_i < 0:
                    raise ValueError(
                        "numbering override level must be 0..8 and start non-negative"
                    )
                override_parts.append(
                    f'<w:lvlOverride w:ilvl="{ilvl_i}"><w:startOverride w:val="{start_i}"/></w:lvlOverride>'
                )
            overrides = "".join(override_parts)
            existing_num = re.search(rf'<w:num\b(?=[^>]*\bw:numId\s*=\s*["\']{num_id}["\'])[^>]*(?:/\s*>|>[\s\S]*?</w:num>)', xml)
            if existing_num:
                existing_xml = existing_num.group(0)
                existing_xml = re.sub(r'<w:num([^>]*)/\s*>$', r'<w:num\1></w:num>', existing_xml)
                for ilvl, value in (r.get("startOverrides") or {}).items():
                    pattern = rf'<w:lvlOverride\b(?=[^>]*\bw:ilvl\s*=\s*["\']{int(ilvl)}["\'])[^>]*(?:/\s*>|>[\s\S]*?</w:lvlOverride>)'
                    match = re.search(pattern, existing_xml)
                    start_tag = f'<w:startOverride w:val="{int(value)}"/>'
                    if match:
                        override = match.group(0)
                        override = re.sub(r'<w:lvlOverride([^>]*)/\s*>$', r'<w:lvlOverride\1></w:lvlOverride>', override)
                        override = re.sub(r'<w:startOverride\b[^>]*(?:/\s*>|>[\s\S]*?</w:startOverride>)', '', override)
                        override = override.replace('>', '>' + start_tag, 1)
                        existing_xml = existing_xml[:match.start()] + override + existing_xml[match.end():]
                    else:
                        existing_xml = existing_xml.replace('</w:num>', f'<w:lvlOverride w:ilvl="{int(ilvl)}">{start_tag}</w:lvlOverride></w:num>', 1)
                xml = xml[:existing_num.start()] + existing_xml + xml[existing_num.end():]
            else:
                xml = xml.replace('</w:numbering>', f'<w:num w:numId="{num_id}"><w:abstractNumId w:val="{abstract_id}"/>{overrides}</w:num></w:numbering>', 1)
        if abs_xmls:
            if re.search(r"<w:num(?=[\s/>])", xml):
                xml = re.sub(r"<w:num(?=[\s/>])", "".join(abs_xmls) + r"\g<0>", xml, count=1)
            else:
                xml = xml.replace(
                    "</w:numbering>", "".join(abs_xmls) + "</w:numbering>", 1
                )
        xml = xml.replace("</w:numbering>", "".join(num_xmls) + "</w:numbering>", 1)
        numbering_out = xml

    styles_path = "word/styles.xml"
    styles_out = None
    styles_is_new = False
    presets = {block['table']['style'] for block in final_blocks if block['kind'] in ('table', 'tablePatch') and block['table'].get('style')}

    if options.get("styleUpserts") or presets:
        try:
            xml = zf.read(styles_path).decode("utf-8")
        except KeyError:
            styles_is_new = True
            nonlocal_holder[0] += 1
            new_rels.append({
                'rId': f'rId{nonlocal_holder[0]}',
                'type': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles',
                'target': 'styles.xml',
                'external': False,
            })
            xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
                '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"></w:styles>'
            )
        xml = re.sub(r'<w:styles([^>]*)/\s*>', r'<w:styles\1></w:styles>', xml, count=1)
        for up in options.get("styleUpserts", []):
            style_xml = _build_style_xml(up)
            existing = re.compile(
                rf'<w:style [^>]*w:styleId="{re.escape(up["styleId"])}"[\s\S]*?</w:style>'
            )
            if existing.search(xml):
                xml = existing.sub(
                    lambda m, _style_xml=style_xml: _style_xml, xml, count=1
                )
            else:
                xml = xml.replace("</w:styles>", style_xml + "</w:styles>", 1)
        styles_out = table_styles_xml(styles_xml=xml, presets=presets)

    comments_path = "word/comments.xml"
    comments_ext_path = "word/commentsExtended.xml"
    comments_xml = comments_ext_xml = None
    comments_is_new = comments_ext_is_new = False
    if options.get("comments") is not None:
        seq = [1]
        with_ids = []
        for c in options["comments"]:
            if isinstance(c, dict):
                c = CommentInfo(
                    id=str(c.get("id", "")),
                    author=str(c.get("author", "")),
                    text=str(c.get("text", "")),
                    initials=c.get("initials"),
                    date=c.get("date"),
                    parent_id=c.get("parentId", c.get("parent_id")),
                    done=bool(c.get("done", False)),
                    para_id=c.get("paraId", c.get("para_id")),
                )
            if not getattr(c, "para_id", None):
                try:
                    numeric_id = int(c.id)
                except (TypeError, ValueError) as exc:
                    raise ValueError("comment id must be an integer") from exc
                c.para_id = format(0x10000000 + seq[0] * 0x1111 + numeric_id, "08X")
                seq[0] += 1
            with_ids.append(c)
        try:
            orig = zf.read(comments_path).decode("utf-8")
        except KeyError:
            orig = None
        comments_xml = _build_comments_xml(with_ids, orig)
        if comments_path not in zf.namelist():
            comments_is_new = True
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": COMMENTS_REL_TYPE,
                    "target": "comments.xml",
                    "external": False,
                }
            )
        need_ext = comments_ext_path in zf.namelist() or any(
            getattr(c, "parent_id", None) is not None or getattr(c, "done", False)
            for c in with_ids
        )
        if need_ext:
            comments_ext_xml = _build_comments_extended(with_ids)
            if comments_ext_path not in zf.namelist():
                comments_ext_is_new = True
                nonlocal_holder[0] += 1
                new_rels.append(
                    {
                        "rId": f"rId{nonlocal_holder[0]}",
                        "type": COMMENTS_EXT_REL_TYPE,
                        "target": "commentsExtended.xml",
                        "external": False,
                    }
                )

    notes_parts = []

    def plan_notes(kind, notes):
        if notes is None:
            return
        notes = [
            n
            if isinstance(n, NoteInfo)
            else NoteInfo(
                id=str(n.get("id", "")),
                text=str(n.get("text", "")),
                rich_paras=n.get("richParas", n.get("rich_paras")),
            )
            for n in notes
        ]
        path = NOTE_PART_PATH[kind]
        try:
            original_xml = zf.read(path).decode("utf-8")
        except KeyError:
            original_xml = None
        notes_parts.append(
            {
                "path": path,
                "xml": build_notes_xml(kind, notes, original_xml),
                "isNew": path not in zf.namelist(),
                "kind": kind,
            }
        )
        if path not in zf.namelist():
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": NOTE_REL_TYPE[kind],
                    "target": path.replace("word/", "", 1),
                    "external": False,
                }
            )

    plan_notes("footnote", options.get("footnotes"))
    plan_notes("endnote", options.get("endnotes"))

    sources_part = None
    if options.get("sources") is not None:
        source_models = [
            s
            if isinstance(s, SourceInfo)
            else SourceInfo(
                tag=str(s.get("tag", "")),
                type=str(s.get("type", "Misc")),
                author=str(s.get("author", "")),
                title=str(s.get("title", "")),
                year=str(s.get("year", "")),
                publisher=s.get("publisher"),
                url=s.get("url"),
                corporate_author=s.get("corporateAuthor", s.get("corporate_author", False)),
            )
            for s in options["sources"]
        ]
        existing = None
        for name in zf.namelist():
            if re.fullmatch(r"customXml/item\d+\.xml", name):
                xml = zf.read(name).decode("utf-8")
                if re.search(r'<b:Sources(?=[\s/>])', xml):
                    existing = name
                    break
        xml = build_sources_xml(
            source_models, zf.read(existing).decode() if existing else None
        )
        if existing:
            n = re.search(r"item(\d+)\.xml$", existing).group(1)
            sources_part = {
                "path": existing,
                "propsPath": f"customXml/itemProps{n}.xml",
                "xml": xml,
                "isNew": False,
            }
        else:
            n = 1
            while f"customXml/item{n}.xml" in zf.namelist():
                n += 1
            sources_part = {
                "path": f"customXml/item{n}.xml",
                "propsPath": f"customXml/itemProps{n}.xml",
                "xml": xml,
                "isNew": True,
            }
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": CUSTOM_XML_REL_TYPE,
                    "target": f"../customXml/item{n}.xml",
                    "external": False,
                }
            )

    theme_part = None
    if options.get("themeFonts") or options.get("themeColors"):
        try:
            xml = zf.read(THEME_PART_PATH).decode("utf-8")
            if options.get("themeFonts"):
                xml = apply_theme_fonts(xml, options["themeFonts"])
            if options.get("themeColors"):
                xml = apply_theme_colors(xml, options["themeColors"])
            theme_part = {"xml": xml, "isNew": False}
        except KeyError:
            theme_part = {
                "xml": build_theme_xml(
                    options.get("themeFonts")
                    or {
                        "major": "Times New Roman",
                        "minor": "Times New Roman",
                        "eastAsia": "",
                    },
                    options.get("themeColors") or {},
                ),
                "isNew": True,
            }
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": THEME_REL_TYPE,
                    "target": "theme/theme1.xml",
                    "external": False,
                }
            )

    grouped_shells = {
        b.docx_index: b.sdt_shell
        for b in parsed.blocks
        if b.sdt_shell and "group" in b.sdt_shell
    }
    active_shell = None
    parts = []
    widths = {}

    if any(block['kind'] in ('table', 'tablePatch') for block in final_blocks):
        section_xml = trailing_sect

        if options.get('section'):
            section_xml = apply_section_settings(sect_pr_xml=section_xml, s=options['section'])

        available = section_text_width(xml=section_xml)
        originals = {block.docx_index: block for block in parsed.blocks if not block.hidden}

        for i in range(len(final_blocks) - 1, -1, -1):
            block = final_blocks[i]

            if block['kind'] == 'sectionBreak':
                available = section_text_width(xml=apply_section_settings(sect_pr_xml='<w:sectPr/>', s=block['section']))
            elif block['kind'] == 'original' and originals[block['docxIndex']].label == 'Section break paragraph':
                available = section_text_width(xml=originals[block['docxIndex']].original_xml)
            elif block['kind'] in ('table', 'tablePatch'):
                widths[i] = available

    for i, fb in enumerate(final_blocks):
        source_index = fb.get("sourceIndex", fb.get("docxIndex"))
        shell = grouped_shells.get(fb.get("sdtAnchor", source_index))

        if fb["kind"] == "original":
            index = fb.get("docxIndex")
            if not isinstance(index, int) or isinstance(index, bool) or index not in visible_order:
                raise ValueError(f"invalid original docxIndex: {index!r}")
            el = elements[index]
            xml = document_xml[el["start"] : el["end"]]
        elif fb["kind"] == "generated":
            blk = fb["block"]
            if not isinstance(blk, GeneratedBlock):
                blk = _coerce_generated_block(blk)
            xml = generate_paragraph_xml(blk, gen_ctx)
            if blk.sdt_shell:
                xml = blk.sdt_shell["openXml"] + xml + blk.sdt_shell["closeXml"]
        elif fb["kind"] == "xml":
            xml = fb["xml"]
        elif fb['kind'] == 'table':
            xml = generate_table_model_xml(model=fb['table'], available_width=widths[i])
        elif fb['kind'] == 'tablePatch':
            xml = patch_table(xml=fb['xml'], layout=fb['table'], available_width=widths[i])
        elif fb["kind"] == "sectionBreak":
            settings = fb["section"]
            section = apply_section_settings(sect_pr_xml="<w:sectPr/>", s=settings)
            section = _apply_title_pg(sect_pr_xml=section, on=settings.get("titlePg", False))
            section = section.replace("<w:sectPr>", f"<w:sectPr>{''.join(default_refs)}", 1)
            xml = f"<w:p><w:pPr>{section}</w:pPr></w:p>"
        elif fb["kind"] == "chart":
            xml = embed_chart(fb["chart"])
        elif fb["kind"] == "image":
            xml = embed_image(fb["image"])
        else:
            raise ValueError(f"unknown block kind: {fb.get('kind')}")
        if options.get("inks") is not None:
            xml = strip_ink_runs(xml)
        block_inks = inks_by_block.get(i)
        if block_inks and re.match(r"<w:p[\s/>]", xml):
            injected = inject_ink_runs_into_paragraph(
                xml, "".join(ink_run_xml(k) for k in block_inks)
            )
            if injected is not None:
                xml = injected
        if fb.get("revision"):
            rev = fb["revision"]
            rev_kind = rev.get("kind")
            if rev_kind not in ("ins", "del", "moveFrom", "moveTo"):
                raise ValueError("revision kind must be ins, del, moveFrom, or moveTo")
            if not re.match(rf"^<w:{rev_kind}[\s>]", xml):
                rev_id = allocate_revision_id(value=rev.get("id"), state=gen_ctx)
                attrs = (
                    f' w:id="{escape_xml_attr(str(rev_id))}"'
                    f' w:author="{escape_xml_attr(rev.get("author") or "")}"'
                    + (
                        f' w:date="{escape_xml_attr(rev["date"])}"'
                        if rev.get("date")
                        else ""
                    )
                )
                if re.match(r'<w:p\b[^>]*/\s*>$', xml):
                    xml = re.sub(r'/\s*>$', f'><w:{rev_kind}{attrs}></w:{rev_kind}></w:p>', xml, count=1)
                elif re.match(r'<w:p[\s>]', xml):
                    match = re.search(r'<w:pPr\b[^>]*>[\s\S]*?</w:pPr>|<w:pPr\b[^>]*/>', xml)
                    start = xml.find('>') + 1
                    if match:
                        start = match.end()
                    end = xml.rfind('</w:p>')
                    if rev_kind in ("del", "moveFrom"):
                        body = re.sub(r'<(/?)w:t(?=[\s>])', r'<\1w:delText', xml[start:end])
                    else:
                        body = xml[start:end]
                    xml = xml[:start] + f'<w:{rev_kind}{attrs}>' + body + f'</w:{rev_kind}>' + xml[end:]
                else:
                    raise ValueError('revision requires a paragraph or an existing revision wrapper')
        if shell is not None and source_index in grouped_shells:
            xml = elements[source_index]["sdtBeforeXml"] + xml

        if shell is not active_shell:
            if active_shell is not None:
                parts[-1] += active_shell["closeXml"]

            if shell is not None:
                xml = shell["openXml"] + xml

            active_shell = shell

        parts.append(xml)

    if active_shell is not None:
        parts[-1] += active_shell["closeXml"]

    hidden_inserted = 0
    for block in parsed.blocks:
        if block.hidden and block.docx_index is not None:
            el = elements[block.docx_index]
            xml = document_xml[el["start"] : el["end"]]
            if block is sect_block:
                if options.get("section"):
                    xml = apply_section_settings(xml, options["section"])
                if options.get("sectionStartType"):
                    xml = apply_section_start_type(xml, options["sectionStartType"])
                if options.get("pgNumType") is not None:
                    xml = apply_page_num_type(
                        xml,
                        options["pgNumType"].get("fmt"),
                        options["pgNumType"].get("start"),
                    )
                title_pg = (options.get("section") or {}).get("titlePg", options.get("titlePg"))
                if title_pg is not None:
                    xml = _apply_title_pg(sect_pr_xml=xml, on=title_pg)
                if hf_ref_tags:
                    xml = re.sub(r'<w:sectPr([^>]*)/\s*>', r'<w:sectPr\1></w:sectPr>', xml, count=1)
                    xml = re.sub(
                        r"(<w:sectPr[^>]*>)", r"\1" + "".join(hf_ref_tags), xml, count=1
                    )
            position = len(parts)
            for index, fb in enumerate(final_blocks):
                source_index = fb.get("sourceIndex", fb.get("docxIndex"))
                if source_index is not None and source_index > block.docx_index:
                    position = index + hidden_inserted
                    break
            parts.insert(position, xml)
            hidden_inserted += 1

    if sect_block is None and hf_ref_tags:
        parts.append('<w:sectPr>' + ''.join(hf_ref_tags) + '</w:sectPr>')

    new_document_xml = (
        document_xml[:body_start] + "".join(parts) + document_xml[body_end:]
    )
    if "<m:" in new_document_xml and not re.search(
        r"<w:document[^>]*xmlns:m=", new_document_xml
    ):
        new_document_xml = re.sub(
            r'<w:document(?=[\s>])',
            '<w:document xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"',
            new_document_xml,
            count=1,
        )
    if options.get("pageColor") is not None:
        new_document_xml = _apply_page_color(new_document_xml, options["pageColor"])

    settings_path = "word/settings.xml"
    settings_xml = None
    settings_is_new = False
    toc_field_present = _has_toc_field(new_document_xml)
    if (
        options.get("pageColor")
        or options.get("protection") is not None
        or options.get("evenAndOddHeaders") is not None
        or toc_field_present
    ):
        try:
            xml = zf.read(settings_path).decode("utf-8")
        except KeyError:
            xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
                '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"></w:settings>'
            )
            settings_is_new = True
            nonlocal_holder[0] += 1
            new_rels.append(
                {
                    "rId": f"rId{nonlocal_holder[0]}",
                    "type": SETTINGS_REL_TYPE,
                    "target": "settings.xml",
                    "external": False,
                }
            )
        xml = re.sub(r'<w:settings([^>]*)/\s*>', r'<w:settings\1></w:settings>', xml, count=1)
        touched = False
        if options.get("pageColor"):
            xml = re.sub(r'<w:displayBackgroundShape\b[^>]*(?:/\s*>|>[\s\S]*?</w:displayBackgroundShape>)', '', xml)
            xml = re.sub(
                r"(<w:settings[^>]*>)", r"\1<w:displayBackgroundShape/>", xml, count=1
            )
            touched = True
        if options.get("protection") is not None:
            xml = _apply_protection(xml, options["protection"])
            touched = True
        if options.get("evenAndOddHeaders") is not None:
            xml = _apply_even_odd(xml, options["evenAndOddHeaders"])
            touched = True
        if toc_field_present and "<w:updateFields" not in xml:
            xml = re.sub(
                r"(<w:settings[^>]*>)",
                r'\1<w:updateFields w:val="true"/>',
                xml,
                count=1,
            )
            touched = True
        if touched:
            settings_xml = xml

    rels_changed = False
    if options.get("inks") is not None and rels_xml:
        cleaned = INK_REL_RE.sub("", rels_xml)
        if cleaned != rels_xml:
            rels_xml, rels_changed = cleaned, True
    if new_rels:
        inserts = "".join(
            f'<Relationship Id="{escape_xml_attr(r["rId"])}" Type="{r["type"]}" Target="{escape_xml_attr(r["target"])}"'
            + (' TargetMode="External"' if r["external"] else "")
            + "/>"
            for r in new_rels
        )
        rels_xml = rels_xml.replace("</Relationships>", inserts + "</Relationships>", 1)
        rels_changed = True

    content_types_path = "[Content_Types].xml"
    content_types_xml = None
    has_new_parts = (
        len(used_ext) > 0
        or len(hf_overrides) > 0
        or len(new_chart_parts) > 0
        or len(new_chart_wbs) > 0
        or settings_is_new
        or comments_is_new
        or comments_ext_is_new
        or numbering_is_new
        or styles_is_new
        or any(p["isNew"] for p in notes_parts)
        or (sources_part or {}).get("isNew")
        or (theme_part or {}).get("isNew")
        or bool(options.get("partXml"))
        or bool(options.get("partBinary"))
    )
    if has_new_parts and content_types_path in zf.namelist():
        content_types_xml = zf.read(content_types_path).decode("utf-8")
        content_types_xml = re.sub(r'<Types([^>]*)/\s*>', r'<Types\1></Types>', content_types_xml, count=1)

        def add_override(part_name, content_type):
            nonlocal content_types_xml
            if f'PartName="{part_name}"' not in content_types_xml:
                content_types_xml = content_types_xml.replace(
                    "</Types>",
                    f'<Override PartName="{part_name}" ContentType="{content_type}"/></Types>',
                    1,
                )

        defaults = {m.group(2).lower() for m in re.finditer(r'<Default\b[^>]*\bExtension\s*=\s*([\'"])(.*?)\1', content_types_xml)}
        for name in set(options.get("partXml") or {}) | set(options.get("partBinary") or {}):
            if name in zf.namelist():
                continue
            if not name or name.startswith("/") or posixpath.normpath(name) != name or name.startswith("../"):
                raise ValueError(f"invalid package part name: {name!r}")
            explicit = (options.get("partContentTypes") or {}).get(name)
            ext = posixpath.splitext(name)[1].lstrip(".").lower()
            if explicit or ext not in defaults:
                content_type = explicit
                if not content_type:
                    if name in (options.get("partXml") or {}):
                        content_type = "application/xml"
                    else:
                        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
                add_override("/" + escape_xml_attr(name), escape_xml_attr(content_type))
        for ext in used_ext:
            if not re.search(rf'Extension="{ext}"', content_types_xml):
                mime = IMAGE_CONTENT_TYPE.get(ext)
                if not mime:
                    raise ValueError(
                        f"no content type registered for image extension: {ext}"
                    )
                content_types_xml = content_types_xml.replace(
                    "</Types>",
                    f'<Default Extension="{ext}" ContentType="{mime}"/></Types>',
                    1,
                )
        for override in hf_overrides:
            pn = re.search(r'PartName="([^"]+)"', override).group(1)
            if f'PartName="{pn}"' not in content_types_xml:
                content_types_xml = content_types_xml.replace(
                    "</Types>", override + "</Types>", 1
                )
        if comments_is_new:
            add_override(
                "/word/comments.xml",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
            )
        if comments_ext_is_new:
            add_override(
                "/word/commentsExtended.xml",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml",
            )
        if settings_is_new:
            add_override(
                "/word/settings.xml",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml",
            )
        if numbering_is_new:
            add_override(
                "/word/numbering.xml",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml",
            )
        if styles_is_new:
            add_override('/word/styles.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml')

        for part in new_chart_parts:
            add_override("/" + part["path"], CHART_CONTENT_TYPE)
        for wb in new_chart_wbs:
            add_override("/" + wb["xlsxPath"], XLSX_CONTENT_TYPE)
        for part in notes_parts:
            if part["isNew"]:
                add_override("/" + part["path"], NOTE_CONTENT_TYPE[part["kind"]])
        if sources_part and sources_part["isNew"]:
            if "xml" not in defaults:
                add_override("/" + sources_part["path"], "application/xml")
            add_override(
                "/" + sources_part["propsPath"],
                "application/vnd.openxmlformats-officedocument.customXmlProperties+xml",
            )
        if theme_part and theme_part["isNew"]:
            add_override("/" + THEME_PART_PATH, THEME_CONTENT_TYPE)

    core_out = None
    if CORE_PROPS_PATH in zf.namelist():
        core_out = _patch_core_props(
            zf.read(CORE_PROPS_PATH).decode("utf-8"), options.get("savedAt")
        )
    elif options.get("savedAt") is not None:
        core_out = _patch_core_props('<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"></cp:coreProperties>', options["savedAt"])
        if content_types_xml is None:
            content_types_xml = zf.read(content_types_path).decode("utf-8")
        content_types_xml = content_types_xml.replace('</Types>', '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>', 1)
        root_rels_path = '_rels/.rels'
        root_rels = zf.read(root_rels_path).decode('utf-8')
        root_id = _max_rel_id(root_rels) + 1
        root_rels = root_rels.replace('</Relationships>', f'<Relationship Id="rId{root_id}" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>', 1)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as oz:
        for name in zf.namelist():
            if options.get("inks") is not None and INK_MEDIA_PATH_RE.match(name):
                continue
            hf_part = next((p for p in hf_parts if p["path"] == name), None)
            if name == "word/document.xml":
                oz.writestr(name, new_document_xml)
            elif hf_part:
                oz.writestr(name, hf_part["xml"])
            elif name == rels_path and rels_changed:
                oz.writestr(name, rels_xml)
            elif name == content_types_path and content_types_xml is not None:
                oz.writestr(name, content_types_xml)
            elif name == settings_path and settings_xml is not None:
                oz.writestr(name, settings_xml)
            elif name == comments_path and comments_xml is not None:
                oz.writestr(name, comments_xml)
            elif name == comments_ext_path and comments_ext_xml is not None:
                oz.writestr(name, comments_ext_xml)
            elif name == numbering_path and numbering_out is not None:
                oz.writestr(name, numbering_out)
            elif name == styles_path and styles_out is not None:
                oz.writestr(name, styles_out)
            elif any(p["path"] == name for p in notes_parts):
                oz.writestr(
                    name, next(p["xml"] for p in notes_parts if p["path"] == name)
                )
            elif sources_part and name == sources_part["path"]:
                oz.writestr(name, sources_part["xml"])
            elif theme_part and name == THEME_PART_PATH:
                oz.writestr(name, theme_part["xml"])
            elif name == '_rels/.rels' and CORE_PROPS_PATH not in zf.namelist() and core_out is not None:
                oz.writestr(name, root_rels)
            elif name == CORE_PROPS_PATH and core_out is not None:
                oz.writestr(name, core_out)
            elif options.get("partXml") and name in options["partXml"]:
                oz.writestr(name, options["partXml"][name])
            elif options.get("partBinary") and name in options["partBinary"]:
                oz.writestr(name, base64.b64decode(options["partBinary"][name]))
            else:
                oz.writestr(name, zf.read(name))
        if core_out is not None and CORE_PROPS_PATH not in zf.namelist():
            oz.writestr(CORE_PROPS_PATH, core_out)
        for name, value in (options.get("partXml") or {}).items():
            if name not in zf.namelist():
                oz.writestr(name, value)
        for name, value in (options.get("partBinary") or {}).items():
            if name not in zf.namelist() and name not in (options.get("partXml") or {}):
                oz.writestr(name, base64.b64decode(value))
        for media in new_media:
            oz.writestr(media["path"], base64.b64decode(media["base64"]))
        for part in hf_parts:
            if part["path"] not in zf.namelist():
                oz.writestr(part["path"], part["xml"])
        if rels_changed and rels_path not in zf.namelist():
            oz.writestr(rels_path, rels_xml)
        if comments_is_new and comments_xml is not None:
            oz.writestr(comments_path, comments_xml)
        if comments_ext_is_new and comments_ext_xml is not None:
            oz.writestr(comments_ext_path, comments_ext_xml)
        if numbering_is_new and numbering_out is not None:
            oz.writestr(numbering_path, numbering_out)
        if styles_out is not None and styles_path not in zf.namelist():
            oz.writestr(styles_path, styles_out)
        if settings_is_new and settings_xml is not None:
            oz.writestr(settings_path, settings_xml)
        for part in new_chart_parts:
            oz.writestr(part["path"], part["xml"])
        for wb in new_chart_wbs:
            if wb["relsPath"] not in zf.namelist():
                oz.writestr(wb["relsPath"], wb["relsXml"])
            oz.writestr(wb["xlsxPath"], base64.b64decode(wb["base64"]))
        for part in notes_parts:
            if part["isNew"]:
                oz.writestr(part["path"], part["xml"])
        if sources_part and sources_part["isNew"]:
            oz.writestr(sources_part["path"], sources_part["xml"])
            oz.writestr(sources_part["propsPath"], build_sources_item_props_xml())
            rels_name = (
                sources_part["path"].replace("customXml/", "", 1).replace(".xml", "")
            )
            oz.writestr(
                f"customXml/_rels/{rels_name}.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/customXmlProps" '
                f'Target="{sources_part["propsPath"].replace("customXml/", "", 1)}"/></Relationships>',
            )
        if theme_part and theme_part["isNew"]:
            oz.writestr(THEME_PART_PATH, theme_part["xml"])
    return out.getvalue()


def _has_toc_field(document_xml: str) -> bool:
    """True when the assembled body contains a TOC field instruction."""
    return bool(re.search(r"<w:instrText[^>]*>[^<]*\bTOC\b", document_xml))


def _note_ref_from_run(r: dict):
    raw = r.get("note_ref", r.get("noteRef"))
    if raw is None and ("kind" in r or "id" in r):
        # Bare kind/id on the run are accepted as an anchor shorthand.
        raw = {"kind": r.get("kind"), "id": r.get("id")}
    return normalize_note_ref(raw)


def _coerce_generated_block(d: dict) -> GeneratedBlock:
    def pick(obj, snake, camel=None, default=None):
        if snake in obj:
            return obj[snake]
        if camel and camel in obj:
            return obj[camel]
        return default

    def revision(v):
        if v is None or isinstance(v, RevisionInfo):
            return v
        return RevisionInfo(
            author=str(v.get("author", "")),
            date=v.get("date"),
            id=str(v["id"]) if v.get("id") is not None else None,
        )

    runs = []
    for r in d.get("runs") or []:
        if isinstance(r, Run):
            runs.append(r)
        else:
            runs.append(
                Run(
                    text=str(r.get("text", "")),
                    raw_r_pr=pick(r, "raw_r_pr", "rawRPr"),
                    style_id=pick(r, "style_id", "styleId"),
                    bold=bool(r.get("bold", False)),
                    italic=bool(r.get("italic", False)),
                    underline=bool(r.get("underline", False)),
                    strike=bool(r.get("strike", False)),
                    color=r.get("color"),
                    size_half_points=pick(r, "size_half_points", "sizeHalfPoints"),
                    font=r.get("font"),
                    char_spacing_twips=pick(
                        r, "char_spacing_twips", "charSpacingTwips"
                    ),
                    char_scale_pct=pick(r, "char_scale_pct", "charScalePct"),
                    highlight=r.get("highlight"),
                    vert_align=pick(r, "vert_align", "vertAlign"),
                    em=r.get("em"),
                    link=r.get("link"),
                    comment_ids=pick(r, "comment_ids", "commentIds"),
                    ins=revision(r.get("ins")),
                    del_=revision(pick(r, "del_", "del")),
                    note_ref=_note_ref_from_run(r),
                    xe_term=pick(r, "xe_term", "xeTerm"),
                    ref_field=pick(r, "ref_field", "refField"),
                    instr_field=pick(r, "instr_field", "instrField"),
                    r_pr_change=pick(r, "r_pr_change", "rPrChange"),
                    math=r.get("math"),
                    ruby=r.get("ruby"),
                )
            )
    fmt = d.get("format")

    if isinstance(fmt, dict):
        fmt = paragraph_format_from_json(values=fmt)

    return GeneratedBlock(
        type=d.get("type", "paragraph"),
        runs=runs,
        level=d.get("level"),
        style_id=pick(d, "style_id", "styleId"),
        list=d.get("list"),
        format=fmt,
        raw_p_pr=pick(d, "raw_p_pr", "rawPPr"),
        bookmarks=d.get("bookmarks"),
        hidden_bookmarks=pick(d, "hidden_bookmarks", "hiddenBookmarks"),
        comment_starts=pick(d, "comment_starts", "commentStarts"),
        comment_ends=pick(d, "comment_ends", "commentEnds"),
        sdt_shell=pick(d, "sdt_shell", "sdtShell"),
        p_pr_change=pick(d, "p_pr_change", "pPrChange"),
    )
