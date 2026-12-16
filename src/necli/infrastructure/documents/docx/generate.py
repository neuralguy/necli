from __future__ import annotations

import json
import re

from necli.infrastructure.documents.docx.serialization import paragraph_format_from_json
from necli.infrastructure.documents.docx.table_format import (
    BORDER_SIDES,
    border_xml,
    row_properties_xml,
    shading_xml,
    table_look_xml,
    table_width_properties,
)

from .models import GeneratedBlock, ParaFormat, Run, normalize_note_ref
from .xml_utils import escape_xml_attr, escape_xml_text

EMU_PER_PX = 9525
EMU_PER_PT = 12700
TABLE_HEADER_FILL = "F2F2F2"

PPR_CHILD_ORDER = [
    "w:pStyle",
    "w:keepNext",
    "w:keepLines",
    "w:pageBreakBefore",
    "w:framePr",
    "w:widowControl",
    "w:numPr",
    "w:suppressLineNumbers",
    "w:pBdr",
    "w:shd",
    "w:tabs",
    "w:suppressAutoHyphens",
    "w:kinsoku",
    "w:wordWrap",
    "w:overflowPunct",
    "w:topLinePunct",
    "w:autoSpaceDE",
    "w:autoSpaceDN",
    "w:bidi",
    "w:adjustRightInd",
    "w:snapToGrid",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:mirrorIndents",
    "w:suppressOverlap",
    "w:jc",
    "w:textDirection",
    "w:textAlignment",
    "w:textboxTightWrap",
    "w:outlineLvl",
    "w:divId",
    "w:cnfStyle",
    "w:rPr",
    "w:sectPr",
    "w:pPrChange",
]

RPR_CHILD_ORDER = [
    "w:rStyle",
    "w:rFonts",
    "w:b",
    "w:bCs",
    "w:i",
    "w:iCs",
    "w:caps",
    "w:smallCaps",
    "w:strike",
    "w:dstrike",
    "w:outline",
    "w:shadow",
    "w:emboss",
    "w:imprint",
    "w:noProof",
    "w:snapToGrid",
    "w:vanish",
    "w:webHidden",
    "w:color",
    "w:spacing",
    "w:w",
    "w:kern",
    "w:position",
    "w:sz",
    "w:szCs",
    "w:highlight",
    "w:u",
    "w:effect",
    "w:bdr",
    "w:shd",
    "w:fitText",
    "w:vertAlign",
    "w:rtl",
    "w:cs",
    "w:em",
    "w:lang",
    "w:eastAsianLayout",
    "w:specVanish",
    "w:oMath",
    "w:rPrChange",
]

FORMAT_MANAGED = {
    "w:keepNext",
    "w:keepLines",
    "w:pageBreakBefore",
    "w:pBdr",
    "w:shd",
    "w:bidi",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:jc",
}


def split_xml_children(xml: str) -> list[tuple[str, str]]:
    """Split a fragment into top-level children without losing lexical content"""
    token = re.compile(r'<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<\?[\s\S]*?\?>|<(/?)([A-Za-z0-9:._-]+)((?:"[^"]*"|\'[^\']*\'|[^"\'>])*)>')
    out, stack, start, cursor = [], [], 0, 0
    for match in token.finditer(xml):
        gap = xml[cursor:match.start()]
        if "<" in gap:
            raise ValueError("malformed XML fragment")
        if not stack and gap:
            out.append(("", gap))
        cursor = match.end()
        if match.group(2) is None:
            if not stack:
                out.append(("", match.group(0)))
            continue
        name = match.group(2)
        if match.group(1):
            if not stack or stack.pop() != name:
                raise ValueError("unbalanced XML fragment")
            if not stack:
                out.append((name, xml[start:match.end()]))
        elif match.group(3).rstrip().endswith("/"):
            if not stack:
                out.append((name, match.group(0)))
        else:
            if not stack:
                start = match.start()
            stack.append(name)
    if stack or "<" in xml[cursor:]:
        raise ValueError("unbalanced XML fragment")
    if xml[cursor:]:
        out.append(("", xml[cursor:]))
    return out


def paragraph_format_children(fmt: ParaFormat | None):
    """Serialize modeled paragraph properties as individual OOXML elements"""
    if not fmt:
        return []
    out = []
    if fmt.keep_next:
        out.append(("w:keepNext", "<w:keepNext/>"))
    if fmt.keep_lines:
        out.append(("w:keepLines", "<w:keepLines/>"))
    if fmt.page_break_before:
        out.append(("w:pageBreakBefore", "<w:pageBreakBefore/>"))
    if fmt.widow_control is not None:
        out.append(
            (
                "w:widowControl",
                "<w:widowControl/>"
                if fmt.widow_control
                else '<w:widowControl w:val="0"/>',
            )
        )
    if fmt.borders:

        def line(side):
            return f'<w:{side} w:val="single" w:sz="4" w:space="1" w:color="auto"/>'

        sides = []
        if "t" in fmt.borders:
            sides.append(line("top"))
        if "l" in fmt.borders:
            sides.append(line("left"))
        if "b" in fmt.borders:
            sides.append(line("bottom"))
        if "r" in fmt.borders:
            sides.append(line("right"))
        if sides:
            out.append(("w:pBdr", f"<w:pBdr>{''.join(sides)}</w:pBdr>"))
    if fmt.shading_fill:
        out.append(
            (
                "w:shd",
                f'<w:shd w:val="clear" w:color="auto" w:fill="{escape_xml_attr(fmt.shading_fill)}"/>',
            )
        )
    if fmt.bidi:
        out.append(("w:bidi", "<w:bidi/>"))
    if fmt.contextual_spacing:
        out.append(("w:contextualSpacing", "<w:contextualSpacing/>"))
    sp = []
    if fmt.space_before is not None:
        sp.append(f'w:before="{round(fmt.space_before)}"')
    if fmt.space_after is not None:
        sp.append(f'w:after="{round(fmt.space_after)}"')
    if fmt.line_raw_twips is not None:
        if fmt.line_rule not in (None, "auto", "exact", "atLeast"):
            raise ValueError("invalid paragraph line spacing rule")
        sp.append(f'w:line="{round(fmt.line_raw_twips)}"')
        if fmt.line_rule is not None:
            sp.append(f'w:lineRule="{fmt.line_rule}"')
    elif fmt.line_spacing and fmt.line_spacing > 0:
        sp.append(f'w:line="{round(fmt.line_spacing * 240)}"')
        sp.append('w:lineRule="auto"')
    if sp:
        out.append(("w:spacing", f"<w:spacing {' '.join(sp)}/>"))
    ind = []
    if fmt.indent_left is not None:
        ind.append(f'w:left="{round(fmt.indent_left)}"')
    if fmt.indent_right is not None:
        ind.append(f'w:right="{round(fmt.indent_right)}"')
    if fmt.indent_first_line is not None:
        if fmt.indent_first_line >= 0:
            ind.append(f'w:firstLine="{round(fmt.indent_first_line)}"')
        else:
            ind.append(f'w:hanging="{round(-fmt.indent_first_line)}"')
    if ind:
        out.append(("w:ind", f"<w:ind {' '.join(ind)}/>"))
    if fmt.align:
        jc = "both" if fmt.align == "justify" else fmt.align
        if fmt.bidi and jc in ("left", "right"):
            jc = "right" if jc == "left" else "left"
        out.append(("w:jc", f'<w:jc w:val="{escape_xml_attr(jc)}"/>'))
    if fmt.tab_stops:
        tabs = []
        for ts in fmt.tab_stops:
            pos = int(ts["pos"])
            x = f'<w:tab w:val="{escape_xml_attr(ts["val"])}" w:pos="{pos}"'
            if ts.get("leader") and ts["leader"] != "none":
                x += f' w:leader="{escape_xml_attr(ts["leader"])}"'
            tabs.append(x + "/>")
        out.append(("w:tabs", f"<w:tabs>{''.join(tabs)}</w:tabs>"))
    if fmt.drop_cap:
        out.append(
            (
                "w:framePr",
                (
                    f'<w:framePr w:dropCap="{escape_xml_attr(fmt.drop_cap["type"])}" w:lines="{int(fmt.drop_cap["lines"])}" '
                    'w:wrap="around" w:vAnchor="text" w:hAnchor="text"/>'
                ),
            )
        )
    return out


