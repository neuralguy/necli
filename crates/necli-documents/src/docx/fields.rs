use super::{
    models::ParsedDoc,
    xml_utils::{root, XNode},
};
use serde_json::Value;
use std::collections::{HashMap, HashSet};

fn range_issues(node: &XNode) -> HashSet<(String, String)> {
    let mut unpaired = HashSet::new();
    let mut depth = 0usize;
    let mut outside = 0usize;
    let mut stack = vec![node];
    while let Some(n) = stack.pop() {
        stack.extend(n.children.iter().rev());
        let kind = match n.name.as_str() {
            "w:bookmarkStart" | "w:bookmarkEnd" => "bookmark",
            "w:commentRangeStart" | "w:commentRangeEnd" => "commentRange",
            "w:moveFromRangeStart" | "w:moveFromRangeEnd" => "moveFromRange",
            "w:moveToRangeStart" | "w:moveToRangeEnd" => "moveToRange",
            "w:fldChar" => {
                match n.attr("w:fldCharType") {
                    Some("begin") => depth += 1,
                    Some("end") if depth > 0 => depth -= 1,
                    Some("end" | "separate") if depth == 0 => outside += 1,
                    _ => (),
                }
                continue;
            }
            _ => continue,
        };
        let id = n.attr("w:id").unwrap_or("");
        let key = (kind.to_owned(), id.to_owned());
        if n.name.ends_with("Start") {
            unpaired.insert(key);
        } else if !unpaired.remove(&key) {
            unpaired.insert((n.name.clone(), id.to_owned()));
        }
    }
    if depth != 0 || outside != 0 {
        unpaired.insert(("field".into(), format!("{depth} open, {outside} outside")));
    }
    unpaired
}

pub(super) fn check_ranges(original: &str, document: &XNode) -> Result<(), String> {
    let issues = range_issues(document);
    if !issues.is_empty() {
        let previous = range_issues(&root(original)?);
        if let Some((kind, id)) = issues.difference(&previous).next() {
            return Err(format!("edit would leave an unmatched {kind}: {id}"));
        }
    }
    Ok(())
}

pub(super) fn refresh(
    p: &ParsedDoc,
    blocks: &[Value],
    fragments: &mut [String],
) -> Result<Vec<usize>, String> {
    let positions = blocks
        .iter()
        .enumerate()
        .filter(|(_, b)| b["kind"] == "original")
        .filter_map(|(pos, b)| Some((b["docxIndex"].as_i64()?, pos)))
        .collect::<HashMap<_, _>>();
    let mut refresh = Vec::new();
    let mut depth = 0usize;
    let mut group = Vec::new();
    let mut automatic = false;
    let mut toc = false;
    for block in p.blocks.iter().filter(|b| !b.hidden) {
        let Some(raw) = block.original_xml.as_deref() else {
            continue;
        };
        if depth == 0 && !raw.contains("w:fldChar") {
            continue;
        }
        let n = root(raw)?;
        let before = depth;
        for field in n.all_except("w:fldChar", &["w:txbxContent", "w:tbl", "mc:Fallback"]) {
            match field.attr("w:fldCharType") {
                Some("begin") => depth += 1,
                Some("end") => depth = depth.saturating_sub(1),
                _ => (),
            }
        }
        if before == 0 {
            group.clear();
            let instr = n
                .all("w:instrText")
                .first()
                .map(|t| t.text())
                .unwrap_or_default();
            toc = instr
                .split_whitespace()
                .next()
                .is_some_and(|s| s.eq_ignore_ascii_case("TOC"));
            automatic = toc
                && block.sdt_shell.is_none()
                && instr == r#" TOC \o "1-9" \h \z \u "#
                && n.deep("w:fldChar").and_then(|f| f.attr("w:dirty")) == Some("true")
                && (raw.contains(" PAGEREF _NecliHeading")
                    || raw.contains(r#"<w:tab w:val="right" w:leader="dot" w:pos="9350"/>"#)
                    || n.deep("w:t").is_none());
        }
        if !toc {
            continue;
        }
        group.push(block.docx_index.and_then(|id| positions.get(&id).copied()));
        if depth != 0 {
            continue;
        }
        let present = group.iter().flatten().copied().collect::<Vec<_>>();
        if present.is_empty() {
            continue;
        }
        if present.len() != group.len() || present.windows(2).any(|w| w[0] + 1 != w[1]) {
            return Err(
                "a TOC field must stay together. Delete all its paragraphs or insert outside it"
                    .into(),
            );
        }
        if automatic {
            for i in &present {
                fragments[*i].clear();
            }
            refresh.push(present[0]);
        }
    }
    Ok(refresh)
}

pub(super) fn heading_level(p: &ParsedDoc, para: &XNode) -> Option<i64> {
    para.val("w:pPr/w:outlineLvl")
        .and_then(|v| v.parse::<i64>().ok())
        .and_then(|v| v.checked_add(1))
        .or_else(|| {
            para.val("w:pPr/w:pStyle")
                .and_then(|s| p.styles.get(s))
                .and_then(|s| s["headingLevel"].as_i64())
        })
        .filter(|v| (1..=9).contains(v))
}

pub(super) fn anchors(
    body: &str,
    p: &ParsedDoc,
    boundaries: &mut [usize],
) -> Result<String, String> {
    let dom = root(body)?;
    let starts = dom.all("w:bookmarkStart");
    let mut id = starts
        .iter()
        .filter_map(|n| n.num("w:id"))
        .max()
        .unwrap_or(0);
    let names = starts
        .iter()
        .filter_map(|n| n.attr("w:name"))
        .collect::<HashSet<_>>();
    let mut edits = Vec::new();
    for para in dom.all_except("w:p", &["w:tbl", "w:del", "w:moveFrom", "w:txbxContent"]) {
        if heading_level(p, para).is_none() || super::parse::visible_text(para).trim().is_empty() {
            continue;
        }
        if !para
            .named("w:bookmarkStart")
            .filter_map(|n| n.attr("w:name"))
            .any(|s| s.starts_with("_NecliHeading"))
        {
            let name = loop {
                id = id.checked_add(1).ok_or("bookmark id overflow")?;
                let name = format!("_NecliHeading{id}");
                if !names.contains(name.as_str()) {
                    break name;
                }
            };
            let at = para.child("w:pPr").map_or(para.open_end, |n| n.end);
            edits.push((
                at,
                format!(r#"<w:bookmarkStart w:id="{id}" w:name="{name}"/>"#),
            ));
            let end = body[..para.end]
                .rfind("</w:p")
                .ok_or("invalid heading XML")?;
            edits.push((end, format!(r#"<w:bookmarkEnd w:id="{id}"/>"#)));
        }
    }
    let mut out = String::with_capacity(body.len());
    let mut pos = 0;
    let mut spans = boundaries.iter_mut().peekable();
    for (at, s) in edits {
        while let Some(boundary) = spans.next_if(|v| **v <= at) {
            *boundary += out.len() - pos;
        }
        out.push_str(&body[pos..at]);
        out.push_str(&s);
        pos = at;
    }
    for boundary in spans {
        *boundary += out.len() - pos;
    }
    out.push_str(&body[pos..]);
    Ok(out)
}
