use super::{
    models::NoteInfo,
    text_patch::{decoded, para_slices, patch_entry_paragraphs},
    xml_utils::{escape_xml_attr, escape_xml_text, root},
};
use crate::core::model_mapper::string_repr;
use std::collections::{HashMap, HashSet};
pub const NOTE_NS: &str = r#"xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships""#;
pub const NOTE_PART_PATH: [(&str, &str); 2] = [
    ("footnote", "word/footnotes.xml"),
    ("endnote", "word/endnotes.xml"),
];
pub const NOTE_REL_TYPE: [(&str, &str); 2] = [
    (
        "footnote",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
    ),
    (
        "endnote",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes",
    ),
];
pub const NOTE_CONTENT_TYPE: [(&str, &str); 2] = [
    (
        "footnote",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
    ),
    (
        "endnote",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
    ),
];
fn has_ref(xml: &str) -> bool {
    xml.contains("<w:footnoteRef") || xml.contains("<w:endnoteRef")
}
fn entries<'a>(xml: &'a str, kind: &str) -> Result<Vec<(NoteInfo, &'a str)>, String> {
    let n = root(xml)?;
    let mut out = vec![];
    let mut seen = HashSet::new();
    for entry in n.all(&format!("w:{kind}")) {
        if !matches!(entry.attr("w:type"), None | Some("normal")) {
            continue;
        }
        let id = entry
            .attr("w:id")
            .filter(|s| !s.is_empty())
            .ok_or("note is missing an id")?;
        if !seen.insert(id) {
            return Err(format!("duplicate note id: {id}"));
        }
        let raw = entry.raw(xml);
        let mut paras = Vec::new();
        for r in para_slices(raw) {
            let p = &raw[r];
            let mut value = decoded(p);
            if paras.is_empty() && has_ref(p) && value.starts_with(' ') {
                value.remove(0);
            }
            paras.push(value)
        }
        out.push((
            NoteInfo {
                id: id.into(),
                text: paras.join("\n"),
                rich_paras: None,
            },
            raw,
        ));
    }
    Ok(out)
}
pub fn parse_notes_xml(xml: &str, kind: &str) -> Result<Vec<NoteInfo>, String> {
    Ok(entries(xml, kind)?.into_iter().map(|(n, _)| n).collect())
}
fn separators(kind: &str) -> String {
    [("separator",-1),("continuationSeparator",0)].into_iter().map(|(name,id)|format!(r#"<w:{kind} w:type="{name}" w:id="{id}"><w:p><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr><w:r><w:{name}/></w:r></w:p></w:{kind}>"#)).collect()
}
fn note_xml(kind: &str, n: &NoteInfo) -> Result<String, String> {
    let mut raw = format!("<w:{kind} w:id=\"{}\">", escape_xml_attr(&n.id)?);
    for (i, line) in n.text.split('\n').enumerate() {
        raw.push_str("<w:p>");
        if i == 0 {
            raw.push_str(&format!(r#"<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:{kind}Ref/></w:r><w:r><w:t xml:space="preserve"> </w:t></w:r>"#))
        }
        if !line.is_empty() {
            raw.push_str(&format!(
                r#"<w:r><w:t xml:space="preserve">{}</w:t></w:r>"#,
                escape_xml_text(line)?
            ))
        }
        raw.push_str("</w:p>");
    }
    Ok(format!("{raw}</w:{kind}>"))
}
pub fn build_notes_xml(
    kind: &str,
    notes: &[NoteInfo],
    original: Option<&str>,
) -> Result<String, String> {
    if !matches!(kind, "footnote" | "endnote") {
        return Err("invalid note kind".into());
    }
    let mut opening = format!("<w:{kind}s {NOTE_NS}>");
    let mut structural = String::new();
    let mut old = HashMap::new();
    let mut reserved = HashSet::new();
    if let Some(xml) = original {
        let n = root(xml)?;
        if n.name == format!("w:{kind}s") {
            opening = xml[n.start..n.open_end]
                .trim_end_matches('>')
                .trim_end_matches('/')
                .to_owned();
            for decl in NOTE_NS.split(' ') {
                if n.attr(decl.split('=').next().unwrap()).is_none() {
                    opening.push(' ');
                    opening.push_str(decl)
                }
            }
            opening.push('>');
        }
        for c in n
            .all(&format!("w:{kind}"))
            .into_iter()
            .filter(|n| !matches!(n.attr("w:type"), None | Some("normal")))
        {
            structural.push_str(c.raw(xml));
            if let Some(id) = c.attr("w:id") {
                reserved.insert(id.to_owned());
            }
        }
        for (note, raw) in entries(xml, kind)? {
            old.insert(note.id, (note.text, raw));
        }
    } else {
        structural = separators(kind);
        reserved.extend(["-1".to_owned(), "0".to_owned()])
    }
    let mut seen = HashSet::new();
    let mut body = String::new();
    for note in notes {
        let id = &note.id;
        if id.is_empty() || !seen.insert(id) {
            return Err(format!("missing or duplicate note id: {}", string_repr(id)));
        }
        if reserved.contains(id) {
            return Err(format!("note id reserved for separator: {id}"));
        }
        if let Some((text, raw)) = old.get(id) {
            if *text == note.text {
                body.push_str(raw)
            } else if let Some(patched) = patch_entry_paragraphs(raw, &note.text, has_ref(raw)) {
                body.push_str(&patched)
            } else if let Some(opening_tag) = raw.strip_suffix("/>") {
                let generated = note_xml(kind, note)?;
                body.push_str(opening_tag);
                body.push_str(&generated[generated.find('>').unwrap()..])
            } else {
                return Err(format!(
                    "cannot safely edit note {id} without losing formatting"
                ));
            }
        } else {
            body.push_str(&note_xml(kind, note)?)
        }
    }
    Ok(format!("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n{opening}{structural}{body}</w:{kind}s>"))
}