def merge_p_pr_format(raw_p_pr: str, fmt: ParaFormat | None) -> str:
    """Merge modeled paragraph formatting while preserving untouched OOXML.

    A parsed paragraph can contain details the public model does not represent
    (custom border colors, auto-spacing flags, compatibility attributes, etc.).
    Replacing every managed child on any edit would silently destroy those
    details, so a group is rebuilt only when its modeled semantic value differs.
    """
    if fmt is None:
        return raw_p_pr
    m = re.match(r'<w:pPr(?=[\s>])(?:"[^"]*"|\'[^\']*\'|[^"\'>])*>' , raw_p_pr)
    fresh = paragraph_format_children(fmt=fmt)
    fresh.sort(
        key=lambda c: PPR_CHILD_ORDER.index(c[0]) if c[0] in PPR_CHILD_ORDER else 99
    )
    if not m:
        return f"<w:pPr>{''.join(x for _, x in fresh)}</w:pPr>" if fresh else ""
    open_tag = m.group(0)
    inner = raw_p_pr[len(open_tag) : len(raw_p_pr) - len("</w:pPr>")]
    raw_children = split_xml_children(inner)

    def raw_of(tag):
        return next((x for n, x in raw_children if n == tag), None)

    fresh_by = {n: x for n, x in fresh}

    def attr(xml, name):
        if not xml:
            return None
        mm = re.search(rf'\s{re.escape(name)}="([^"]*)"', xml)
        return mm.group(1) if mm else None

    def int_attr(xml, *names):
        for name in names:
            v = attr(xml, name)
            if v is not None:
                try:
                    return int(v)
                except ValueError:
                    return None
        return None

    def bool_xml(xml):
        if not xml:
            return False
        v = attr(xml, "w:val")
        return v is None or v.lower() not in ("0", "false", "off", "none")

    def border_sides(xml):
        if not xml:
            return None
        out = ""
        for side, ch in (("top", "t"), ("bottom", "b"), ("left", "l"), ("right", "r")):
            mm = re.search(rf"<w:{side}\b[^>]*/?>", xml)
            if mm:
                v = attr(mm.group(0), "w:val")
                if v not in ("none", "nil"):
                    out += ch
        return out or None

    def tabs_model(xml):
        if not xml:
            return None
        out = []
        for mm in re.finditer(r"<w:tab\b[^>]*/>", xml):
            tag = mm.group(0)
            try:
                pos = int(attr(tag, "w:pos"))
            except (TypeError, ValueError):
                continue
            val = attr(tag, "w:val") or "left"
            item = {"pos": pos, "val": val}
            leader = attr(tag, "w:leader")
            if leader and leader != "none":
                item["leader"] = leader
            out.append(item)
        return out or None

    def group_equal(tag, raw):
        if tag == "w:keepNext":
            return bool_xml(raw) == bool(fmt.keep_next)
        if tag == "w:keepLines":
            return bool_xml(raw) == bool(fmt.keep_lines)
        if tag == "w:pageBreakBefore":
            return bool_xml(raw) == bool(fmt.page_break_before)
        if tag == "w:widowControl":
            return fmt.widow_control is None or bool_xml(raw) == bool(fmt.widow_control)
        if tag == "w:contextualSpacing":
            return bool_xml(raw) == bool(fmt.contextual_spacing)
        if tag == "w:bidi":
            return bool_xml(raw) == bool(fmt.bidi)
        if tag == "w:shd":
            fill = attr(raw, "w:fill")
            return (None if fill in (None, "auto") else fill) == fmt.shading_fill
        if tag == "w:pBdr":
            return border_sides(raw) == (fmt.borders or None)
        if tag == "w:spacing":
            before = int_attr(raw, "w:before")
            after = int_attr(raw, "w:after")
            line = int_attr(raw, "w:line")
            rule = attr(raw, "w:lineRule") or ("auto" if line is not None else None)
            if before != fmt.space_before or after != fmt.space_after:
                return False
            if line is None:
                return fmt.line_raw_twips is None and fmt.line_spacing is None
            if fmt.line_raw_twips is not None and line != round(fmt.line_raw_twips):
                return False
            if (
                fmt.line_raw_twips is None
                and fmt.line_spacing is not None
                and line != round(fmt.line_spacing * 240)
            ):
                return False
            return (fmt.line_rule or "auto") == rule
        if tag == "w:ind":
            left = int_attr(raw, "w:left", "w:start")
            right = int_attr(raw, "w:right", "w:end")
            first = int_attr(raw, "w:firstLine")
            hanging = int_attr(raw, "w:hanging")
            modeled_first = fmt.indent_first_line
            raw_first = (
                first
                if first is not None
                else (-hanging if hanging is not None else None)
            )
            return (
                left == fmt.indent_left
                and right == fmt.indent_right
                and raw_first == modeled_first
            )
        if tag == "w:jc":
            raw_jc = attr(raw, "w:val")
            modeled = fmt.align
            if modeled == "justify":
                modeled = "both"
            if fmt.bidi and modeled in ("left", "right"):
                modeled = "right" if modeled == "left" else "left"
            # start/end are equivalent to left/right in the public model.
            if raw_jc == "start":
                raw_jc = "left"
            if raw_jc == "end":
                raw_jc = "right"
            return raw_jc == modeled
        if tag == "w:tabs":
            return fmt.tab_stops is None or tabs_model(raw) == fmt.tab_stops
        if tag == "w:framePr":
            if fmt.drop_cap is None:
                return True
            try:
                lines = int(attr(raw, "w:lines") or 3)
            except ValueError:
                lines = 3
            return attr(raw, "w:dropCap") == fmt.drop_cap.get("type") and lines == int(
                fmt.drop_cap.get("lines", 3)
            )
        return True

    managed = set(FORMAT_MANAGED)
    for tag, value in (("w:shd", fmt.shading_fill), ("w:pBdr", fmt.borders), ("w:jc", fmt.align)):
        if value is None:
            managed.discard(tag)
    if all(value is None for value in (fmt.space_before, fmt.space_after, fmt.line_raw_twips, fmt.line_spacing)):
        managed.discard("w:spacing")
    if all(value is None for value in (fmt.indent_left, fmt.indent_right, fmt.indent_first_line)):
        managed.discard("w:ind")
    if fmt.widow_control is not None:
        managed.add("w:widowControl")
    if fmt.tab_stops is not None:
        managed.add("w:tabs")
    if fmt.drop_cap is not None:
        managed.add("w:framePr")

    changed = set()
    for tag in managed:
        raw = raw_of(tag)
        if (raw is not None and not group_equal(tag, raw)) or (
            raw is None and tag in fresh_by
        ):
            changed.add(tag)

    kept = [(n, x) for n, x in raw_children if n not in changed]
    replacements = [(n, x) for n, x in fresh if n in changed]
    for index, (tag, replacement) in enumerate(replacements):
        raw = raw_of(tag)
        if not raw or tag not in ("w:spacing", "w:ind"):
            continue
        optional = []
        if tag == "w:spacing":
            if fmt.space_before is None:
                optional.append("w:before")
            if fmt.space_after is None:
                optional.append("w:after")
            if fmt.line_raw_twips is None and fmt.line_spacing is None:
                optional.extend(("w:line", "w:lineRule"))
        else:
            if fmt.indent_left is None:
                optional.extend(("w:left", "w:start"))
            if fmt.indent_right is None:
                optional.extend(("w:right", "w:end"))
            if fmt.indent_first_line is None:
                optional.extend(("w:firstLine", "w:hanging"))
        for name in optional:
            match = re.search(rf'\s{re.escape(name)}\s*=\s*("[^"]*"|\'[^\']*\')', raw)
            if match:
                replacement = replacement.replace("/>", match.group(0) + "/>", 1)
        replacements[index] = (tag, replacement)
    combined = kept + replacements
    if not combined:
        return ""
    combined.sort(
        key=lambda c: PPR_CHILD_ORDER.index(c[0]) if c[0] in PPR_CHILD_ORDER else 99
    )
    return f"{open_tag}{''.join(x for _, x in combined)}</w:pPr>"


