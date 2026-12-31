use super::{parse::resolve_part_target, patch::edit_attr, xml_utils::root};
use crate::office_json::Parts;
use roxmltree::Document;
use std::collections::{HashMap, HashSet};

const WORD: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
const REL: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const NAMESPACES: &[(&str, &str)] = &[
    ("w", WORD),
    ("r", REL),
    (
        "wp",
        "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    ),
    ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
    (
        "pic",
        "http://schemas.openxmlformats.org/drawingml/2006/picture",
    ),
    (
        "m",
        "http://schemas.openxmlformats.org/officeDocument/2006/math",
    ),
    (
        "c",
        "http://schemas.openxmlformats.org/drawingml/2006/chart",
    ),
];

pub(super) fn namespaces(mut xml: String) -> Result<String, String> {
    let n = root(&xml)?;
    for &(prefix, uri) in NAMESPACES {
        let attr = format!("xmlns:{prefix}");
        if n.attr(&attr).is_none()
            && (xml.contains(&format!("<{prefix}:")) || xml.contains(&format!(" {prefix}:")))
        {
            xml = edit_attr(&xml, &attr, Some(uri))?;
        }
    }
    Ok(xml)
}

fn decode(data: &[u8]) -> Result<String, String> {
    let big = data.starts_with(&[0xfe, 0xff]) || data.starts_with(&[0, b'<']);
    if !data.len().is_multiple_of(2) {
        return Err("incomplete UTF-16 XML".into());
    }
    let units = data
        .chunks_exact(2)
        .map(|p| {
            if big {
                u16::from_be_bytes([p[0], p[1]])
            } else {
                u16::from_le_bytes([p[0], p[1]])
            }
        })
        .collect::<Vec<_>>();
    let mut xml = String::from_utf16(units.strip_prefix(&[0xfeff]).unwrap_or(&units))
        .map_err(|e| e.to_string())?;
    if xml.starts_with("<?xml") {
        let end = xml.find("?>").ok_or("invalid XML declaration")?;
        xml.replace_range(..end + 2, super::blank::XML_DECL);
    }
    Ok(xml)
}

fn canonical(xml: &str) -> Result<Option<String>, String> {
    let doc = Document::parse(xml).map_err(|e| e.to_string())?;
    let main = doc.root_element();
    let mut edits = Vec::new();
    let mut change = |at: usize, name: &str, namespace: Option<&str>| -> Result<(), String> {
        let Some(&(prefix, ns)) = NAMESPACES.iter().find(|(_, ns)| Some(*ns) == namespace) else {
            return Ok(());
        };
        let len = xml[at..]
            .find(|c: char| c.is_whitespace() || matches!(c, '/' | '>' | '='))
            .ok_or("invalid XML name")?;
        if xml[at..at + len]
            .split_once(':')
            .is_some_and(|(p, _)| p == prefix)
        {
            return Ok(());
        }
        if main
            .lookup_namespace_uri(Some(prefix))
            .is_some_and(|uri| uri != ns)
        {
            return Err(format!("conflicting XML namespace: {prefix}"));
        }
        edits.push((at..at + len, format!("{prefix}:{name}")));
        Ok(())
    };
    for node in doc.descendants().filter(|n| n.is_element()) {
        let span = node.range();
        change(
            span.start + 1,
            node.tag_name().name(),
            node.tag_name().namespace(),
        )?;
        for attr in node.attributes() {
            if attr.namespace().is_some() {
                change(attr.range().start, attr.name(), attr.namespace())?;
            }
        }
        if !xml[..span.end].ends_with("/>") {
            let end = xml[span].rfind("</").ok_or("missing closing tag")?;
            change(
                node.range().start + end + 2,
                node.tag_name().name(),
                node.tag_name().namespace(),
            )?;
        }
    }
    if edits.is_empty() {
        return Ok(None);
    }
    edits.sort_unstable_by_key(|(span, _)| span.start);
    let mut out = String::with_capacity(xml.len());
    let mut pos = 0;
    for (span, name) in edits {
        out.push_str(&xml[pos..span.start]);
        out.push_str(&name);
        pos = span.end;
    }
    out.push_str(&xml[pos..]);
    namespaces(out).map(Some)
}

pub(super) fn normalize_xml(parts: &mut Parts) -> Result<(), String> {
    for (name, data) in parts
        .iter_mut()
        .filter(|(k, _)| k.ends_with(".xml") || k.ends_with(".rels"))
    {
        if matches!(
            &data[..],
            [0xfe, 0xff, ..] | [0xff, 0xfe, ..] | [0, b'<', ..] | [b'<', 0, ..]
        ) {
            *data = decode(data)?.into_bytes();
        }
        if !name.starts_with("word/") || !name.ends_with(".xml") {
            continue;
        }
        let Ok(xml) = std::str::from_utf8(data) else {
            continue;
        };
        if xml.match_indices("xmlns").any(|(at, _)| {
            let Some((decl, value)) = xml[at..].split_once('=') else {
                return false;
            };
            let Some(value) = value.trim_start().strip_prefix(['\'', '"']) else {
                return false;
            };
            NAMESPACES.iter().any(|(prefix, uri)| {
                value
                    .strip_prefix(uri)
                    .is_some_and(|s| s.starts_with(['\'', '"']))
                    && decl.trim_end().strip_prefix("xmlns:") != Some(*prefix)
            })
        }) {
            if let Some(normalized) = canonical(xml)? {
                *data = normalized.into_bytes();
            }
        }
    }
    Ok(())
}

pub(super) fn rel_path(part: &str) -> String {
    part.rsplit_once('/').map_or_else(
        || format!("_rels/{part}.rels"),
        |(dir, file)| format!("{dir}/_rels/{file}.rels"),
    )
}
fn target(rels: &str, path: &str) -> String {
    let dir = rels.rsplit_once("/_rels/").map_or("", |(d, _)| d);
    let path = path.split('#').next().unwrap_or(path);
    resolve_part_target(dir, path)
        .trim_start_matches('/')
        .to_owned()
}
fn text<'a>(parts: &'a Parts, path: &str) -> Result<&'a str, String> {
    std::str::from_utf8(
        parts
            .get(path)
            .ok_or_else(|| format!("missing part: {path}"))?,
    )
    .map_err(|e| e.to_string())
}
fn references(doc: &Document<'_>) -> HashSet<String> {
    doc.descendants()
        .flat_map(|n| n.attributes())
        .filter(|a| a.namespace() == Some(REL))
        .map(|a| a.value().to_owned())
        .collect()
}
fn story(path: &str) -> bool {
    path.starts_with("word/")
        && path.ends_with(".xml")
        && (path.starts_with("word/header")
            || path.starts_with("word/footer")
            || matches!(
                path,
                "word/document.xml"
                    | "word/comments.xml"
                    | "word/footnotes.xml"
                    | "word/endnotes.xml"
            ))
}
pub(super) fn used(parts: &Parts) -> HashMap<String, HashSet<String>> {
    parts
        .keys()
        .filter(|k| story(k) && parts.contains_key(&rel_path(k)))
        .filter_map(|path| {
            let doc = Document::parse(text(parts, path).ok()?).ok()?;
            let refs = references(&doc);
            (!refs.is_empty()).then(|| (path.clone(), refs))
        })
        .collect()
}

