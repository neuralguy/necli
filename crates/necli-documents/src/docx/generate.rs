//! Model-based OOXML emission. Preserve the original lexical representation of
//! unmodelled attributes and children during a formatting-only edit.
use super::{
    models::{normalize_note_ref, GeneratedBlock, ParaFormat, Run},
    xml_utils::{escape_xml_attr as attr, escape_xml_text as esc, root},
};
use crate::core::{json_parser::parse_decimal_integer, model_mapper::value_text};
use serde_json::Value;
type Children = Vec<(String, String)>;
fn prop(name: &str, value: &str) -> Result<String, String> {
    Ok(format!(r#"<w:{name} w:val="{}"/>"#, attr(value)?))
}
pub fn split_xml_children(xml: &str) -> Result<Children, String> {
    let full = format!("<root>{xml}</root>");
    let wrapper = root(&full)?;
    let mut out = vec![];
    let mut pos = wrapper.open_end;
    for n in wrapper.tags() {
        if n.start > pos {
            out.push((String::new(), full[pos..n.start].to_owned()));
        }
        out.push((n.name.clone(), n.raw(&full).to_owned()));
        pos = n.end;
    }
    let end = wrapper.open_end + xml.len();
    if end > pos {
        out.push((String::new(), full[pos..end].to_owned()))
    }
    Ok(out)
}
pub fn paragraph_format_children(fmt: Option<&ParaFormat>) -> Result<Children, String> {
    let Some(f) = fmt else { return Ok(vec![]) };
    let mut out = vec![];
    let mut add = |name: &str, xml: String| out.push((format!("w:{name}"), xml));
    for (name, on) in [
        ("keepNext", f.keep_next),
        ("keepLines", f.keep_lines),
        ("pageBreakBefore", f.page_break_before),
        ("bidi", f.bidi),
        ("contextualSpacing", f.contextual_spacing),
    ] {
        if on {
            add(name, format!("<w:{name}/>"))
        }
    }
    if let Some(on) = f.widow_control {
        add(
            "widowControl",
            if on {
                "<w:widowControl/>".into()
            } else {
                prop("widowControl", "0")?
            },
        )
    }
    if let Some(b) = &f.borders {
        let lines = [('t', "top"), ('l', "left"), ('b', "bottom"), ('r', "right")]
            .into_iter()
            .filter(|(k, _)| b.contains(*k))
            .map(|(_, n)| format!(r#"<w:{n} w:val="single" w:sz="4" w:space="1" w:color="auto"/>"#))
            .collect::<String>();
        if !lines.is_empty() {
            add("pBdr", format!("<w:pBdr>{lines}</w:pBdr>"))
        }
    }
    if let Some(color) = &f.shading_fill {
        add(
            "shd",
            format!(
                r#"<w:shd w:val="clear" w:color="auto" w:fill="{}"/>"#,
                attr(color)?
            ),
        )
    }
    let mut space = String::new();
    for (key, n) in [("before", f.space_before), ("after", f.space_after)] {
        if let Some(n) = n {
            space += &format!(r#" w:{key}="{n}""#)
        }
    }
    if let Some(n) = f.line_raw_twips {
        space += &format!(r#" w:line="{n}""#);
        if let Some(rule) = &f.line_rule {
            if !matches!(rule.as_str(), "auto" | "exact" | "atLeast") {
                return Err("invalid paragraph line spacing rule".into());
            }
            space += &format!(r#" w:lineRule="{rule}""#)
        }
    } else if let Some(line) = f.line_spacing.filter(|n| *n > 0.) {
        space += &format!(
            r#" w:line="{}" w:lineRule="auto""#,
            (line * 240.).round_ties_even() as i64
        )
    }
    if !space.is_empty() {
        add("spacing", format!("<w:spacing{space}/>"))
    }
    let mut ind = String::new();
    for (key, n) in [("left", f.indent_left), ("right", f.indent_right)] {
        if let Some(n) = n {
            ind += &format!(r#" w:{key}="{n}""#)
        }
    }
    if let Some(n) = f.indent_first_line {
        ind += &format!(
            r#" w:{}="{}""#,
            if n < 0 { "hanging" } else { "firstLine" },
            n.unsigned_abs()
        )
    }
    if !ind.is_empty() {
        add("ind", format!("<w:ind{ind}/>"))
    }
    if let Some(s) = f.align.as_deref() {
        let val = match s {
            "justify" => "both",
            "left" if f.bidi => "right",
            "right" if f.bidi => "left",
            _ => s,
        };
        add("jc", prop("jc", val)?)
    }
    if let Some(tabs) = f.tab_stops.as_ref().filter(|t| !t.is_empty()) {
        let mut x = String::new();
        for t in tabs {
            let pos = t
                .get("pos")
                .and_then(Value::as_i64)
                .ok_or("invalid tab stop")?;
            let val = t
                .get("val")
                .and_then(Value::as_str)
                .ok_or("invalid tab stop")?;
            x += &format!(r#"<w:tab w:val="{}" w:pos="{pos}""#, attr(val)?);
            if let Some(s) = t
                .get("leader")
                .and_then(Value::as_str)
                .filter(|s| *s != "none")
            {
                x += &format!(r#" w:leader="{}""#, attr(s)?)
            }
            x += "/>";
        }
        add("tabs", format!("<w:tabs>{x}</w:tabs>"))
    }
    if let Some(cap) = &f.drop_cap {
        add(
            "framePr",
            format!(
                r#"<w:framePr w:dropCap="{}" w:lines="{}" w:wrap="around" w:vAnchor="text" w:hAnchor="text"/>"#,
                attr(
                    cap.get("type")
                        .and_then(Value::as_str)
                        .ok_or("invalid drop cap")?
                )?,
                cap.get("lines")
                    .and_then(Value::as_i64)
                    .ok_or("invalid drop cap")?
            ),
        )
    }
    Ok(out)
}
fn merge(
    tag: &str,
    raw: &str,
    new: Children,
    order: &[&str],
    managed: &[&str],
) -> Result<String, String> {
    let mut start = format!("<{tag}>");
    let mut children = vec![];
    if !raw.is_empty() {
        let node = root(raw)?;
        if node.name == tag && !raw[..node.open_end].ends_with("/>") {
            start = raw[..node.open_end].to_owned();
            let end = raw.rfind("</").ok_or("invalid property node")?;
            children = split_xml_children(&raw[node.open_end..end])?;
        }
    }
    let mut changed = false;
    children.retain(|(n, x)| {
        if managed.contains(&n.as_str()) && !new.iter().any(|(k, _)| n == k) {
            if let Ok(node) = root(x) {
                if n == "w:jc"
                    && !node
                        .attr("w:val")
                        .is_some_and(|s| matches!(s, "both" | "left" | "right" | "center"))
                {
                    return true;
                }
                if n == "w:spacing"
                    && ["w:before", "w:after"]
                        .iter()
                        .any(|k| node.num(k).is_some_and(|v| v < 0))
                {
                    return true;
                }

                if !matches!(n.as_str(), "w:outlineLvl" | "w:pStyle")
                    && node
                        .attr("w:val")
                        .is_some_and(|s| matches!(s, "0" | "off" | "none" | "false"))
                {
                    return true;
                }
            }
            changed = true;
            return false;
        }
        true
    });
    for (n, x) in new {
        if let Some((_, raw)) = children.iter_mut().find(|(k, _)| *k == n) {
            let orig = root(raw)?;
            let fresh = root(&x)?;
            if matches!(n.as_str(), "w:spacing" | "w:ind") {
                let mut merged = raw.clone();
                for (key, conflicts) in [
                    (
                        "w:firstLine",
                        &["w:hanging", "w:hangingChars", "w:firstLineChars"][..],
                    ),
                    (
                        "w:hanging",
                        &["w:firstLine", "w:firstLineChars", "w:hangingChars"][..],
                    ),
                    ("w:before", &["w:beforeLines", "w:beforeAutospacing"][..]),
                    ("w:after", &["w:afterLines", "w:afterAutospacing"][..]),
                    ("w:left", &["w:start", "w:startChars", "w:leftChars"][..]),
                    ("w:right", &["w:end", "w:endChars", "w:rightChars"][..]),
                ] {
                    if fresh.attr(key).is_some() {
                        for conflict in conflicts.iter().filter(|k| orig.attr(k).is_some()) {
                            merged = super::patch::edit_attr(&merged, conflict, None)?;
                        }
                    }
                }
                for (name, value) in &fresh.attrs {
                    if orig.attr(name) != Some(value.as_str()) {
                        merged = super::patch::edit_attr(&merged, name, Some(value))?;
                    }
                }
                changed |= *raw != merged;
                *raw = merged;
                continue;
            }
            if fresh
                .attrs
                .iter()
                .all(|(k, v)| orig.attr(k) == Some(v.as_str()))
                && (fresh.children.is_empty() || *raw == x)
                && !(fresh.attrs.is_empty()
                    && orig
                        .attr("w:val")
                        .is_some_and(|s| matches!(s, "0" | "off" | "false" | "none")))
            {
                continue;
            }
            *raw = x;
        } else {
            children.push((n, x))
        }
        changed = true;
    }
    if !changed && !raw.is_empty() {
        return Ok(raw.to_owned());
    }
    if children.is_empty() {
        return Ok(String::new());
    }
    children.sort_by_key(|(n, _)| order.iter().position(|k| *k == n).unwrap_or(99));
    Ok(format!(
        "{start}{}</{tag}>",
        children.into_iter().map(|(_, x)| x).collect::<String>()
    ))
}
pub fn merge_p_pr_format(raw: &str, fmt: Option<&ParaFormat>) -> Result<String, String> {
    if fmt.is_none() {
        return Ok(raw.to_owned());
    }
    let managed = [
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
    ];
    merge(
        "w:pPr",
        raw,
        paragraph_format_children(fmt)?,
        PPR_CHILD_ORDER,
        &managed,
    )
}
fn model_rpr_children(r: &Run, link: bool) -> Result<Children, String> {
    let mut out = vec![];
    let mut push = |s: &str, x: String| out.push((format!("w:{s}"), x));
    if let Some(v) = if link {
        Some("Hyperlink")
    } else {
        r.style_id.as_deref()
    } {
        push("rStyle", prop("rStyle", v)?)
    }
    if let Some(font) = &r.font {
        let f = attr(font)?;
        push(
            "rFonts",
            format!(r#"<w:rFonts w:ascii="{f}" w:eastAsia="{f}" w:hAnsi="{f}" w:cs="{f}"/>"#),
        )
    }
    for (n, on) in [
        ("b", r.bold),
        ("i", r.italic),
        ("strike", r.strike),
        ("vanish", r.hidden),
    ] {
        if on {
            push(n, format!("<w:{n}/>"))
        }
    }
    if let Some(c) = &r.color {
        push("color", prop("color", c)?)
    }
    if let Some(n) = r.char_spacing_twips {
        push("spacing", prop("spacing", &n.to_string())?)
    }
    if let Some(n) = r.char_scale_pct {
        push("w", prop("w", &n.clamp(1, 600).to_string())?)
    }
    if let Some(n) = r.size_half_points {
        if n <= 0 {
            return Err("run size_half_points must be a positive integer".into());
        }
        for key in ["sz", "szCs"] {
            push(key, prop(key, &n.to_string())?)
        }
    }
    if let Some(s) = &r.highlight {
        push("highlight", prop("highlight", s)?)
    }
    if r.underline {
        push("u", prop("u", "single")?)
    }
    if let Some(v) = r
        .vert_align
        .as_deref()
        .filter(|s| matches!(*s, "superscript" | "subscript"))
    {
        push("vertAlign", prop("vertAlign", v)?)
    }
    if let Some(s) = &r.em {
        push("em", prop("em", s)?)
    }
    Ok(out)
}
pub fn merge_r_pr_model(raw: &str, r: &Run, link: bool) -> Result<String, String> {
    merge(
        "w:rPr",
        raw,
        model_rpr_children(r, link)?,
        RPR_CHILD_ORDER,
        &[
            "w:rStyle",
            "w:rFonts",
            "w:b",
            "w:i",
            "w:strike",
            "w:color",
            "w:spacing",
            "w:w",
            "w:sz",
            "w:szCs",
            "w:highlight",
            "w:u",
            "w:vertAlign",
            "w:em",
        ],
    )
}
fn bookmarks_xml(names: Option<&Vec<String>>) -> Result<String, String> {
    let mut out = String::new();
    for n in names.into_iter().flatten() {
        let id = n
            .chars()
            .fold(0i32, |h, c| h.wrapping_mul(31).wrapping_add(c as i32))
            .unsigned_abs()
            % 0x7fff_ffff;
        out += &format!(
            r#"<w:bookmarkStart w:id="{id}" w:name="{}"/><w:bookmarkEnd w:id="{id}"/>"#,
            attr(n)?
        )
    }
    Ok(out)
}
fn generate_run_xml(r: &Run, link: bool) -> Result<String, String> {
    let pr = merge_r_pr_model(r.raw_r_pr.as_deref().unwrap_or(""), r, link)?;
    let tag = if r.del_.is_some() { "w:delText" } else { "w:t" };
    let mut out = format!("<w:r>{pr}");
    let mut pos = 0;
    for (i, c) in r
        .text
        .char_indices()
        .chain(std::iter::once((r.text.len(), '\0')))
    {
        if !matches!(c, '\t' | '\n' | '\u{c}' | '\0') {
            continue;
        }
        if i > pos {
            out += &format!(
                r#"<{tag} xml:space="preserve">{}</{tag}>"#,
                esc(&r.text[pos..i])?
            )
        }
        out += match c {
            '\t' => "<w:tab/>",
            '\n' => "<w:br/>",
            '\u{c}' => r#"<w:br w:type="page"/>"#,
            '\0' if i != r.text.len() => return Err("invalid XML character".into()),
            _ => "",
        };
        pos = i + 1;
    }
    Ok(out + "</w:r>")
}
fn run_fragment_xml(r: &Run, link: bool) -> Result<String, String> {
    if let Some(m) = &r.math {
        return Ok(m
            .get("omml")
            .and_then(Value::as_str)
            .ok_or("missing omml")?
            .to_owned());
    }
    if let Some(rb) = &r.ruby {
        return Ok(format!(
            "<w:r>{}</w:r>",
            rb.get("xml")
                .and_then(Value::as_str)
                .ok_or("missing ruby xml")?
        ));
    }
    if let Some(note) = normalize_note_ref(&serde_json::json!(r.note_ref))? {
        return Ok(format!(
            r#"<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:{}Reference w:id="{}"/></w:r>"#,
            note["kind"].as_str().unwrap(),
            attr(note["id"].as_str().unwrap())?
        ));
    }
    let start =
        r#"<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> "#;
    let end = r#"<w:r><w:fldChar w:fldCharType="end"/></w:r>"#;
    let mut x = String::new();
    if let Some(instr) = r
        .ref_field
        .as_ref()
        .map(|s| format!(r#"REF {} \h"#, s.replace('"', "")))
        .or_else(|| r.instr_field.clone())
    {
        return Ok(format!(
            r#"{start}{} </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>{}{end}"#,
            esc(&instr)?,
            generate_run_xml(r, link)?
        ));
    }
    if !r.text.is_empty() {
        x = generate_run_xml(r, link)?
    }
    if let Some(term) = &r.xe_term {
        x += &format!(
            r#"{start}XE "{}" </w:instrText></w:r>{end}"#,
            esc(&term.replace('"', ""))?
        )
    }
    Ok(x)
}

#[derive(Clone, Debug, Default)]
pub struct RevisionContext {
    ids: std::collections::BTreeSet<u64>,
    reserved: std::collections::BTreeSet<u64>,
    sequence: Option<u64>,
}
/// Stable serialized key matching the source run's insertion/deletion identity.
pub fn _rev_key(run: &Run) -> String {
    use std::fmt::Write;
    let ins = run.ins.as_ref();
    let del = run.del_.as_ref();
    if ins.is_none() && del.is_none() {
        return String::new();
    }
    let values = serde_json::json!([
        ins.map(|r| &r.author),
        ins.and_then(|r| r.date.as_ref()),
        ins.and_then(|r| r.id.as_ref()),
        del.map(|r| &r.author),
        del.and_then(|r| r.date.as_ref()),
        del.and_then(|r| r.id.as_ref()),
    ]);
    let text = crate::core::model_mapper::json_dumps(&values, false);
    let mut result = String::with_capacity(text.len());
    for ch in text.chars() {
        if (' '..='~').contains(&ch) {
            result.push(ch);
        } else {
            for unit in ch.encode_utf16(&mut [0; 2]) {
                let _ = write!(&mut result, "\\u{unit:04x}");
            }
        }
    }
    result
}

pub fn revision_id(id: &str) -> Result<u64, String> {
    if id.is_empty() || !id.bytes().all(|c| c.is_ascii_digit()) {
        return Err("revision id must be a non-negative integer".into());
    }
    id.parse()
        .map_err(|_| "revision id must be a non-negative integer".into())
}
impl RevisionContext {
    pub fn reserve(&mut self, raw: &str) -> Result<(), String> {
        self.reserved.insert(revision_id(raw)?);
        Ok(())
    }
    pub fn allocate_revision_id(&mut self, requested: Option<&str>) -> Result<String, String> {
        if let Some(id) = requested {
            if self.ids.insert(revision_id(id)?) {
                return Ok(id.to_owned());
            }
        }
        let mut seq = self.sequence.unwrap_or(9001);
        while self.ids.contains(&seq) || self.reserved.contains(&seq) {
            seq = seq.checked_add(1).ok_or("revision id overflow")?
        }
        self.ids.insert(seq);
        self.sequence = seq.checked_add(1);
        Ok(seq.to_string())
    }
}
pub fn inline_runs_xml(runs: &[Run]) -> Result<String, String> {
    if runs.iter().filter_map(|r| r.link.as_ref()).any(|link| {
        !link.is_empty()
            && !link
                .get("href")
                .and_then(Value::as_str)
                .is_some_and(|s| s.starts_with('#'))
            && !link
                .get("rId")
                .is_some_and(crate::core::model_mapper::truthy)
    }) {
        return Err("external hyperlink requires link.rId in inline_runs_xml".into());
    }
    inline_runs_xml_with_context(runs, &mut RevisionContext::default())
}
pub fn inline_runs_xml_with_context(
    runs: &[Run],
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    // Comment ranges span formatting, hyperlink and revision boundaries. Keep
    // the insertion order of first appearances.
    let mut ranges = indexmap::IndexMap::<&str, (usize, usize)>::new();
    for (i, run) in runs.iter().enumerate() {
        for r in [run.ins.as_ref(), run.del_.as_ref()].into_iter().flatten() {
            if let Some(id) = &r.id {
                ctx.reserve(id)?
            }
        }
        for id in run.comment_ids.iter().flatten() {
            ranges.entry(id).or_insert((i, i)).1 = i;
        }
    }
    let mut starts = vec![String::new(); runs.len()];
    let mut ends = vec![String::new(); runs.len()];
    for (key, (first, last)) in ranges {
        let id = attr(key)?;
        starts[first] += &format!(r#"<w:commentRangeStart w:id="{id}"/>"#);
        ends[last] += &format!(
            r#"<w:commentRangeEnd w:id="{id}"/><w:r><w:commentReference w:id="{id}"/></w:r>"#
        );
    }

    let mut out = String::new();
    let mut i = 0;
    while i < runs.len() {
        let first = &runs[i];
        let mut end = i + 1;
        while end < runs.len()
            && runs[end].ins == first.ins
            && runs[end].del_ == first.del_
            && runs[end].move_revision == first.move_revision
        {
            end += 1;
        }
        let ins = if first.move_revision.as_deref() == Some("to") {
            "moveTo"
        } else {
            "ins"
        };
        let del = if first.move_revision.as_deref() == Some("from") {
            "moveFrom"
        } else {
            "del"
        };
        for (kind, rev) in [(ins, &first.ins), (del, &first.del_)] {
            if let Some(rev) = rev {
                let id = ctx.allocate_revision_id(rev.id.as_deref())?;
                out += &format!(
                    r#"<w:{kind} w:id="{}" w:author="{}""#,
                    attr(&id)?,
                    attr(&rev.author)?
                );
                if let Some(date) = rev.date.as_deref().filter(|s| !s.is_empty()) {
                    out += &format!(r#" w:date="{}""#, attr(date)?);
                }
                out.push('>');
            }
        }
        while i < end {
            let Some(link) = runs[i].link.as_ref() else {
                out += &starts[i];
                out += &run_fragment_xml(&runs[i], false)?;
                out += &ends[i];
                i += 1;
                continue;
            };
            let href = link
                .get("href")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .ok_or("hyperlink requires a non-empty href")?;
            let tooltip = link.get("tooltip").unwrap_or(&Value::Null);
            let begin = i;
            let mut relationship = None;
            while i < end {
                let Some(next) = runs[i].link.as_ref() else {
                    break;
                };
                if next.get("href").and_then(Value::as_str) != Some(href)
                    || next.get("tooltip").unwrap_or(&Value::Null) != tooltip
                {
                    break;
                }
                relationship = relationship.or_else(|| {
                    next.get("rId")
                        .and_then(Value::as_str)
                        .filter(|v| !v.is_empty())
                });
                out += &starts[i];
                i += 1;
            }
            if let Some(anchor) = href.strip_prefix('#') {
                out += &format!(r#"<w:hyperlink w:anchor="{}""#, attr(anchor)?);
            } else {
                let id = relationship
                    .ok_or("external hyperlink requires a relationship id or allocator")?;
                out += &format!(r#"<w:hyperlink r:id="{}""#, attr(id)?);
            }
            if crate::core::model_mapper::truthy(tooltip) {
                out += &format!(r#" w:tooltip="{}""#, attr(&value_text(tooltip))?);
            }
            out.push('>');
            for run in &runs[begin..i] {
                out += &run_fragment_xml(run, true)?;
            }
            out += "</w:hyperlink>";
            for marker in &ends[begin..i] {
                out += marker;
            }
        }
        if first.del_.is_some() {
            out += &format!("</w:{del}>");
        }
        if first.ins.is_some() {
            out += &format!("</w:{ins}>");
        }
    }
    Ok(out)
}
pub fn generate_paragraph_xml(b: &GeneratedBlock) -> Result<String, String> {
    generate_paragraph_xml_with_context(b, &mut RevisionContext::default())
}

pub fn generate_paragraph_xml_with_context(
    b: &GeneratedBlock,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    if !matches!(b.r#type.as_str(), "paragraph" | "heading" | "listItem") {
        return Err(format!("unsupported paragraph block type: {}", b.r#type));
    }
    let mut content =
        bookmarks_xml(b.hidden_bookmarks.as_ref())? + &bookmarks_xml(b.bookmarks.as_ref())?;
    for id in b.comment_starts.iter().flatten() {
        content += &format!(r#"<w:commentRangeStart w:id="{}"/>"#, attr(id)?)
    }
    content += &inline_runs_xml_with_context(&b.runs, ctx)?;
    for id in b.comment_ends.iter().flatten() {
        let id = attr(id)?;
        content += &format!(
            r#"<w:commentRangeEnd w:id="{id}"/><w:r><w:commentReference w:id="{id}"/></w:r>"#
        )
    }
    let children = paragraph_properties(b)?;
    let fmt = merge_p_pr_format(b.raw_p_pr.as_deref().unwrap_or(""), b.format.as_ref())?;
    let pr = merge("w:pPr", &fmt, children, PPR_CHILD_ORDER, &[])?;
    Ok(format!("<w:p>{pr}{content}</w:p>"))
}
fn paragraph_properties(b: &GeneratedBlock) -> Result<Children, String> {
    let mut children = vec![];
    if let Some(s) = &b.style_id {
        children.push(("w:pStyle".into(), prop("pStyle", s)?))
    }
    if let Some(list) = b.list.as_ref() {
        let id = list
            .get("numId")
            .filter(|v| !v.is_null())
            .ok_or("list item requires numId")?;
        let lvl = list
            .get("ilvl")
            .and_then(Value::as_i64)
            .unwrap_or(0)
            .clamp(0, 8);
        children.push((
            "w:numPr".into(),
            format!(
                r#"<w:numPr><w:ilvl w:val="{lvl}"/><w:numId w:val="{}"/></w:numPr>"#,
                attr(&value_text(id))?
            ),
        ))
    }
    if b.r#type == "heading" {
        let level = b.level.unwrap_or(1).clamp(1, 9) - 1;
        children.push((
            "w:outlineLvl".into(),
            prop("outlineLvl", &level.to_string())?,
        ));
    }
    Ok(children)
}
pub(super) fn patch_properties(
    raw: &str,
    b: &GeneratedBlock,
    format: &Value,
) -> Result<String, String> {
    let mut children = paragraph_properties(b)?;
    children.extend(paragraph_format_children(b.format.as_ref())?);
    for key in [
        "keepNext",
        "keepLines",
        "pageBreakBefore",
        "contextualSpacing",
        "bidi",
    ] {
        if format[key] == false {
            children.push((format!("w:{key}"), prop(key, "0")?));
        }
    }
    if let Some(rule) = format["lineRule"]
        .as_str()
        .filter(|_| format["lineRawTwips"].is_null() && format["lineSpacing"].is_null())
    {
        if let Some((_, spacing)) = children.iter_mut().find(|(k, _)| k == "w:spacing") {
            *spacing = super::patch::edit_attr(spacing, "w:lineRule", Some(rule))?;
        } else {
            children.push((
                "w:spacing".into(),
                format!(r#"<w:spacing w:lineRule="{}"/>"#, attr(rule)?),
            ));
        }
    }
    let mut clear = vec![];
    if format["tabStops"].as_array().is_some_and(Vec::is_empty) {
        clear.push("w:tabs");
    }
    if format["borders"] == "" {
        clear.push("w:pBdr");
    }
    if b.r#type == "listItem" {
        clear.push("w:outlineLvl");
        if b.style_id.is_none() {
            clear.push("w:pStyle");
        }
    } else if b.style_id.is_some() && b.r#type != "heading" {
        clear.push("w:outlineLvl");
    }
    merge("w:pPr", raw, children, PPR_CHILD_ORDER, &clear)
}
pub const PPR_CHILD_ORDER: &[&str] = &[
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
];
pub const RPR_CHILD_ORDER: &[&str] = &[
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
];
use super::{
    serialization::paragraph_format_from_json,
    table_format::{
        border_xml, row_properties_xml, shading_xml, table_look_xml, table_width_properties,
        BORDER_SIDES,
    },
};
use crate::core::models::primitives::JsonMap;
use serde_json::json;
pub const TABLE_HEADER_FILL: &str = "F2F2F2";
pub fn table_width_xml(tag: &str, twips: i64) -> String {
    format!(r#"<{tag} w:w="{twips}" w:type="dxa"/>"#)
}
pub fn cell_margins_xml(tag: &str, margins: &Value) -> String {
    let sides = ["top", "left", "bottom", "right"]
        .iter()
        .filter_map(|s| {
            margins[*s]
                .as_i64()
                .map(|n| table_width_xml(&format!("w:{s}"), n))
        })
        .collect::<String>();
    format!("<{tag}>{sides}</{tag}>")
}
fn cell_paragraph_xml(
    entry: &Value,
    cell: &Value,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let align = cell["align"].as_str();
    if !matches!(
        align,
        None | Some("left" | "center" | "right" | "justify" | "both")
    ) {
        return Err("table cell align must be left, center, right, or justify".into());
    }
    let mut props = JsonMap::new();
    props.insert("align".into(), json!(align));
    if let Some(f) = cell["format"].as_object() {
        props.extend(f.clone());
    }
    if let Some(f) = entry["format"].as_object() {
        if f.contains_key("lineSpacing") && !f.contains_key("lineRawTwips") {
            props.remove("lineRawTwips");
            props.remove("lineRule");
        }
        props.extend(f.clone());
    }
    let runs = if let Some(a) = entry["runs"].as_array() {
        a.iter()
            .map(super::patch::coerce_run)
            .collect::<Result<Vec<_>, _>>()?
    } else if entry.is_string() || entry.get("text").is_some() {
        let s = entry
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| value_text(&entry["text"]));
        if s.is_empty() {
            vec![]
        } else {
            vec![Run {
                text: s,
                bold: entry["bold"].as_bool().unwrap_or(cell["bold"] == true),
                color: entry["color"]
                    .as_str()
                    .or_else(|| cell["color"].as_str())
                    .map(str::to_owned),
                ..Default::default()
            }]
        }
    } else {
        return Err(
            "table cell paragraph must be a string or an object containing text or runs".into(),
        );
    };
    generate_paragraph_xml_with_context(
        &GeneratedBlock {
            r#type: "paragraph".into(),
            runs,
            format: Some(paragraph_format_from_json(&props)?),
            ..Default::default()
        },
        ctx,
    )
}
pub(super) fn table_cell_paragraphs_xml(
    cell: &Value,
    paragraphs: &[Value],
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    if paragraphs.is_empty() {
        return cell_paragraph_xml(&json!(""), cell, ctx);
    }
    paragraphs
        .iter()
        .map(|p| cell_paragraph_xml(p, cell, ctx))
        .collect()
}
pub(super) fn table_cell_xml(
    cell: &Value,
    width: i64,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let mut props = table_width_xml("w:tcW", width);
    if let Some(span) = cell["colSpan"].as_i64().filter(|v| *v > 1) {
        props += &prop("gridSpan", &span.to_string())?
    }
    match cell["vMerge"].as_str() {
        Some("restart") => props += r#"<w:vMerge w:val="restart"/>"#,
        Some("continue") => props += "<w:vMerge/>",
        _ => {}
    }
    if let Some(b) = cell["borders"].as_object().filter(|b| !b.is_empty()) {
        props += &border_xml("tcBorders", b)?
    }
    if cell.get("fill").is_some() {
        props += &shading_xml(cell["fill"].as_str())?
    }
    if cell["margins"].is_object() {
        props += &cell_margins_xml("w:tcMar", &cell["margins"])
    }
    if let Some(v) = cell["vAlign"].as_str() {
        if !matches!(v, "top" | "center" | "bottom") {
            return Err("table cell vAlign must be top, center, or bottom".into());
        }
        props += &prop("vAlign", v)?
    }
    let paragraphs = if let Some(a) = cell.get("paras") {
        a.as_array()
            .ok_or("table cell 'paras' must be an array")?
            .clone()
    } else if let Some(s) = cell.get("text") {
        if !s.is_string() {
            return Err("table cell text must be a string".into());
        }
        vec![s.clone()]
    } else if cell["vMerge"] == "continue" {
        vec![json!("")]
    } else {
        return Err("table cell requires 'paras' or 'text'".into());
    };
    let content = table_cell_paragraphs_xml(cell, &paragraphs, ctx)?;
    Ok(format!("<w:tc><w:tcPr>{props}</w:tcPr>{content}</w:tc>"))
}
fn span(cell: &Value) -> Result<usize, String> {
    let n = cell
        .get("colSpan")
        .filter(|v| !v.is_null())
        .map(|v| v.as_i64().ok_or("table colSpan must be a positive integer"))
        .transpose()?
        .unwrap_or(1);
    if n <= 0 {
        return Err("table colSpan must be a positive integer".into());
    }
    let n = n as usize;
    if n > 16384 {
        return Err("table colSpan exceeds maximum columns".into());
    }
    Ok(n)
}
pub fn generate_table_model_xml(model: &Value, available_width: i64) -> Result<String, String> {
    generate_table_with_context(model, available_width, &mut RevisionContext::default())
}
pub(super) fn generate_table_with_context(
    model: &Value,
    available_width: i64,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let rows = model["rows"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let mut count = 0;
    let mut active = std::collections::HashSet::new();
    for (row, r) in rows.iter().enumerate() {
        let mut next = std::collections::HashSet::new();
        let mut n = 0;
        for c in r.as_array().ok_or("each table row must be an array")? {
            let width = span(c)?;
            if c["vMerge"] == "continue" && !active.contains(&(n, width)) {
                return Err(format!(
                    "row {row}, column {n}: vMerge continuation has no matching restart"
                ));
            }
            if matches!(c["vMerge"].as_str(), Some("restart" | "continue")) {
                next.insert((n, width));
            }
            n += width;
        }
        if n == 0 || (row > 0 && n != count) {
            return Err(format!("row {row} does not span the table grid"));
        }
        count = n;
        active = next;
    }
    if count == 0 {
        return Err("table requires rows".into());
    }
    for key in ["colWidthsPct", "colWidthsTwips"] {
        if model[key].as_array().is_some_and(|a| a.len() != count) {
            return Err(format!(
                "{key} must have one width per grid column ({count})"
            ));
        }
    }
    if count > 16384 {
        return Err("too many table columns".into());
    }
    let (pref, layout, widths) = table_width_properties(model, available_width, &vec![1; count])?;
    let style_id = model["style"]
        .as_str()
        .map(|s| {
            let mut chars = s.chars();
            format!(
                "Report{}{}",
                chars
                    .next()
                    .map(|c| c.to_uppercase().collect::<String>())
                    .unwrap_or_default(),
                chars.as_str().to_lowercase()
            )
        })
        .or_else(|| model["styleId"].as_str().map(str::to_owned));
    let style = style_id
        .as_deref()
        .map(|s| prop("tblStyle", s))
        .transpose()?
        .unwrap_or_default();
    let headers = model["headerRows"]
        .as_u64()
        .unwrap_or(u64::from(model["header"] == true)) as usize;
    let mut look = JsonMap::new();
    look.insert("header".into(), json!(headers > 0));
    if let Some(g) = model["look"].as_object() {
        look.extend(g.clone());
    }
    let look = if style_id.is_some() || model.get("look").is_some() {
        table_look_xml(&look)
    } else {
        String::new()
    };
    let borders = model["borders"].as_object().cloned().or_else(|| {
        style_id.is_none().then(|| {
            BORDER_SIDES
                .iter()
                .map(|s| (s.to_string(), json!({})))
                .collect()
        })
    });
    let borders = borders
        .as_ref()
        .filter(|b| !b.is_empty())
        .map(|b| border_xml("tblBorders", b))
        .transpose()?
        .unwrap_or_default();
    let align = model["align"]
        .as_str()
        .map(|v| prop("jc", v))
        .transpose()?
        .unwrap_or_default();
    let grid = widths
        .iter()
        .map(|w| format!(r#"<w:gridCol w:w="{w}"/>"#))
        .collect::<String>();
    let spacing = model["cellSpacing"]
        .as_i64()
        .map(|n| table_width_xml("w:tblCellSpacing", n))
        .unwrap_or_default();
    let margins = if model["cellMargins"].is_object() {
        cell_margins_xml("w:tblCellMar", &model["cellMargins"])
    } else {
        String::new()
    };
    let fmt = &model["rowProperties"];
    if headers > rows.len()
        || fmt.as_object().is_some_and(|m| {
            m.keys()
                .any(|k| k.parse::<usize>().map_or(true, |n| n >= rows.len()))
        })
    {
        return Err("table row properties reference a missing row".into());
    }
    let mut out=format!("<w:tbl><w:tblPr>{style}{pref}{align}{spacing}{borders}{layout}{margins}{look}</w:tblPr><w:tblGrid>{grid}</w:tblGrid>");
    for (i, row) in rows.iter().enumerate() {
        out += "<w:tr>";
        let mut spec = fmt[i.to_string()].as_object().cloned().unwrap_or_default();
        if i < headers {
            spec.insert("repeatHeader".into(), json!(true));
        }
        if !spec.is_empty() {
            out += "<w:trPr>";
            for v in row_properties_xml(&spec)?.values() {
                out += v.as_str().unwrap_or("")
            }
            out += "</w:trPr>"
        }
        let mut offset = 0;
        for cell in row.as_array().unwrap() {
            let n = span(cell)?;
            let w = widths[offset..offset + n].iter().sum();
            offset += n;
            out += &table_cell_xml(cell, w, ctx)?;
        }
        out += "</w:tr>";
    }
    Ok(out + "</w:tbl>")
}
/// Blank tables use the fixed twip width and empty runs of the original
/// document CLI, not the percentage-width model-table defaults.
pub fn generate_table_xml(rows: usize, cols: usize, header_row: bool) -> Result<String, String> {
    let rows = rows.clamp(1, 50);
    let cols = cols.clamp(1, 20);
    let total = 9360;
    let cw = total / cols;
    let borders = ["top", "left", "bottom", "right", "insideH", "insideV"]
        .into_iter()
        .map(|name| format!(r#"<w:{name} w:val="single" w:sz="4" w:space="0" w:color="auto"/>"#))
        .collect::<String>();
    let grid = format!(r#"<w:gridCol w:w="{cw}"/>"#).repeat(cols);
    let row = |header: bool| {
        let (properties, shading, paragraph) = if header {
            (
                "<w:trPr><w:tblHeader/></w:trPr>",
                format!(r#"<w:shd w:val="clear" w:color="auto" w:fill="{TABLE_HEADER_FILL}"/>"#),
                "<w:p><w:r><w:rPr><w:b/></w:rPr></w:r></w:p>",
            )
        } else {
            ("", String::new(), "<w:p/>")
        };
        let cells = format!(
            r#"<w:tc><w:tcPr><w:tcW w:w="{cw}" w:type="dxa"/>{shading}</w:tcPr>{paragraph}</w:tc>"#
        )
        .repeat(cols);
        format!("<w:tr>{properties}{cells}</w:tr>")
    };
    let body = row(header_row) + &row(false).repeat(rows - 1);
    Ok(format!(
        r#"<w:tbl><w:tblPr><w:tblW w:w="{total}" w:type="dxa"/><w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{body}</w:tbl>"#
    ))
}
// Parse integer values for table dimensions, captions and TOC levels exactly
// before any bounds are applied.
pub(super) fn document_integer(value: &Value) -> Option<serde_json::Number> {
    let number = match value {
        Value::Bool(v) => return Some(u8::from(*v).into()),
        Value::Number(n) => n,
        Value::String(s) => {
            return match parse_decimal_integer(s)? {
                Value::Number(n) => Some(n),
                _ => None,
            }
        }
        _ => return None,
    };
    if !number.as_str().contains(['.', 'e', 'E']) {
        return Some(number.clone());
    }
    let n = number.as_f64()?.trunc();
    if n == 0. {
        return Some(0.into());
    }
    format!("{n:.0}").parse().ok()
}

pub fn generate_caption_xml(
    label: &str,
    number: i64,
    text: &str,
    keep_next: bool,
    formatting: Option<&Run>,
) -> Result<String, String> {
    caption_xml(label, Some(&number.into()), text, keep_next, formatting)
}
pub fn caption_xml(
    label: &str,
    number: Option<&serde_json::Number>,
    text: &str,
    keep_next: bool,
    formatting: Option<&Run>,
) -> Result<String, String> {
    if !label
        .chars()
        .next()
        .is_some_and(|c| c == '_' || c.is_alphabetic())
        || !label.chars().all(|c| c == '_' || c.is_alphanumeric())
    {
        return Err("caption label must be a single SEQ identifier".into());
    }
    let rpr = formatting
        .map(|f| merge_r_pr_model("", f, false))
        .transpose()?
        .unwrap_or_default();
    let run = |x: &str| format!("<w:r>{rpr}{x}</w:r>");
    let keep = if keep_next { "<w:keepNext/>" } else { "" };
    let text = text.trim();
    let mut out = format!(
        r#"<w:p><w:pPr>{keep}<w:spacing w:before="80" w:after="200"/><w:jc w:val="center"/></w:pPr>"#
    );
    out += &run(&format!(
        r#"<w:t xml:space="preserve">{} </w:t>"#,
        esc(label)?
    ));
    out += &run(r#"<w:fldChar w:fldCharType="begin" w:dirty="true"/>"#);
    let reset = number.map(|n| format!(r" \r {n}")).unwrap_or_default();
    let number = number.cloned().unwrap_or_else(|| 1.into());
    out += &run(&format!(
        r#"<w:instrText xml:space="preserve"> SEQ {}{reset} \* ARABIC </w:instrText>"#,
        esc(label)?
    ));
    out += &run(r#"<w:fldChar w:fldCharType="separate"/>"#);
    out += &run(&format!("<w:t>{number}</w:t>"));
    out += &run(r#"<w:fldChar w:fldCharType="end"/>"#);
    if !text.is_empty() {
        let prefix = if text.starts_with(['.', ',', ':', ';', '!', '?']) {
            ""
        } else {
            ". "
        };
        out += &run(&format!(
            r#"<w:t xml:space="preserve">{prefix}{}</w:t>"#,
            esc(text)?
        ))
    }
    Ok(out + "</w:p>")
}
pub fn generate_toc_field_xml(entries: &[Value]) -> Result<Vec<String>, String> {
    toc_field(entries, false)
}

pub(super) fn toc_field(entries: &[Value], automatic: bool) -> Result<Vec<String>, String> {
    let levels = entries
        .iter()
        .map(|e| {
            document_integer(&e["level"])
                .map(|n| {
                    n.as_i64()
                        .unwrap_or_else(|| if n.as_str().starts_with('-') { 1 } else { 9 })
                        .clamp(1, 9)
                })
                .ok_or("TOC entry level must be an integer from 1 to 9")
        })
        .collect::<Result<Vec<_>, _>>()?;
    let max = if automatic {
        9
    } else {
        levels.iter().copied().max().unwrap_or(9)
    };
    let dirty = if automatic { r#" w:dirty="true""# } else { "" };
    let begin = format!(
        r#"<w:r><w:fldChar w:fldCharType="begin"{dirty}/></w:r><w:r><w:instrText xml:space="preserve"> TOC \o "1-{max}" \h \z \u </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>"#
    );
    let end = r#"<w:r><w:fldChar w:fldCharType="end"/></w:r>"#;
    if entries.is_empty() {
        return Ok(vec![format!("<w:p>{begin}{end}</w:p>")]);
    }
    let mut out = vec![];
    for (i, e) in entries.iter().enumerate() {
        let level = levels[i];
        let first = if i == 0 { begin.as_str() } else { "" };
        let last = if i + 1 == entries.len() { end } else { "" };
        let text = esc(&e.get("text").map(value_text).unwrap_or_default())?;
        let mut x = format!(
            r#"<w:p><w:pPr><w:pStyle w:val="TOC{level}"/><w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9350"/></w:tabs><w:rPr><w:noProof/></w:rPr></w:pPr>{first}<w:r><w:rPr><w:noProof/></w:rPr><w:t xml:space="preserve">{text}</w:t></w:r><w:r><w:rPr><w:noProof/></w:rPr><w:tab/></w:r>"#
        );
        if let Some(anchor) = e["pageAnchor"].as_str() {
            x += &format!(
                r#"<w:r><w:fldChar w:fldCharType="begin" w:dirty="true"/></w:r><w:r><w:instrText xml:space="preserve"> PAGEREF {} \h </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>"#,
                esc(anchor)?
            );
        }
        if !e["pageNo"].is_null() {
            x += &format!(
                "<w:r><w:rPr><w:noProof/></w:rPr><w:t>{}</w:t></w:r>",
                esc(&value_text(&e["pageNo"]))?
            )
        }
        if e["pageAnchor"].is_string() {
            x += r#"<w:r><w:fldChar w:fldCharType="end"/></w:r>"#;
        }
        out.push(x + last + "</w:p>");
    }
    Ok(out)
}
use regex::Regex;
use std::sync::LazyLock;
pub fn apply_image_wrap(
    xml: &str,
    wrap: Option<&str>,
    offset: Option<(f64, f64)>,
    margin: Option<(&str, &str)>,
) -> Result<String, String> {
    static DRAWINGS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"(?s)<wp:anchor(?:\s[^>]*)?>.*?</wp:anchor>|<wp:inline(?:\s[^>]*)?>.*?</wp:inline>",
        )
        .unwrap()
    });
    static WRAP: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?s)<wp:wrapNone\s*/>|<wp:wrapSquare[^>]*/>|<wp:wrapSquare.*?</wp:wrapSquare>|<wp:wrapTight.*?</wp:wrapTight>|<wp:wrapThrough.*?</wp:wrapThrough>|<wp:wrapTopAndBottom\s*/>|<wp:wrapTopAndBottom.*?</wp:wrapTopAndBottom>").unwrap()
    });
    static POSITION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?s)<wp:simplePos[^>]*/>|<wp:positionH.*?</wp:positionH>|<wp:positionV.*?</wp:positionV>").unwrap()
    });
    let mut last = 0;
    let mut result = String::new();
    for m in DRAWINGS.find_iter(xml) {
        result += &xml[last..m.start()];
        last = m.end();
        let x = m.as_str();
        let anchor = x.starts_with("<wp:anchor");
        let content = x.split_once('>').unwrap().1.rsplit_once("</wp:").unwrap().0;
        let existing = WRAP.find(content).map(|m| m.as_str());
        let body = POSITION.replace_all(content, "");
        let mut body = WRAP.replace_all(&body, "").into_owned();
        let Some(w) = wrap.filter(|v| !v.is_empty() && *v != "inline") else {
            if anchor {
                result += &format!(
                    r#"<wp:inline distT="0" distB="0" distL="0" distR="0">{body}</wp:inline>"#
                )
            } else {
                result += x
            }
            continue;
        };
        let behind = u8::from(w == "behind");
        let position = if let Some((x, y)) = offset {
            format!(
                r#"<wp:positionH relativeFrom="column"><wp:posOffset>{}</wp:posOffset></wp:positionH><wp:positionV relativeFrom="paragraph"><wp:posOffset>{}</wp:posOffset></wp:positionV>"#,
                x.round_ties_even() as i64,
                y.round_ties_even() as i64
            )
        } else if let Some((h, v)) = margin {
            format!(
                r#"<wp:positionH relativeFrom="margin"><wp:align>{}</wp:align></wp:positionH><wp:positionV relativeFrom="margin"><wp:align>{}</wp:align></wp:positionV>"#,
                esc(h)?,
                esc(v)?
            )
        } else {
            let align = if w.ends_with("-right") {
                "right"
            } else if w == "topBottom" {
                "center"
            } else {
                "left"
            };
            format!(
                r#"<wp:positionH relativeFrom="column"><wp:align>{align}</wp:align></wp:positionH><wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV>"#
            )
        };
        let polygon;
        let wrap_el = match w {
            "tight-left" | "tight-right"
                if existing.is_some_and(|s| s.starts_with("<wp:wrapTight")) =>
            {
                existing.unwrap()
            }
            "through-left" | "through-right"
                if existing.is_some_and(|s| s.starts_with("<wp:wrapThrough")) =>
            {
                existing.unwrap()
            }
            "tight-left" | "tight-right" | "through-left" | "through-right" | "tight"
            | "through" => {
                let tag = if w.starts_with("tight") {
                    "wp:wrapTight"
                } else {
                    "wp:wrapThrough"
                };
                polygon = format!(
                    r#"<{tag} wrapText="bothSides"><wp:wrapPolygon edited="0"><wp:start x="0" y="0"/><wp:lineTo x="0" y="21600"/><wp:lineTo x="21600" y="21600"/><wp:lineTo x="21600" y="0"/><wp:lineTo x="0" y="0"/></wp:wrapPolygon></{tag}>"#
                );
                &polygon
            }
            "square-left" | "square-right" | "square" => r#"<wp:wrapSquare wrapText="bothSides"/>"#,
            "topBottom" => "<wp:wrapTopAndBottom/>",
            _ => "<wp:wrapNone/>",
        };
        if let Some(i) = body.find("<wp:docPr").or_else(|| body.find("<a:graphic")) {
            body.insert_str(i, wrap_el)
        }
        result += &format!(
            r#"<wp:anchor distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="251658240" behindDoc="{behind}" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>{position}{body}</wp:anchor>"#
        )
    }
    result += &xml[last..];
    Ok(result)
}
fn textbox(
    name: &str,
    (w, h): (i64, i64),
    id: i64,
    fill: &str,
    border: &str,
    content: &str,
    vml_flag: char,
) -> String {
    let shape = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape";
    let a = "http://schemas.openxmlformats.org/drawingml/2006/main";
    let wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing";
    let pr = format!(
        r#"<wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill}<a:ln><a:solidFill><a:srgbClr val="{border}"/></a:solidFill></a:ln></wps:spPr>"#
    );
    let wsp = format!(
        r#"<wps:wsp xmlns:wps="{shape}"><wps:cNvSpPr txBox="1"/>{pr}<wps:txbx>{content}</wps:txbx><wps:bodyPr/></wps:wsp>"#
    );
    let graphic = format!(
        r#"<a:graphic xmlns:a="{a}"><a:graphicData xmlns:a="{a}" uri="{shape}">{wsp}</a:graphicData></a:graphic>"#
    );
    let anchor = format!(
        r#"<wp:anchor xmlns:wp="{wp}" distT="0" distB="0" distL="114300" distR="114300" simplePos="0" relativeHeight="251658240" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="column"><wp:align>center</wp:align></wp:positionH><wp:positionV relativeFrom="paragraph"><wp:posOffset>0</wp:posOffset></wp:positionV><wp:extent cx="{w}" cy="{h}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapSquare wrapText="bothSides"/><wp:docPr id="{id}" name="{name} {id}"/>{graphic}</wp:anchor>"#
    );
    let vml = format!(
        r#"<v:rect xmlns:v="urn:schemas-microsoft-com:vml" style="position:absolute;width:{:?}pt;height:{:?}pt" filled="{vml_flag}" stroked="{vml_flag}"><v:textbox>{content}</v:textbox></v:rect>"#,
        w as f64 / 12700.,
        h as f64 / 12700.
    );
    format!(
        r#"<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:wps="{shape}"><mc:Choice Requires="wps"><w:drawing>{anchor}</w:drawing></mc:Choice><mc:Fallback><w:pict>{vml}</w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"#
    )
}
pub fn build_textbox_paragraph_xml(
    w: i64,
    h: i64,
    id: i64,
    fill: &str,
    border: &str,
) -> Result<String, String> {
    if w <= 0 || h <= 0 || id < 0 {
        return Err("textbox width/height must be positive and id non-negative".into());
    }
    if [fill, border]
        .iter()
        .any(|s| s.len() != 6 || !s.bytes().all(|c| c.is_ascii_hexdigit()))
    {
        return Err("textbox fill/border colors must be 6-digit RGB hex values".into());
    }
    let fill = format!(
        r#"<a:solidFill><a:srgbClr val="{}"/></a:solidFill>"#,
        fill.to_uppercase()
    );
    let content =
        r#"<w:txbxContent><w:p><w:r><w:t xml:space="preserve"> </w:t></w:r></w:p></w:txbxContent>"#;
    Ok(textbox(
        "TextBox",
        (w, h),
        id,
        &fill,
        &border.to_uppercase(),
        content,
        't',
    ))
}
pub fn build_word_art_paragraph_xml(
    text: &str,
    preset: Option<&str>,
    w: i64,
    h: i64,
    id: i64,
) -> Result<String, String> {
    if w <= 0 || h <= 0 || id < 0 {
        return Err("WordArt width/height must be positive and id non-negative".into());
    }
    let preset = preset.unwrap_or("wordArt-1");
    let p = WORDART_PRESETS
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["id"] == preset)
        .ok_or("unknown WordArt preset")?;
    let c = p["colorHex"].as_str().unwrap();
    let fill = if p["noFill"] == true {
        "<a:noFill/>".into()
    } else {
        format!(r#"<a:solidFill><a:srgbClr val="{c}"/></a:solidFill>"#)
    };
    let content = format!(
        r#"<w:txbxContent><w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:b/><w:color w:val="{c}"/><w:sz w:val="72"/><w:szCs w:val="72"/></w:rPr><w:t xml:space="preserve">{}</w:t></w:r></w:p></w:txbxContent>"#,
        esc(text)?
    );
    Ok(textbox(
        "WordArt",
        (w, h),
        id,
        &fill,
        p["borderHex"].as_str().unwrap(),
        &content,
        'f',
    ))
}
pub static WORDART_PRESETS: LazyLock<Value> = LazyLock::new(
    || json!([{"id": "wordArt-1", "label": "Fill - accent color", "colorHex": "4472C4", "borderHex": "2F5496", "noFill": false}, {"id": "wordArt-2", "label": "Gradient - blue violet", "colorHex": "7B2FBE", "borderHex": "4472C4", "noFill": false}, {"id": "wordArt-3", "label": "Outline - no fill", "colorHex": "4472C4", "borderHex": "4472C4", "noFill": true}, {"id": "wordArt-4", "label": "Shadow - dark", "colorHex": "1F3864", "borderHex": "1F3864", "noFill": false}, {"id": "wordArt-5", "label": "Glow - orange", "colorHex": "ED7D31", "borderHex": "C55A11", "noFill": false}, {"id": "wordArt-6", "label": "Fill - dark red", "colorHex": "C00000", "borderHex": "9B0000", "noFill": false}]),
);

#[cfg(test)]
mod run_tests {
    use super::super::patch::{coerce_generated_block, coerce_run};
    use super::*;

    #[test]
    fn comment_spans_and_revisions_survive_link_and_style_boundaries() {
        let block=coerce_generated_block(&json!({"type":"paragraph","runs":[
            {"text":"A","commentIds":["3"],"ins":{"id":7,"author":"Sam"}},
            {"text":42,"link":{"href":"#entry","tooltip":"A & B"},"commentIds":["3","4"],"ins":{"id":7,"author":"Sam"}},
            {"text":true,"link":{"href":"#entry","tooltip":"A & B"},"bold":1,"commentIds":["4"],"ins":{"id":7,"author":"Sam"}},
            {"text":null}
        ]})).unwrap();
        let output = generate_paragraph_xml(&block).unwrap();
        assert_eq!(output.matches("<w:ins ").count(), 1);
        assert_eq!(output.matches("<w:hyperlink ").count(), 1);
        assert!(output.contains(r##"<w:hyperlink w:anchor="entry" w:tooltip="A &amp; B">"##));
        assert_eq!(output.matches("<w:commentRangeStart ").count(), 2);
        assert_eq!(output.matches("<w:commentRangeEnd ").count(), 2);
        assert!(output.contains("</w:hyperlink><w:commentRangeEnd"));
        assert!(
            output.contains(">42</w:t>")
                && output.contains(">True</w:t>")
                && output.contains(">None</w:t>")
        );
    }

    #[test]
    fn rejects_missing_href_and_unresolved_link_id() {
        for invalid in [
            json!({"anchor":"entry"}),
            json!({"href":""}),
            json!({"href":12}),
        ] {
            assert_eq!(
                coerce_run(&json!({"text":"x","link":invalid})).unwrap_err(),
                "hyperlink requires a non-empty href"
            );
        }
        let link =
            coerce_run(&json!({"text":"x","link":{"href":"https://example.invalid"}})).unwrap();
        assert_eq!(
            inline_runs_xml(&[link]).unwrap_err(),
            "external hyperlink requires link.rId in inline_runs_xml"
        );
    }
}