def _model_rpr_children(run: Run, inside_link: bool):
    out = []
    if inside_link:
        out.append(("w:rStyle", '<w:rStyle w:val="Hyperlink"/>'))
    elif run.style_id:
        out.append(("w:rStyle", f'<w:rStyle w:val="{escape_xml_attr(run.style_id)}"/>'))
    if run.font:
        f = escape_xml_attr(run.font)
        out.append(
            (
                "w:rFonts",
                f'<w:rFonts w:ascii="{f}" w:eastAsia="{f}" w:hAnsi="{f}" w:cs="{f}"/>',
            )
        )
    if run.bold:
        out.append(("w:b", "<w:b/>"))
    if run.italic:
        out.append(("w:i", "<w:i/>"))
    if run.strike:
        out.append(("w:strike", "<w:strike/>"))
    if run.color:
        out.append(("w:color", f'<w:color w:val="{escape_xml_attr(run.color)}"/>'))
    if run.char_spacing_twips is not None:
        out.append(("w:spacing", f'<w:spacing w:val="{int(run.char_spacing_twips)}"/>'))
    if run.char_scale_pct is not None:
        scale = max(1, min(600, int(run.char_scale_pct)))
        out.append(("w:w", f'<w:w w:val="{scale}"/>'))
    if run.size_half_points is not None:
        try:
            size = int(run.size_half_points)
        except (TypeError, ValueError) as exc:
            raise ValueError("run size_half_points must be a positive integer") from exc
        if size <= 0:
            raise ValueError("run size_half_points must be a positive integer")
        out.append(("w:sz", f'<w:sz w:val="{size}"/>'))
        out.append(("w:szCs", f'<w:szCs w:val="{size}"/>'))
    if run.highlight:
        out.append(
            ("w:highlight", f'<w:highlight w:val="{escape_xml_attr(run.highlight)}"/>')
        )
    if run.underline:
        out.append(("w:u", '<w:u w:val="single"/>'))
    if run.vert_align and run.vert_align in ("superscript", "subscript"):
        out.append(("w:vertAlign", f'<w:vertAlign w:val="{run.vert_align}"/>'))
    if run.em:
        out.append(("w:em", f'<w:em w:val="{escape_xml_attr(run.em)}"/>'))
    return out


def _raw_attr(xml, attr):
    if not xml:
        return None
    m = re.search(rf' {re.escape(attr)}="([^"]*)"', xml)
    return m.group(1) if m else None


def _raw_bool(xml):
    if not xml:
        return False
    v = _raw_attr(xml, "w:val")
    if v is None:
        return True
    return v.lower() not in ("0", "false", "none", "off")


def merge_r_pr_model(raw_r_pr: str, run: Run, inside_link: bool) -> str:
    m = re.match(r"<w:rPr(?: [^>]*)?>", raw_r_pr)
    fresh = _model_rpr_children(run, inside_link)
    if not m:
        return f"<w:rPr>{''.join(x for _, x in fresh)}</w:rPr>" if fresh else ""
    open_tag = m.group(0)
    inner = raw_r_pr[len(open_tag) : len(raw_r_pr) - len("</w:rPr>")]
    raw_children = split_xml_children(inner)

    def raw_of(tag):
        return next((x for n, x in raw_children if n == tag), None)

    def group_equal(key):
        if key == "rStyle":
            raw = _raw_attr(raw_of("w:rStyle"), "w:val")
            modeled = "Hyperlink" if inside_link else run.style_id
            return raw == modeled or (raw == "Hyperlink" and not modeled)
        if key == "rFonts":
            a = raw_of("w:rFonts")
            if run.font is None:
                return a is None
            return all(_raw_attr(a, slot) == run.font for slot in ("w:ascii", "w:eastAsia", "w:hAnsi", "w:cs"))
        if key == "bold":
            return _raw_bool(raw_of("w:b")) == bool(run.bold)
        if key == "italic":
            return _raw_bool(raw_of("w:i")) == bool(run.italic)
        if key == "strike":
            return _raw_bool(raw_of("w:strike")) == bool(run.strike)
        if key == "color":
            raw = _raw_attr(raw_of("w:color"), "w:val")
            return (None if raw == "auto" else raw) == run.color
        if key == "size":
            raw = _raw_attr(raw_of("w:sz"), "w:val")
            try:
                rv = int(raw) if raw else None
            except ValueError:
                return False
            return rv == run.size_half_points
        if key == "highlight":
            raw = _raw_attr(raw_of("w:highlight"), "w:val")
            return (None if raw == "none" else raw) == run.highlight
        if key == "underline":
            val = _raw_attr(raw_of("w:u"), "w:val")
            raw_on = raw_of("w:u") is not None and (
                val is None or val.lower() not in ("none", "0", "false", "off")
            )
            return raw_on == bool(run.underline)
        if key == "spacing":
            raw = _raw_attr(raw_of("w:spacing"), "w:val")
            try:
                rv = int(raw) if raw is not None else None
            except ValueError:
                rv = None
            return rv == run.char_spacing_twips
        if key == "scale":
            raw = _raw_attr(raw_of("w:w"), "w:val")
            try:
                rv = int(raw) if raw is not None else None
            except ValueError:
                rv = None
            return rv == run.char_scale_pct
        if key == "vertAlign":
            raw = _raw_attr(raw_of("w:vertAlign"), "w:val")
            modeled = raw if raw in ("superscript", "subscript") else None
            return modeled == run.vert_align
        if key == "em":
            return _raw_attr(raw_of("w:em"), "w:val") == run.em
        return True

    groups = [
        ("rStyle", ["w:rStyle"]),
        ("rFonts", ["w:rFonts"]),
        ("bold", ["w:b", "w:bCs"]),
        ("italic", ["w:i", "w:iCs"]),
        ("strike", ["w:strike"]),
        ("color", ["w:color"]),
        ("spacing", ["w:spacing"]),
        ("scale", ["w:w"]),
        ("size", ["w:sz", "w:szCs"]),
        ("highlight", ["w:highlight"]),
        ("underline", ["w:u"]),
        ("vertAlign", ["w:vertAlign"]),
        ("em", ["w:em"]),
    ]
    rebuilt, fresh_out = set(), []
    fresh_by = {}
    for f in fresh:
        g = next(grp for grp, tags in groups if f[0] in tags)
        fresh_by.setdefault(g, []).append(f)
    for g, tags in groups:
        if group_equal(g):
            continue
        rebuilt.update(tags)
        fresh_out.extend(fresh_by.get(g, []))
    kept = [(n, x) for n, x in raw_children if n not in rebuilt]

    def rank(n):
        return RPR_CHILD_ORDER.index(n) if n in RPR_CHILD_ORDER else -1

    parts, fi, prev = [], 0, -1
    for n, x in kept:
        own = rank(n)
        effective = prev if own == -1 else max(own, prev)
        while fi < len(fresh_out) and rank(fresh_out[fi][0]) < effective:
            parts.append(fresh_out[fi][1])
            fi += 1
        parts.append(x)
        prev = effective
    while fi < len(fresh_out):
        parts.append(fresh_out[fi][1])
        fi += 1
    if not parts:
        return ""
    return f"{open_tag}{''.join(parts)}</w:rPr>"