pub(super) fn prune(
    parts: &mut Parts,
    before: HashMap<String, HashSet<String>>,
) -> Result<(), String> {
    let mut pending = Vec::new();
    for (part, previous) in before {
        let path = rel_path(&part);
        if !parts.contains_key(&path) || !parts.contains_key(&part) {
            continue;
        }
        let doc = Document::parse(text(parts, &part)?).map_err(|e| e.to_string())?;
        let now = references(&doc);
        if previous.is_subset(&now) {
            continue;
        }
        let mut xml = text(parts, &path)?.to_owned();
        let rels = root(&xml)?;
        for rel in rels
            .named("Relationship")
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
        {
            let id = rel.attr("Id").unwrap_or("");
            if !previous.contains(id)
                || now.contains(id)
                || !matches!(
                    rel.attr("Type").and_then(|v| v.rsplit('/').next()),
                    Some("hyperlink" | "image" | "chart")
                )
            {
                continue;
            }
            if rel.attr("TargetMode") != Some("External")
                && !rel.attr("Type").is_some_and(|v| v.ends_with("/hyperlink"))
            {
                pending.push(target(
                    &path,
                    rel.attr("Target").ok_or("missing relationship target")?,
                ));
            }
            xml.replace_range(rel.start..rel.end, "");
        }
        parts.insert(path, xml.into_bytes());
    }
    if pending.is_empty() {
        return Ok(());
    }
    let mut incoming = HashMap::<String, usize>::new();
    let mut outgoing = HashMap::<String, Vec<String>>::new();
    for path in parts.keys().filter(|p| p.ends_with(".rels")) {
        let rels = root(text(parts, path)?)?;
        for rel in rels
            .tags()
            .filter(|n| n.attr("TargetMode") != Some("External"))
        {
            let Some(dest) = rel.attr("Target") else {
                continue;
            };
            let dest = target(path, dest);
            *incoming.entry(dest.clone()).or_default() += 1;
            outgoing.entry(path.clone()).or_default().push(dest);
        }
    }
    let mut deleted = HashSet::new();
    while let Some(path) = pending.pop() {
        if incoming.get(&path).copied().unwrap_or_default() != 0
            || !parts.contains_key(&path)
            || !path.starts_with("word/")
            || path == "word/document.xml"
        {
            continue;
        }
        let rels = rel_path(&path);
        for child in outgoing.remove(&rels).unwrap_or_default() {
            if let Some(count) = incoming.get_mut(&child) {
                *count -= 1;
            }
            pending.push(child);
        }
        parts.shift_remove(&rels);
        parts.shift_remove(&path);
        deleted.insert(path);
    }
    let mut types = text(parts, "[Content_Types].xml")?.to_owned();
    let node = root(&types)?;
    for item in node.named("Override").collect::<Vec<_>>().into_iter().rev() {
        if item
            .attr("PartName")
            .is_some_and(|p| deleted.contains(p.trim_start_matches('/')))
        {
            types.replace_range(item.start..item.end, "");
        }
    }
    parts.insert("[Content_Types].xml".into(), types.into_bytes());
    Ok(())
}

pub(super) fn validate(parts: &Parts) -> Result<(), String> {
    let mut ids = HashSet::new();
    for kind in ["footnote", "endnote", "comment"] {
        let path = format!("word/{kind}s.xml");
        if !parts.contains_key(&path) {
            continue;
        }
        let doc = Document::parse(text(parts, &path)?).map_err(|e| format!("{path}: {e}"))?;
        for n in doc
            .root_element()
            .children()
            .filter(|n| n.has_tag_name((WORD, kind)))
        {
            let id = n
                .attribute((WORD, "id"))
                .and_then(|s| s.parse::<i64>().ok())
                .ok_or_else(|| format!("invalid {kind} id"))?;
            if matches!(n.attribute((WORD, "type")), None | Some("normal"))
                && !ids.insert((kind, id))
            {
                return Err(format!("duplicate {kind} id: {id}"));
            }
        }
    }
    let mut linked = HashSet::new();
    if parts.contains_key("word/_rels/document.xml.rels") {
        let rels = Document::parse(text(parts, "word/_rels/document.xml.rels")?)
            .map_err(|e| e.to_string())?;
        for rel in rels.root_element().children().filter(|n| n.is_element()) {
            if let Some(kind) = rel
                .attribute("Type")
                .and_then(|v| v.rsplit('/').next())
                .filter(|v| matches!(*v, "footnotes" | "endnotes" | "comments"))
            {
                let dest = target(
                    "word/_rels/document.xml.rels",
                    rel.attribute("Target")
                        .ok_or("missing note relationship target")?,
                );
                if dest == format!("word/{kind}.xml")
                    && parts.contains_key(&dest)
                    && rel.attribute("TargetMode") != Some("External")
                {
                    linked.insert(kind.trim_end_matches('s').to_owned());
                }
            }
        }
    }
    for path in parts
        .keys()
        .filter(|p| story(p) || (p.starts_with("word/charts/") && p.ends_with(".xml")))
    {
        let doc = Document::parse(text(parts, path)?).map_err(|e| format!("{path}: {e}"))?;
        let mut refs = references(&doc);
        let rels = rel_path(path);
        if parts.contains_key(&rels) {
            let rel_doc =
                Document::parse(text(parts, &rels)?).map_err(|e| format!("{rels}: {e}"))?;
            let mut seen = HashSet::new();
            for rel in rel_doc.root_element().children().filter(|n| n.is_element()) {
                let id = rel.attribute("Id").ok_or("missing relationship id")?;
                if !seen.insert(id) {
                    return Err(format!("{rels}: duplicate relationship {id}"));
                }
                let referenced = refs.remove(id);
                if referenced && rel.attribute("Target").is_none_or(str::is_empty) {
                    return Err(format!("{rels}: missing target for relationship {id}"));
                }
                if referenced && rel.attribute("TargetMode") != Some("External") {
                    let dest = target(
                        &rels,
                        rel.attribute("Target")
                            .ok_or("missing relationship target")?,
                    );
                    if !parts.contains_key(&dest) && !parts.contains_key(&dest.replace("%20", " "))
                    {
                        return Err(format!("{path}: missing relationship target {dest}"));
                    }
                }
            }
        }
        if let Some(id) = refs.iter().next() {
            return Err(format!("{path}: missing relationship {id}"));
        }
        for node in doc
            .descendants()
            .filter(|n| n.tag_name().namespace() == Some(WORD))
        {
            let kind = match node.tag_name().name() {
                "commentRangeStart" | "commentRangeEnd" | "commentReference" => "comment",
                "footnoteReference" => "footnote",
                "endnoteReference" => "endnote",
                _ => continue,
            };
            let id = node
                .attribute((WORD, "id"))
                .ok_or_else(|| format!("missing {kind} id"))?;
            if !linked.contains(kind) || !id.parse::<i64>().is_ok_and(|n| ids.contains(&(kind, n)))
            {
                return Err(format!("{path}: missing {kind} definition {id}"));
            }
        }
    }
    Ok(())
}