def _bookmark_id(name: str) -> int:
    h = 0
    for ch in name:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
        if h >= 0x80000000:
            h -= 0x100000000
    return abs(h) % 0x7FFFFFFF


def _bookmarks_xml(names):
    if not names:
        return ""
    out = []
    for n in names:
        i = _bookmark_id(n)
        out.append(
            f'<w:bookmarkStart w:id="{i}" w:name="{escape_xml_attr(n)}"/><w:bookmarkEnd w:id="{i}"/>'
        )
    return "".join(out)


def _run_fragment_xml(run: Run, inside_link: bool) -> str:
    if run.math:
        return run.math["omml"]
    if run.ruby:
        return f"<w:r>{run.ruby['xml']}</w:r>"
    if run.note_ref:
        ref = normalize_note_ref(run.note_ref)
        tag = "w:footnoteReference" if ref["kind"] == "footnote" else "w:endnoteReference"
        return (
            '<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr>'
            f'<{tag} w:id="{escape_xml_attr(ref["id"])}"/></w:r>'
        )
    if run.ref_field is not None:
        name = run.ref_field.replace('"', "")
        clone = Run(
            del_=run.del_,
            text=run.text,
            raw_r_pr=run.raw_r_pr,
            style_id=run.style_id,
            bold=run.bold,
            italic=run.italic,
            underline=run.underline,
            strike=run.strike,
            color=run.color,
            size_half_points=run.size_half_points,
            font=run.font,
            char_spacing_twips=run.char_spacing_twips,
            char_scale_pct=run.char_scale_pct,
            highlight=run.highlight,
            vert_align=run.vert_align,
            em=run.em,
        )
        return (
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> REF {escape_xml_text(name)} \\h </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            + _generate_run_xml(clone, inside_link)
            + '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )
    if run.instr_field is not None:
        clone = Run(
            del_=run.del_,
            text=run.text,
            raw_r_pr=run.raw_r_pr,
            style_id=run.style_id,
            bold=run.bold,
            italic=run.italic,
            underline=run.underline,
            strike=run.strike,
            color=run.color,
            size_half_points=run.size_half_points,
            font=run.font,
            char_spacing_twips=run.char_spacing_twips,
            char_scale_pct=run.char_scale_pct,
            highlight=run.highlight,
            vert_align=run.vert_align,
            em=run.em,
        )
        return (
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> {escape_xml_text(run.instr_field)} </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            + _generate_run_xml(clone, inside_link)
            + '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )
    xml = "" if run.text == "" else _generate_run_xml(run, inside_link)
    if run.xe_term is not None:
        term = run.xe_term.replace('"', "")
        xml += (
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> XE "{escape_xml_text(term)}" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        )
    return xml


def _generate_run_xml(run: Run, inside_link: bool) -> str:
    if run.raw_r_pr is not None:
        r_pr = merge_r_pr_model(run.raw_r_pr, run, inside_link)
    else:
        props = [x for _, x in _model_rpr_children(run, inside_link)]
        r_pr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    text_tag = "w:delText" if run.del_ else "w:t"
    segments, buf = [], []

    def flush():
        if buf:
            segments.append(
                f'<{text_tag} xml:space="preserve">{escape_xml_text("".join(buf))}</{text_tag}>'
            )
            buf.clear()

    for ch in run.text:
        if ch == "\t":
            flush()
            segments.append("<w:tab/>")
        elif ch == "\n":
            flush()
            segments.append("<w:br/>")
        elif ch == "\f":
            flush()
            segments.append('<w:br w:type="page"/>')
        else:
            buf.append(ch)
    flush()
    return f"<w:r>{r_pr}{''.join(segments)}</w:r>"


def _rev_key(r: Run):
    if r.ins or r.del_:

        return json.dumps(
            [
                r.ins.author if r.ins else None,
                r.ins.date if r.ins else None,
                r.ins.id if r.ins else None,
                r.del_.author if r.del_ else None,
                r.del_.date if r.del_ else None,
                r.del_.id if r.del_ else None,
            ]
        )
    return ""


def revision_id(value):
    """Normalize a revision identifier to its numeric identity"""
    text = str(value)
    if not text.isascii() or not text.isdecimal():
        raise ValueError("revision id must be a non-negative integer")

    return int(text)


def allocate_revision_id(value, state):
    """Allocate an unused revision identifier while reserving explicit requests"""
    ids = state.setdefault("revisionIds", set())
    reserved = state.setdefault("revisionReserved", set())
    if value is not None:
        requested = revision_id(value=value)
        if requested not in ids:
            ids.add(requested)
            return str(value)

    seq = state.get("revisionSequence", 9001)
    while seq in ids or seq in reserved:
        seq += 1

    ids.add(seq)
    state["revisionSequence"] = seq + 1
    return str(seq)


def _rev_attrs(info, state):
    """Build revision attributes using the shared allocation context"""
    rev_id = allocate_revision_id(value=info.id, state=state)
    attrs = f' w:id="{escape_xml_attr(rev_id)}" w:author="{escape_xml_attr(info.author)}"'
    if info.date:
        attrs += f' w:date="{escape_xml_attr(info.date)}"'

    return attrs


def _runs_xml(runs: list[Run], allocate, state=None) -> str:
    if state is None:
        state = {}

    reserved = state.setdefault("revisionReserved", set())
    for run in runs:
        for info in (run.ins, run.del_):
            if info and info.id is not None:
                reserved.add(revision_id(value=info.id))

    first_of, last_of = {}, {}
    for i, run in enumerate(runs):
        for cid in run.comment_ids or []:
            first_of.setdefault(cid, i)
            last_of[cid] = i

    def starts_at(i):
        return "".join(
            f'<w:commentRangeStart w:id="{escape_xml_attr(cid)}"/>'
            for cid, at in first_of.items()
            if at == i
        )

    def ends_at(i):
        return "".join(
            f'<w:commentRangeEnd w:id="{escape_xml_attr(cid)}"/>'
            f'<w:r><w:commentReference w:id="{escape_xml_attr(cid)}"/></w:r>'
            for cid, at in last_of.items()
            if at == i
        )

    parts = []

    def emit_range(frm, to):
        i = frm
        while i < to:
            run = runs[i]
            if run.link is not None:
                if not isinstance(run.link, dict) or not isinstance(run.link.get("href"), str) or not run.link["href"]:
                    raise ValueError("hyperlink requires a non-empty href")
                group, group_start, href = [], i, run.link["href"]
                tooltip = run.link.get("tooltip")
                r_id = run.link.get("rId")
                while (
                    i < to
                    and runs[i].link
                    and runs[i].link.get("href") == href
                    and runs[i].link.get("tooltip") == tooltip
                ):
                    r_id = r_id or runs[i].link.get("rId")
                    group.append(runs[i])
                    i += 1
                for j in range(group_start, i):
                    parts.append(starts_at(j))
                tip = tooltip
                tip_attr = f' w:tooltip="{escape_xml_attr(tip)}"' if tip else ""
                if href.startswith("#"):
                    inner = "".join(_run_fragment_xml(r, True) for r in group)
                    parts.append(
                        f'<w:hyperlink w:anchor="{escape_xml_attr(href[1:])}"{tip_attr}>{inner}</w:hyperlink>'
                    )
                else:
                    final = r_id or (allocate(href) if allocate else None)
                    if final:
                        inner = "".join(_run_fragment_xml(r, True) for r in group)
                        parts.append(
                            f'<w:hyperlink r:id="{escape_xml_attr(final)}"{tip_attr}>{inner}</w:hyperlink>'
                        )
                    else:
                        raise ValueError("external hyperlink requires a relationship id or allocator")
                for j in range(group_start, i):
                    parts.append(ends_at(j))
            else:
                parts.append(starts_at(i))
                parts.append(_run_fragment_xml(run, False))
                parts.append(ends_at(i))
                i += 1

    g = 0
    while g < len(runs):
        key = _rev_key(runs[g])
        end = g
        while end < len(runs) and _rev_key(runs[end]) == key:
            end += 1
        if key == "":
            emit_range(g, end)
        else:
            ins, dl = runs[g].ins, runs[g].del_
            if ins:
                parts.append(f"<w:ins{_rev_attrs(ins, state)}>")
            if dl:
                parts.append(f"<w:del{_rev_attrs(dl, state)}>")
            emit_range(g, end)
            if dl:
                parts.append("</w:del>")
            if ins:
                parts.append("</w:ins>")
        g = end
    return "".join(parts)


def inline_runs_xml(runs: list[Run], ctx: dict | None = None) -> str:
    # External hyperlinks require an OPC relationship id.  Silently degrading
    # them to plain text is data loss, so the context-free helper accepts only
    # links that already carry an rId (or internal #anchors).
    missing = [
        r.link.get("href")
        for r in runs
        if r.link
        and not str(r.link.get("href", "")).startswith("#")
        and not r.link.get("rId")
    ]
    if missing:
        raise ValueError("external hyperlink requires link.rId in inline_runs_xml")
    return _runs_xml(runs, None, ctx)


def generate_paragraph_xml(block: GeneratedBlock, ctx: dict | None = None) -> str:
    if block.type not in {"paragraph", "heading", "listItem"}:
        raise ValueError(f"unsupported paragraph block type: {block.type}")
    if ctx is None:
        ctx = {}
    if block.type == "listItem" and block.list is not None and ("numId" not in block.list or block.list["numId"] is None):
        raise ValueError("list item requires numId")
    cross_starts = "".join(
        f'<w:commentRangeStart w:id="{escape_xml_attr(i)}"/>'
        for i in block.comment_starts or []
    )
    cross_ends = "".join(
        f'<w:commentRangeEnd w:id="{escape_xml_attr(i)}"/>'
        f'<w:r><w:commentReference w:id="{escape_xml_attr(i)}"/></w:r>'
        for i in block.comment_ends or []
    )
    content = (
        _bookmarks_xml(block.hidden_bookmarks)
        + _bookmarks_xml(block.bookmarks)
        + cross_starts
        + _runs_xml(block.runs, ctx.get("allocateHyperlinkRel"), ctx)
        + cross_ends
    )
    children = []
    style_id = None
    if block.type == "heading":
        level = min(max(block.level or 1, 1), 9)
        style_id = block.style_id or (ctx.get("headingStyleIds") or {}).get(level)
    elif block.type == "listItem":
        style_id = block.style_id or ctx.get("listParagraphStyleId")
    else:
        style_id = block.style_id
    if style_id:
        children.append(
            ("w:pStyle", f'<w:pStyle w:val="{escape_xml_attr(style_id)}"/>')
        )
    if block.type == "listItem" and block.list:
        ilvl = min(max(int(block.list.get("ilvl", 0)), 0), 8)
        children.append(
            (
                "w:numPr",
                (
                    f'<w:numPr><w:ilvl w:val="{ilvl}"/>'
                    f'<w:numId w:val="{escape_xml_attr(str(block.list["numId"]))}"/></w:numPr>'
                ),
            )
        )
    children.extend(paragraph_format_children(fmt=block.format))
    children.sort(
        key=lambda c: PPR_CHILD_ORDER.index(c[0]) if c[0] in PPR_CHILD_ORDER else 99
    )
    if block.raw_p_pr is not None:
        # Preserve unknown pPr children from the original document while
        # applying the modeled paragraph format. Style/list are replaced only
        # when the generated model explicitly provides them.
        p_pr = merge_p_pr_format(block.raw_p_pr, block.format)
        if not p_pr and (style_id or (block.type == "listItem" and block.list)):
            p_pr = "<w:pPr></w:pPr>"

        def replace_child(raw, tag, replacement):
            if not raw:
                return raw
            m = re.match(r'<w:pPr(?=[\s>])(?:"[^"]*"|\'[^\']*\'|[^"\'>])*>' , raw)
            if not m:
                return raw
            open_tag = m.group(0)
            inner = raw[len(open_tag) : -len("</w:pPr>")]
            parts = split_xml_children(inner)
            parts = [(n, x) for n, x in parts if n != tag]
            if replacement:
                parts.append((tag, replacement))
            parts.sort(
                key=lambda c: (
                    PPR_CHILD_ORDER.index(c[0]) if c[0] in PPR_CHILD_ORDER else 99
                )
            )
            return f"{open_tag}{''.join(x for _, x in parts)}</w:pPr>" if parts else ""

        if style_id:
            p_pr = replace_child(
                p_pr or "<w:pPr></w:pPr>",
                "w:pStyle",
                f'<w:pStyle w:val="{escape_xml_attr(style_id)}"/>',
            )
        if block.type == "listItem" and block.list:
            ilvl = min(max(int(block.list.get("ilvl", 0)), 0), 8)
            num_pr = (
                f'<w:numPr><w:ilvl w:val="{ilvl}"/>'
                f'<w:numId w:val="{escape_xml_attr(str(block.list["numId"]))}"/></w:numPr>'
            )
            p_pr = replace_child(p_pr or "<w:pPr></w:pPr>", "w:numPr", num_pr)
    else:
        p_pr = f"<w:pPr>{''.join(x for _, x in children)}</w:pPr>" if children else ""
    return f"<w:p>{p_pr}{content}</w:p>"


def generate_table_xml(rows: int, cols: int, header_row: bool = False) -> str:
    try:
        rows = int(rows)
        cols = int(cols)
    except (TypeError, ValueError) as exc:
        raise ValueError("table rows/cols must be integers") from exc
    rows = min(max(rows, 1), 50)
    cols = min(max(cols, 1), 20)
    total = 9360
    cw = total // cols

    def border(n):
        return f'<w:{n} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'

    borders = (
        "<w:tblBorders>"
        + "".join(
            border(n) for n in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        + "</w:tblBorders>"
    )
    grid = "<w:tblGrid>" + f'<w:gridCol w:w="{cw}"/>' * cols + "</w:tblGrid>"

    def cell(header):
        shd = (
            f'<w:shd w:val="clear" w:color="auto" w:fill="{TABLE_HEADER_FILL}"/>'
            if header
            else ""
        )
        body = "<w:p><w:r><w:rPr><w:b/></w:rPr></w:r></w:p>" if header else "<w:p/>"
        return (
            f'<w:tc><w:tcPr><w:tcW w:w="{cw}" w:type="dxa"/>{shd}</w:tcPr>{body}</w:tc>'
        )

    def row(header):
        """Serialize a blank row with an optional repeating header marker"""
        row_properties = ""

        if header:
            row_properties = "<w:trPr><w:tblHeader/></w:trPr>"

        return f"<w:tr>{row_properties}{cell(header) * cols}</w:tr>"

    body = (
        (row(True) + row(False) * max(rows - 1, 0)) if header_row else row(False) * rows
    )
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{total}" w:type="dxa"/>{borders}'
        '<w:tblLayout w:type="fixed"/></w:tblPr>' + grid + body + "</w:tbl>"
    )


def table_width_xml(*, tag: str, twips: int) -> str:
    """Serialize a table distance in twentieths of a point"""
    return f'<{tag} w:w="{int(twips)}" w:type="dxa"/>'


def cell_margins_xml(*, tag: str, margins: dict[str, int]) -> str:
    """Serialize explicit cell margins and leave omitted sides inherited"""
    sides = "".join(
        table_width_xml(tag=f"w:{side}", twips=margins[side])
        for side in ("top", "left", "bottom", "right")
        if side in margins
    )
    return f"<{tag}>{sides}</{tag}>"


def generate_table_model_xml(model: dict, *, available_width: int = 9360) -> str:
    """Serialize a table with its cell content and optional repeating header"""
    rows = model.get("rows") or []

    def span_of(cell):
        try:
            return max(1, int(cell.get("colSpan") or 1))
        except (TypeError, ValueError) as exc:
            raise ValueError("table colSpan must be a positive integer") from exc

    col_count = max(
        [1, len(model.get("colWidthsPct") or [])]
        + [sum(span_of(c) for c in row) for row in rows]
    )
    preferred, layout, widths = table_width_properties(model=model, available=available_width, columns=[1] * col_count)
    style_id = model.get("styleId")

    if model.get("style"):
        style_id = f'Report{model["style"].title()}'

    style = ""
    look = ""

    if style_id:
        style = f'<w:tblStyle w:val="{escape_xml_attr(text=style_id)}"/>'

    if style_id or "look" in model:
        look = table_look_xml(look={"header": bool(model.get("headerRows", model.get("header", False))), **model.get("look", {})})

    spec = model.get("borders")

    if spec is None and not style_id:
        spec = {side: {} for side in BORDER_SIDES}

    borders = ""

    if spec:
        borders = border_xml(tag="tblBorders", borders=spec)

    alignment = ""

    if "align" in model:
        alignment = f'<w:jc w:val="{model["align"]}"/>'
    grid = (
        "<w:tblGrid>"
        + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
        + "</w:tblGrid>"
    )
    rows_xml = []
    row_formats = model.get("rowProperties", {})
    header_rows = model.get("headerRows", int(model.get("header", False)))

    if header_rows > len(rows) or any(int(index) >= len(rows) for index in row_formats):
        raise ValueError("table row properties reference a missing row")

    for ri, row in enumerate(rows):
        gc, cells = 0, []
        for cell in row:
            span = span_of(cell)
            width = sum(widths[gc : gc + span])
            gc += span
            normalized_cell = dict(cell)
            normalized_cell["colSpan"] = span
            cells.append(table_cell_xml(cell=normalized_cell, width=width))

        row_properties = ""

        row_spec = {**row_formats.get(str(ri), {})}

        if ri < header_rows:
            row_spec["repeatHeader"] = True

        if row_spec:
            row_properties = f'<w:trPr>{"".join(row_properties_xml(spec=row_spec).values())}</w:trPr>'

        rows_xml.append(f"<w:tr>{row_properties}{''.join(cells)}</w:tr>")

    spacing = ""
    margins = ""

    if model.get("cellSpacing") is not None:
        spacing = table_width_xml(tag="w:tblCellSpacing", twips=model["cellSpacing"])

    if model.get("cellMargins"):
        margins = cell_margins_xml(tag="w:tblCellMar", margins=model["cellMargins"])

    tbl_pr = (
        f'<w:tblPr>{style}{preferred}{alignment}{spacing}{borders}{layout}{margins}{look}</w:tblPr>'
    )
    return f"<w:tbl>{tbl_pr}{grid}{''.join(rows_xml)}</w:tbl>"


_CELL_RUN_KEYS = {
    "text",
    "bold",
    "italic",
    "underline",
    "strike",
    "color",
    "sizeHalfPoints",
    "size_half_points",
    "font",
    "vertAlign",
    "vert_align",
    "math",
}


def _coerce_cell_run(r, context: str) -> Run:
    if isinstance(r, Run):
        return r
    if not isinstance(r, dict):
        raise ValueError(
            f"table cell run must be an object, got {type(r).__name__}: {r!r}{context}"
        )
    unknown = sorted(set(r) - _CELL_RUN_KEYS)
    if unknown:
        raise ValueError(
            f"unsupported key(s) {unknown} in table cell run; "
            f"supported: {sorted(_CELL_RUN_KEYS)}{context}"
        )
    omml = r["math"].get("omml") if isinstance(r.get("math"), dict) else None
    if r.get("math") is not None and (not isinstance(omml, str) or not omml):
        raise ValueError(f"table cell run.math must be {{'omml': str}}{context}")
    return Run(
        text=str(r.get("text", "")),
        bold=bool(r.get("bold", False)),
        italic=bool(r.get("italic", False)),
        underline=bool(r.get("underline", False)),
        strike=bool(r.get("strike", False)),
        color=r.get("color"),
        size_half_points=r.get("sizeHalfPoints", r.get("size_half_points")),
        font=r.get("font"),
        vert_align=r.get("vertAlign", r.get("vert_align")),
        math=r.get("math"),
    )


def _cell_paragraph_xml(entry, cell: dict) -> str:
    """Write a cell paragraph with its cell defaults and paragraph overrides"""
    align = cell.get("align")

    if align not in (None, "left", "center", "right", "justify", "both"):
        raise ValueError("table cell align must be left, center, right, or justify")

    values = {"align": align, **(cell.get("format") or {})}

    if isinstance(entry, dict) and entry.get("format"):
        override = entry["format"]

        if "lineSpacing" in override and "lineRawTwips" not in override:
            values.pop("lineRawTwips", None)
            values.pop("lineRule", None)

        values.update(override)

    if isinstance(entry, str):
        runs = (
            []
            if entry == ""
            else [
                Run(text=entry, bold=bool(cell.get("bold")), color=cell.get("color"))
            ]
        )
    elif isinstance(entry, dict) and entry.get("runs") is not None:
        entry_runs = entry["runs"]
        if not isinstance(entry_runs, list):
            raise ValueError(
                f"table cell paragraph.runs must be an array, "
                f"got {type(entry_runs).__name__}: {entry_runs!r}"
            )
        runs = [_coerce_cell_run(r, " in cell paragraph.runs") for r in entry_runs]
    elif isinstance(entry, dict) and "text" in entry:
        runs = [
            Run(
                text=str(entry["text"]),
                bold=bool(entry.get("bold", cell.get("bold"))),
                color=entry.get("color", cell.get("color")),
            )
        ]
    else:
        raise ValueError(
            "table cell paragraph must be a string or {'text': str} or "
            f"{{'runs': [run, ...]}}; got {entry!r}"
        )

    return generate_paragraph_xml(
        block=GeneratedBlock(type="paragraph", runs=runs, format=paragraph_format_from_json(values=values)),
    )


def table_cell_paragraphs_xml(*, cell: dict, paragraphs: list) -> str:
    """Write the editable paragraphs of a cell, including an empty paragraph if needed"""
    return "".join(_cell_paragraph_xml(entry=paragraph, cell=cell) for paragraph in paragraphs or [""])


def table_cell_xml(cell: dict, width: int) -> str:
    """Write a cell with local properties followed by its paragraphs"""
    tc_pr = [f'<w:tcW w:w="{width}" w:type="dxa"/>']
    if cell.get("colSpan") and cell["colSpan"] > 1:
        tc_pr.append(f'<w:gridSpan w:val="{cell["colSpan"]}"/>')
    if cell.get("vMerge") == "restart":
        tc_pr.append('<w:vMerge w:val="restart"/>')
    elif cell.get("vMerge") == "continue":
        tc_pr.append("<w:vMerge/>")
    if cell.get("borders"):
        tc_pr.append(border_xml(tag="tcBorders", borders=cell["borders"]))

    if "fill" in cell:
        tc_pr.append(shading_xml(color=cell["fill"]))

    if cell.get("margins"):
        tc_pr.append(cell_margins_xml(tag="w:tcMar", margins=cell["margins"]))

    if cell.get("vAlign") not in (None, "top", "center", "bottom"):
        raise ValueError("table cell vAlign must be top, center, or bottom")
    if cell.get("vAlign"):
        tc_pr.append(f'<w:vAlign w:val="{escape_xml_attr(cell["vAlign"])}"/>')
    if "paras" in cell:
        paras = cell["paras"]
    elif "text" in cell:
        if not isinstance(cell["text"], str):
            raise ValueError("table cell text must be a string")
        paras = [cell["text"]]
    elif cell.get("vMerge") == "continue":
        paras = [""]
    else:
        keys = ", ".join(sorted(cell)) or "empty object"
        raise ValueError(
            "table cell requires 'paras' or 'text'; got keys: "
            f"({keys}). Paragraph entries may be strings or objects: "
            '{"text": str} or {"runs": [run, ...]} with run.math={"omml": str}. '
            'A bare {"runs": [...]} cell is rejected instead of rendering empty'
        )
    if not isinstance(paras, list):
        raise ValueError(
            f"table cell 'paras' must be an array, got {type(paras).__name__}: {paras!r}"
        )

    content = table_cell_paragraphs_xml(cell=cell, paragraphs=paras)
    return f"<w:tc><w:tcPr>{''.join(tc_pr)}</w:tcPr>{content}</w:tc>"


_WRAP_RE = re.compile(
    r"<wp:wrapNone\s*/>|<wp:wrapSquare[^>]*\/>|<wp:wrapSquare[\s\S]*?</wp:wrapSquare>|"
    r"<wp:wrapTight[\s\S]*?</wp:wrapTight>|<wp:wrapThrough[\s\S]*?</wp:wrapThrough>|"
    r"<wp:wrapTopAndBottom\s*/>|<wp:wrapTopAndBottom[\s\S]*?</wp:wrapTopAndBottom>"
)


def apply_image_wrap(xml: str, wrap, pos_offset=None, margin_align=None) -> str:
    drawings = list(re.finditer(r'<wp:(anchor|inline)(?=[\s>])[^>]*>[\s\S]*?</wp:\1>', xml))
    if len(drawings) > 1:
        pieces = []
        cursor = 0
        for drawing in drawings:
            pieces.append(xml[cursor:drawing.start()])
            pieces.append(apply_image_wrap(xml=drawing.group(0), wrap=wrap, pos_offset=pos_offset, margin_align=margin_align))
            cursor = drawing.end()
        pieces.append(xml[cursor:])
        return "".join(pieces)
    has_anchor = bool(re.search(r"<wp:anchor[\s>]", xml))
    existing = _WRAP_RE.search(xml)
    existing_wrap = existing.group(0) if existing else None
    out = re.sub(r"<wp:simplePos[^>]*/>", "", xml)
    out = re.sub(r"<wp:positionH[\s\S]*?</wp:positionH>", "", out)
    out = re.sub(r"<wp:positionV[\s\S]*?</wp:positionV>", "", out)
    out = _WRAP_RE.sub("", out)
    if not wrap:
        if not has_anchor:
            return xml
        out = re.sub(
            r"<wp:anchor[^>]*>",
            '<wp:inline distT="0" distB="0" distL="0" distR="0">',
            out,
            count=1,
        )
        return out.replace("</wp:anchor>", "</wp:inline>", 1)
    behind = "1" if wrap == "behind" else "0"
    is_side = wrap in (
        "square-left",
        "square-right",
        "tight-left",
        "tight-right",
        "through-left",
        "through-right",
    )
    if pos_offset is not None:
        position = (
            '<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="column"><wp:posOffset>{round(pos_offset["x"])}</wp:posOffset></wp:positionH>'
            f'<wp:positionV relativeFrom="paragraph"><wp:posOffset>{round(pos_offset["y"])}</wp:posOffset></wp:positionV>'
        )
    elif margin_align is not None:
        position = (
            '<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="margin"><wp:align>{escape_xml_text(margin_align["h"])}</wp:align></wp:positionH>'
            f'<wp:positionV relativeFrom="margin"><wp:align>{escape_xml_text(margin_align["v"])}</wp:align></wp:positionV>'
        )
    else:
        h_align = (
            "right"
            if wrap.endswith("-right")
            else ("center" if wrap == "topBottom" else "left")
        )
        position = (
            '<wp:simplePos x="0" y="0"/>'
            f'<wp:positionH relativeFrom="column"><wp:align>{h_align}</wp:align></wp:positionH>'
            '<wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        )
    keep_kind = (
        "wp:wrapTight"
        if wrap.startswith("tight-")
        else ("wp:wrapThrough" if wrap.startswith("through-") else None)
    )
    if keep_kind and existing_wrap and existing_wrap.startswith("<" + keep_kind):
        wrap_el = existing_wrap
    elif is_side:
        wrap_el = '<wp:wrapSquare wrapText="bothSides"/>'
    elif wrap == "topBottom":
        wrap_el = "<wp:wrapTopAndBottom/>"
    else:
        wrap_el = "<wp:wrapNone/>"
    anchor_open = (
        '<wp:anchor distT="0" distB="0" distL="114300" distR="114300" simplePos="0"'
        f' relativeHeight="251658240" behindDoc="{behind}" locked="0" layoutInCell="1" allowOverlap="1">'
    )
    if has_anchor:
        out = re.sub(r"<wp:anchor[^>]*>", anchor_open, out, count=1)
    else:
        out = re.sub(r"<wp:inline[^>]*>", anchor_open, out, count=1).replace(
            "</wp:inline>", "</wp:anchor>", 1
        )
    out = re.sub(r"(<wp:anchor[^>]*>)", r"\1" + position, out, count=1)
    if "<wp:docPr" in out:
        return out.replace("<wp:docPr", wrap_el + "<wp:docPr", 1)
    return re.sub(r"(<a:graphic[\s>])", lambda m: wrap_el + m.group(0), out, count=1)


def generate_toc_field_xml(entries: list[dict]) -> list[str]:
    """Build an updateable Word TOC with optional cached entries"""
    normalized = []
    for entry in entries:
        try:
            level = min(max(int(entry["level"]), 1), 9)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("TOC entry level must be an integer from 1 to 9") from exc
        normalized.append({**entry, "level": level, "text": str(entry.get("text", ""))})
    entries = normalized
    max_level = max((e["level"] for e in entries), default=9)

    def p_pr(level):
        return (
            f'<w:pPr><w:pStyle w:val="TOC{level}"/>'
            '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9350"/></w:tabs>'
            "<w:rPr><w:noProof/></w:rPr></w:pPr>"
        )

    def entry_runs(text, page_no=None):
        x = (
            f'<w:r><w:rPr><w:noProof/></w:rPr><w:t xml:space="preserve">{escape_xml_text(text)}</w:t></w:r>'
            "<w:r><w:rPr><w:noProof/></w:rPr><w:tab/></w:r>"
        )
        if page_no is not None:
            x += f"<w:r><w:rPr><w:noProof/></w:rPr><w:t>{escape_xml_text(page_no)}</w:t></w:r>"
        return x

    begin = (
        '<w:r><w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r>'
        f'<w:r><w:instrText xml:space="preserve"> TOC \\o "1-{max_level}" \\h \\z \\u </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
    )
    end = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'

    if not entries:
        return [f"<w:p>{begin}{end}</w:p>"]

    out = []
    for i, e in enumerate(entries):
        first = begin if i == 0 else ""
        last = end if i == len(entries) - 1 else ""
        out.append(
            f"<w:p>{p_pr(e['level'])}{first}{entry_runs(e['text'], e.get('pageNo'))}{last}</w:p>"
        )
    return out


def generate_caption_xml(label: str, number: int, text: str, *, keep_next: bool = False, formatting: Run | None = None) -> str:
    """Build a numbered caption with optional attachment to the following block"""
    try:
        number = int(number)
    except (TypeError, ValueError) as exc:
        raise ValueError("caption number must be an integer") from exc
    label = str(label)
    if not re.fullmatch(r"[^\W\d][\w]*", label, flags=re.UNICODE):
        raise ValueError("caption label must be a single SEQ identifier")
    text = str(text or "").strip()
    r_pr = ""

    if formatting is not None:
        properties = "".join(xml for _, xml in _model_rpr_children(run=formatting, inside_link=False))

        if properties:
            r_pr = f"<w:rPr>{properties}</w:rPr>"

    def run(inner):
        """Wrap caption content with shared character formatting"""
        return f"<w:r>{r_pr}{inner}</w:r>"

    suffix = ""

    if text:
        if text[0] not in ".,:;!?":
            text = f". {text}"

        suffix = run(f'<w:t xml:space="preserve">{escape_xml_text(text)}</w:t>')

    keep_next_xml = ""

    if keep_next:
        keep_next_xml = "<w:keepNext/>"

    return (
        f'<w:p><w:pPr>{keep_next_xml}<w:spacing w:before="80" w:after="200"/><w:jc w:val="center"/></w:pPr>'
        + run(f'<w:t xml:space="preserve">{escape_xml_text(label)} </w:t>')
        + run('<w:fldChar w:fldCharType="begin" w:dirty="true"/>')
        + run(
            f'<w:instrText xml:space="preserve"> SEQ {escape_xml_text(label)} \\* ARABIC </w:instrText>'
        )
        + run('<w:fldChar w:fldCharType="separate"/>')
        + run(f"<w:t>{number}</w:t>")
        + run('<w:fldChar w:fldCharType="end"/>')
        + suffix
        + "</w:p>"
    )


def build_textbox_paragraph_xml(
    width_emu=1800000, height_emu=1080000, id_=1, fill_hex="FFFFFF", border_hex="000000"
) -> str:
    try:
        width_emu, height_emu, id_ = int(width_emu), int(height_emu), int(id_)
    except (TypeError, ValueError) as exc:
        raise ValueError("textbox width/height/id must be integers") from exc
    if width_emu <= 0 or height_emu <= 0 or id_ < 0:
        raise ValueError("textbox width/height must be positive and id non-negative")
    fill_hex, border_hex = str(fill_hex).upper(), str(border_hex).upper()
    if not re.fullmatch(r"[0-9A-F]{6}", fill_hex) or not re.fullmatch(
        r"[0-9A-F]{6}", border_hex
    ):
        raise ValueError("textbox fill/border colors must be 6-digit RGB hex values")
    sp_pr = (
        f'<wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width_emu}" cy="{height_emu}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
        f'<a:ln><a:solidFill><a:srgbClr val="{border_hex}"/></a:solidFill></a:ln></wps:spPr>'
    )
    wsp = (
        '<wps:wsp xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:cNvSpPr txBox="1"/>'
        + sp_pr
        + '<wps:txbx><w:txbxContent><w:p><w:r><w:t xml:space="preserve"> </w:t></w:r></w:p></w:txbxContent></wps:txbx>'
        "<wps:bodyPr/></wps:wsp>"
    )
    graphic = (
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">{wsp}</a:graphicData></a:graphic>'
    )
    anchor = (
        '<wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="251658240" '
        'behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        '<wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="column"><wp:align>center</wp:align></wp:positionH>'
        '<wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{width_emu}" cy="{height_emu}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapSquare wrapText="bothSides"/>'
        f'<wp:docPr id="{id_}" name="TextBox {id_}"/>' + graphic + "</wp:anchor>"
    )
    choice = f'<mc:Choice Requires="wps"><w:drawing>{anchor}</w:drawing></mc:Choice>'
    vml = (
        f'<v:rect xmlns:v="urn:schemas-microsoft-com:vml" style="position:absolute;'
        f'width:{width_emu / EMU_PER_PT}pt;height:{height_emu / EMU_PER_PT}pt" filled="t" stroked="t">'
        '<v:textbox><w:txbxContent><w:p><w:r><w:t xml:space="preserve"> </w:t></w:r></w:p></w:txbxContent></v:textbox></v:rect>'
    )
    fallback = f"<mc:Fallback><w:pict>{vml}</w:pict></mc:Fallback>"
    mc_ns = (
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    )
    return f"<w:p><w:r><mc:AlternateContent {mc_ns}>{choice}{fallback}</mc:AlternateContent></w:r></w:p>"


WORDART_PRESETS = [
    {
        "id": "wordArt-1",
        "label": "Fill - accent color",
        "colorHex": "4472C4",
        "borderHex": "2F5496",
        "noFill": False,
    },
    {
        "id": "wordArt-2",
        "label": "Gradient - blue violet",
        "colorHex": "7B2FBE",
        "borderHex": "4472C4",
        "noFill": False,
    },
    {
        "id": "wordArt-3",
        "label": "Outline - no fill",
        "colorHex": "4472C4",
        "borderHex": "4472C4",
        "noFill": True,
    },
    {
        "id": "wordArt-4",
        "label": "Shadow - dark",
        "colorHex": "1F3864",
        "borderHex": "1F3864",
        "noFill": False,
    },
    {
        "id": "wordArt-5",
        "label": "Glow - orange",
        "colorHex": "ED7D31",
        "borderHex": "C55A11",
        "noFill": False,
    },
    {
        "id": "wordArt-6",
        "label": "Fill - dark red",
        "colorHex": "C00000",
        "borderHex": "9B0000",
        "noFill": False,
    },
]


def build_word_art_paragraph_xml(
    text="WordArt", word_art_id=None, width_emu=2700000, height_emu=720000, id_=1
) -> str:
    try:
        width_emu, height_emu, id_ = int(width_emu), int(height_emu), int(id_)
    except (TypeError, ValueError) as exc:
        raise ValueError("WordArt width/height/id must be integers") from exc
    if width_emu <= 0 or height_emu <= 0 or id_ < 0:
        raise ValueError("WordArt width/height must be positive and id non-negative")
    text = str(text)
    if word_art_id is None:
        word_art_id = WORDART_PRESETS[0]["id"]
    preset = next((p for p in WORDART_PRESETS if p["id"] == word_art_id), None)
    if preset is None:
        raise ValueError("unknown WordArt preset")
    fill = f'<a:solidFill><a:srgbClr val="{preset["colorHex"]}"/></a:solidFill>'
    if preset["noFill"]:
        fill = '<a:noFill/>'
    outline = f'<a:ln><a:solidFill><a:srgbClr val="{preset["borderHex"]}"/></a:solidFill></a:ln>'
    r_pr = (
        f'<w:rPr><w:b/><w:color w:val="{preset["colorHex"]}"/>'
        '<w:sz w:val="72"/><w:szCs w:val="72"/></w:rPr>'
    )
    text_run = (
        f'<w:r>{r_pr}<w:t xml:space="preserve">{escape_xml_text(text)}</w:t></w:r>'
    )
    txbx = f'<w:txbxContent><w:p><w:pPr><w:jc w:val="center"/></w:pPr>{text_run}</w:p></w:txbxContent>'
    wsp = (
        '<wps:wsp xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:cNvSpPr txBox="1"/>'
        f'<wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width_emu}" cy="{height_emu}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'{fill}{outline}</wps:spPr>'
        f"<wps:txbx>{txbx}</wps:txbx><wps:bodyPr/></wps:wsp>"
    )
    graphic = (
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">{wsp}</a:graphicData></a:graphic>'
    )
    anchor = (
        '<wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="251658240" '
        'behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="column"><wp:align>center</wp:align></wp:positionH>'
        '<wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{width_emu}" cy="{height_emu}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:wrapSquare wrapText="bothSides"/><wp:docPr id="{id_}" name="WordArt {id_}"/>'
        + graphic
        + "</wp:anchor>"
    )
    choice = f'<mc:Choice Requires="wps"><w:drawing>{anchor}</w:drawing></mc:Choice>'
    vml = (
        f'<v:rect xmlns:v="urn:schemas-microsoft-com:vml" style="position:absolute;'
        f'width:{width_emu / EMU_PER_PT}pt;height:{height_emu / EMU_PER_PT}pt" filled="f" stroked="f">'
        f"<v:textbox>{txbx}</v:textbox></v:rect>"
    )
    fallback = f"<mc:Fallback><w:pict>{vml}</w:pict></mc:Fallback>"
    mc_ns = (
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    )
    return f"<w:p><w:r><mc:AlternateContent {mc_ns}>{choice}{fallback}</mc:AlternateContent></w:r></w:p>"
