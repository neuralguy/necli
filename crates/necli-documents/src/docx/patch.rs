//! Assemble a revised body from unchanged source slices and generated blocks.
//! Never alter the input package: validation precedes publication by the caller.
use super::super::office_json::{read_parts, write_parts};
use super::{
    models::{GeneratedBlock, ParsedDoc, Run},
    section::apply_section_settings,
    serialization::paragraph_format_from_json,
    xml_utils::{escape_xml_attr, root},
};
use crate::core::model_mapper::{truthy, value_text};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
fn snake(key: &str) -> String {
    if key == "del" {
        return "del_".to_owned();
    }
    let mut name = String::new();
    for c in key.chars() {
        if c.is_ascii_uppercase() {
            name.push('_');
        }
        name.push(c.to_ascii_lowercase())
    }
    name
}
fn normalized(block: &Value) -> Value {
    if let Some(obj) = block.as_object() {
        Value::Object(
            obj.iter()
                .filter(|(_, v)| !v.is_null())
                .map(|(k, v)| (snake(k), v.clone()))
                .collect(),
        )
    } else {
        block.clone()
    }
}
pub fn coerce_run(run: &Value) -> Result<Run, String> {
    if let Some(text) = run.as_str() {
        return Ok(Run {
            text: text.to_owned(),
            ..Default::default()
        });
    }
    let mut v = normalized(run);
    if !v.is_object() {
        return Err("run must be an object".into());
    }
    if let Some(text) = run.get("text") {
        v["text"] = json!(value_text(text));
    }
    for flag in ["bold", "italic", "underline", "strike"] {
        if let Some(value) = run.get(flag) {
            v[flag] = json!(truthy(value));
        }
    }
    if !v["link"].is_null() && v["link"]["href"].as_str().is_none_or(str::is_empty) {
        return Err("hyperlink requires a non-empty href".into());
    }
    if v.get("note_ref").is_none() && matches!(v["kind"].as_str(), Some("footnote" | "endnote")) {
        v["note_ref"] = json!({"kind":v["kind"],"id":v["id"]});
    }
    if let Some(ids) = v.get_mut("comment_ids").and_then(Value::as_array_mut) {
        for id in ids.iter_mut().filter(|id| id.is_number()) {
            *id = json!(value_text(id));
        }
    }
    for kind in ["ins", "del_"] {
        if !v[kind]["id"].is_null() {
            v[kind]["id"] = json!(value_text(&v[kind]["id"]))
        }
        if let Some(author) = v[kind].get("author") {
            v[kind]["author"] = json!(value_text(author));
        }
    }
    serde_json::from_value(v).map_err(|e| e.to_string())
}
pub fn coerce_generated_block(d: &Value) -> Result<GeneratedBlock, String> {
    let mut v = normalized(d);
    if !v.is_object() {
        return Err("block must be an object".into());
    }
    let runs = d["runs"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
        .map(coerce_run)
        .collect::<Result<Vec<_>, _>>()?;
    v["runs"] = json!(runs);
    if let Some(f) = d["format"].as_object() {
        v["format"] = json!(paragraph_format_from_json(f)?)
    }
    serde_json::from_value(v).map_err(|e| e.to_string())
}
fn visit_runs(
    v: &mut Value,
    visit: &mut impl FnMut(&mut Value) -> Result<(), String>,
) -> Result<(), String> {
    match v {
        Value::Array(values) => {
            for value in values {
                visit_runs(value, visit)?;
            }
        }
        Value::Object(obj) => {
            for (key, value) in obj {
                if key == "runs" {
                    if let Some(runs) = value.as_array_mut() {
                        for run in runs {
                            visit(run)?;
                        }
                    }
                } else if matches!(
                    key.as_str(),
                    "rows" | "cells" | "paras" | "structure" | "rowFormats" | "columnFormats"
                ) {
                    visit_runs(value, visit)?;
                }
            }
        }
        _ => (),
    }
    Ok(())
}
fn prepare_links(
    model: &mut Value,
    rels: &mut String,
    hyperlinks: &mut std::collections::HashMap<String, String>,
) -> Result<(), String> {
    visit_runs(model, &mut |run| {
        if run["link"].is_string() {
            run["link"] = json!({"href":run["link"]});
        }
        if let Some(href) = run["link"]["href"]
            .as_str()
            .filter(|s| !s.starts_with('#') && !s.is_empty())
        {
            let id = if let Some(existing) = hyperlinks.get(href) {
                existing.clone()
            } else {
                let id = relationship_mode(rels, "hyperlink", href, true)?;
                hyperlinks.insert(href.to_owned(), id.clone());
                id
            };
            run["link"]["rId"] = json!(id);
        }
        Ok(())
    })
}
fn make_paragraph(p: &ParsedDoc, d: &Value, ctx: &mut RevisionContext) -> Result<String, String> {
    let mut b = coerce_generated_block(d)?;
    if b.style_id.is_none() {
        match b.r#type.as_str() {
            "heading" => {
                b.style_id = p
                    .heading_style_ids
                    .get(&b.level.unwrap_or(1).clamp(1, 9))
                    .cloned()
            }
            "listItem" => b.style_id = p.list_paragraph_style_id.clone(),
            _ => {}
        }
    }
    if let Some(raw) = d["sourceXml"].as_str() {
        let span = super::text_patch::para_slices(raw);
        let [range] = span.as_slice() else {
            return Err("set requires a single paragraph".into());
        };
        let mut xml = expanded(&raw[range.clone()])?;
        let para = root(&xml)?;
        if para.name != "w:p" {
            return Err("set requires a single paragraph".into());
        }
        let old = para.child("w:pPr");
        let pr =
            super::generate::patch_properties(old.map_or("", |n| n.raw(&xml)), &b, &d["format"])?;
        if d.get("runs").is_some() {
            let starts = para.all("w:bookmarkStart");
            let ends = para.all("w:bookmarkEnd");
            let (start, end) = match (starts.as_slice(), ends.as_slice()) {
                ([], []) => ("", ""),
                ([start], [end])
                    if start
                        .attr("w:name")
                        .is_some_and(|name| name.starts_with("_NecliHeading"))
                        && start.num("w:id").is_some()
                        && start.num("w:id") == end.num("w:id") =>
                {
                    (start.raw(&xml), end.raw(&xml))
                }
                _ => return Err("set(runs) would discard bookmarks. Use replace explicitly".into()),
            };
            if [
                "w:commentRangeStart",
                "w:commentRangeEnd",
                "w:commentReference",
                "w:sdt",
                "w:fldChar",
                "w:drawing",
                "w:moveFrom",
                "w:moveTo",
            ]
            .iter()
            .any(|tag| para.deep(tag).is_some())
            {
                return Err(
                    "set(runs) would discard structured content. Use replace explicitly".into(),
                );
            }
            let runs = inline_runs_xml_with_context(&b.runs, ctx)?;
            xml.replace_range(
                para.open_end..xml.rfind("</w:p>").ok_or("missing paragraph end")?,
                &format!("{pr}{start}{runs}{end}"),
            );
        } else {
            let span = old.map_or(para.open_end..para.open_end, |n| n.start..n.end);
            xml.replace_range(span, &pr);
        }
        return Ok(format!(
            "{}{}{}",
            &raw[..range.start],
            xml,
            &raw[range.end..]
        ));
    }
    let xml = generate_paragraph_xml_with_context(&b, ctx)?;
    if let Some(shell) = &b.sdt_shell {
        return Ok(format!(
            "{}{}{}",
            shell.get("openXml").and_then(Value::as_str).unwrap_or(""),
            xml,
            shell.get("closeXml").and_then(Value::as_str).unwrap_or("")
        ));
    }
    Ok(xml)
}
pub fn save_docx(p: &ParsedDoc, blocks: &[Value], options: &Value) -> Result<Vec<u8>, String> {
    let bytes = STANDARD
        .decode(
            p.internal
                .get("originalBytes")
                .and_then(Value::as_str)
                .ok_or("missing original DOCX package")?,
        )
        .map_err(|e| e.to_string())?;
    let visible = p.blocks.iter().filter(|b| !b.hidden).collect::<Vec<_>>();
    if blocks.len() == visible.len()
        && blocks.iter().zip(&visible).all(|(f, b)| {
            f["kind"] == "original"
                && f["docxIndex"].as_i64() == b.docx_index
                && f["revision"].is_null()
        })
        && options
            .as_object()
            .is_none_or(|o| o.values().all(Value::is_null))
    {
        return Ok(bytes);
    }
    let (mut parts, info) = read_parts(&bytes, false)?;
    super::package::normalize_xml(&mut parts)?;
    let used = super::package::used(&parts);
    raw_parts(&mut parts, options)?;
    let indexed: std::collections::HashMap<_, _> = p
        .blocks
        .iter()
        .filter_map(|b| Some((b.docx_index?, b)))
        .collect();
    let mut ctx = revision_context(&parts, &indexed, blocks, options)?;

    let original = p.internal["documentXml"]
        .as_str()
        .ok_or("missing document XML")?;
    let first = p.internal["bodyInnerStart"]
        .as_u64()
        .ok_or("missing body start")? as usize;
    let last = p.internal["bodyInnerEnd"]
        .as_u64()
        .ok_or("missing body end")? as usize;
    let mut rels = String::from_utf8(
        parts
            .get("word/_rels/document.xml.rels")
            .cloned()
            .unwrap_or_default(),
    )
    .map_err(|e| e.to_string())?;
    if rels.is_empty() {
        rels = format!(
            r#"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>"#
        )
    } else {
        rels = expanded(&rels)?
    }
    let source = |i: i64| indexed.get(&i).copied();
    let sect = p.blocks.iter().find(|b| {
        b.hidden
            && b.original_xml
                .as_deref()
                .is_some_and(|s| s.contains("<w:sectPr"))
    });
    let mut trailing = sect
        .and_then(|b| b.original_xml.clone())
        .unwrap_or_default();
    let effective = p.extras["sectionReferences"]
        .as_array()
        .and_then(|sections| sections.last())
        .unwrap_or(&Value::Null);
    let (refs, defaults) = plan_hf(&mut parts, &mut rels, options, effective, &mut ctx)?;
    if let Some(sec) = options["section"].as_object() {
        trailing = apply_section_settings(&trailing, sec)?
    }
    if !options["sectionStartType"].is_null() || !options["pgNumType"].is_null() {
        trailing = if trailing.is_empty() {
            "<w:sectPr></w:sectPr>".to_owned()
        } else {
            expanded(&trailing)?
        };
    }
    if let Some(kind) = options["sectionStartType"]
        .as_str()
        .filter(|s| !s.is_empty())
    {
        trailing = apply_section_start_type(&trailing, kind)?
    }
    if !options["pgNumType"].is_null() {
        trailing = apply_page_num_type(
            &trailing,
            options["pgNumType"]["fmt"].as_str(),
            integer(&options["pgNumType"]["start"]),
        )?
    }
    if let Some(on) = options["section"]["titlePg"]
        .as_bool()
        .or_else(|| options["titlePg"].as_bool())
    {
        if trailing.is_empty() {
            trailing = "<w:sectPr/>".to_owned()
        }
        trailing = apply_title_pg(&trailing, on)?
    }
    if !refs.is_empty() {
        if trailing.is_empty() {
            trailing = "<w:sectPr/>".to_owned()
        }
        trailing = insert_child(&trailing, &refs, Some(""))?;
    }
    numbering(&mut parts, &mut rels, &options["numbering"])?;
    styles(&mut parts, &mut rels, blocks, options)?;
    if let Some(comments) = options["comments"].as_array() {
        update_comments(&mut parts, &mut rels, comments, &p.comments)?
    }

    let mut ink_seq = 1;
    if options["inks"].is_array() {
        clear_ink(&mut parts, &mut rels)?
    }
    let mut areas = vec![(0, 0); blocks.len()];
    let mut area = section_text_area(&trailing);
    for (i, f) in blocks.iter().enumerate().rev() {
        match f["kind"].as_str() {
            Some("sectionBreak") => {
                area = section_text_area(&apply_section_settings(
                    "<w:sectPr/>",
                    f["section"].as_object().ok_or("missing section settings")?,
                )?)
            }
            Some("original") => {
                if let Some(b) = f["docxIndex"]
                    .as_i64()
                    .and_then(source)
                    .filter(|b| b.label.as_deref() == Some("Section break paragraph"))
                {
                    area = section_text_area(b.original_xml.as_deref().unwrap_or(""))
                }
            }
            Some("table" | "tablePatch" | "image") => areas[i] = area,
            _ => {}
        }
    }
    static IDS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"<wp:docPr\b[^>]*\bid\s*=\s*['"](\d+)['"]"#).unwrap());
    let mut drawing_id = std::iter::once(original)
        .chain(blocks.iter().filter_map(|f| f["xml"].as_str()))
        .flat_map(|raw| IDS.captures_iter(raw))
        .filter_map(|c| c[1].parse::<i64>().ok())
        .max()
        .unwrap_or_default();
    let mut fragments = Vec::<String>::new();
    let mut contents = Vec::new();
    let mut hyperlinks = std::collections::HashMap::new();
    let mut group: Option<u64> = None;
    let mut closer = String::new();
    for (pos, f) in blocks.iter().enumerate() {
        let mut body = String::new();
        let idx = ["sdtAnchor", "docxIndex", "sourceIndex"]
            .into_iter()
            .find_map(|k| f[k].as_i64());
        let b = idx.and_then(source);
        let shell = b.and_then(|b| b.sdt_shell.as_ref());
        let next = shell.and_then(|s| s.get("group")).and_then(Value::as_u64);
        if group != next {
            if let Some(prev) = fragments.last_mut() {
                *prev += &closer;
            }
            closer.clear();
            if let Some(s) = shell.filter(|_| next.is_some()) {
                body += s["openXml"].as_str().unwrap_or("");
                closer = s["closeXml"].as_str().unwrap_or("").to_owned();
            }
            group = next;
        }
        if next.is_some() && f.get("sdtAnchor").is_none() {
            if let Some(i) = idx {
                body += p.extras["elements"][i as usize]["sdtBeforeXml"]
                    .as_str()
                    .unwrap_or("")
            }
        }
        let mut fragment = match f["kind"].as_str().unwrap_or("") {
            "original" => f["docxIndex"]
                .as_i64()
                .and_then(source)
                .filter(|b| !b.hidden)
                .and_then(|b| b.original_xml.clone())
                .ok_or_else(|| format!("invalid original docxIndex: {}", f["docxIndex"]))?,
            "xml" => f["xml"].as_str().ok_or("missing block XML")?.to_owned(),
            "toc" => {
                contents.push((pos, body.len(), &f["entries"]));
                String::new()
            }
            "chartPatch" => {
                let path = f["partPath"].as_str().ok_or("missing chart path")?;
                let (xml, extra) =
                    super::chart_edit::edit_chart_parts(&parts, path, &f["changes"])?;
                parts.insert(path.into(), xml.into_bytes());
                parts.extend(extra);
                super::chart_edit::patch_chart_drawing(
                    f["xml"].as_str().ok_or("missing chart drawing")?,
                    &f["changes"],
                )?
            }
            kind @ ("tablePatch" | "table" | "generated") => {
                let mut model = if kind == "generated" {
                    f["block"].clone()
                } else {
                    f["table"].clone()
                };
                prepare_links(&mut model, &mut rels, &mut hyperlinks)?;
                match kind {
                    "tablePatch" => super::table_layout::patch_table(
                        f["xml"].as_str().ok_or("missing original table")?,
                        &model,
                        areas[pos].0,
                        &mut ctx,
                    )?,
                    "table" => super::generate::generate_table_with_context(
                        &model,
                        areas[pos].0,
                        &mut ctx,
                    )?,
                    _ => make_paragraph(p, &model, &mut ctx)?,
                }
            }
            kind @ ("image" | "chart") => {
                drawing_id = drawing_id.checked_add(1).ok_or("too many drawings")?;
                embed_drawing(
                    &mut parts, &mut rels, kind, &f[kind], drawing_id, areas[pos],
                )?
            }
            "sectionBreak" => {
                let section = apply_section_settings(
                    "<w:sectPr/>",
                    f["section"].as_object().ok_or("missing section settings")?,
                )?;
                let section = apply_title_pg(&section, f["section"]["titlePg"] == true)?;
                let section = insert_child(&section, &defaults, Some(""))?;
                format!("<w:p><w:pPr>{section}</w:pPr></w:p>")
            }
            kind => return Err(format!("unknown block kind: {kind}")),
        };
        if let Some(inks) = options["inks"].as_array() {
            fragment = apply_inks(
                &mut parts,
                &mut rels,
                &fragment,
                inks,
                pos,
                &mut ink_seq,
                &mut drawing_id,
            )?;
        }
        if f["revision"].is_object() {
            fragment = wrap_revision(&fragment, &f["revision"], &mut ctx)?;
        }
        body += &fragment;
        fragments.push(body);
    }
    if let Some(prev) = fragments.last_mut() {
        *prev += &closer
    }
    for pos in super::fields::refresh(p, blocks, &mut fragments)? {
        contents.push((pos, 0, &Value::Null));
    }
    if !contents.is_empty() {
        let headings = toc_headings(p, &mut fragments, &trailing)?;
        for (pos, offset, entries) in contents {
            let mut entries = entries.as_array().cloned().unwrap_or_default();
            let field = if entries.is_empty() {
                super::generate::toc_field(&headings, true)?
            } else {
                let mut remaining = headings.as_slice();
                for entry in &mut entries {
                    if let Some(index) = remaining.iter().position(|heading| {
                        heading["level"] == entry["level"] && heading["text"] == entry["text"]
                    }) {
                        if entry["pageNo"].is_null() {
                            entry["pageNo"] = remaining[index]["pageNo"].clone();
                            entry["pageAnchor"] = remaining[index]["pageAnchor"].clone();
                        }
                        remaining = &remaining[index + 1..];
                    }
                }
                super::generate::generate_toc_field_xml(&entries)?
            };
            fragments[pos].insert_str(offset, &field.concat());
        }
    }
    for (count, b) in p
        .blocks
        .iter()
        .filter(|b| b.hidden && b.docx_index.is_some())
        .enumerate()
    {
        let hidden = if sect.is_some_and(|s| s.docx_index == b.docx_index) {
            trailing.clone()
        } else {
            b.original_xml.clone().unwrap_or_default()
        };
        let pos = blocks
            .iter()
            .position(|f| {
                f["sourceIndex"]
                    .as_i64()
                    .or_else(|| f["docxIndex"].as_i64())
                    > b.docx_index
            })
            .map_or(fragments.len(), |i| i + count);
        fragments.insert(pos, hidden)
    }
    if sect.is_none() && !trailing.is_empty() {
        fragments.push(trailing)
    }
    let mut xml = format!(
        "{}{}{}",
        original.get(..first).ok_or("invalid body start")?,
        fragments.concat(),
        original.get(last..).ok_or("invalid body end")?
    );
    xml = super::package::namespaces(xml)?;
    if let Some(color) = options["pageColor"].as_str() {
        xml = apply_page_color(&xml, color)?
    }
    let document = root(&xml)?;
    super::fields::check_ranges(original, &document)?;
    notes_and_sources(&mut parts, &mut rels, options, &document)?;
    settings(&mut parts, &mut rels, options, &xml)?;
    core_props(&mut parts, options)?;
    parts.insert("word/_rels/document.xml.rels".into(), rels.into_bytes());
    parts.insert("word/document.xml".into(), xml.into_bytes());
    super::package::prune(&mut parts, used)?;
    write_parts(&parts, &info, true)
}

fn toc_headings(
    p: &ParsedDoc,
    fragments: &mut [String],
    trailing: &str,
) -> Result<Vec<Value>, String> {
    let mut wrapper = String::from("<body>");
    let mut boundaries = Vec::with_capacity(fragments.len());
    for fragment in fragments.iter() {
        boundaries.push(wrapper.len());
        wrapper.push_str(fragment);
    }
    wrapper.push_str(trailing);
    wrapper.push_str("</body>");
    let wrapped = super::fields::anchors(&wrapper, p, &mut boundaries)?;
    let body = root(&wrapped)?;
    boundaries.push(wrapped.len() - trailing.len() - "</body>".len());
    for (fragment, span) in fragments.iter_mut().zip(boundaries.windows(2)) {
        *fragment = wrapped[span[0]..span[1]].to_owned();
    }
    let mut explicit = false;
    let mut uncertain = body.deep("w:tbl").is_some() || body.deep("w:drawing").is_some();
    let mut content = false;
    let sections = body.all_except("w:sectPr", &["w:sectPrChange", "w:pPrChange"]);
    let mut headings = Vec::new();
    let numbering = |i: usize| sections.get(i).and_then(|s| s.child("w:pgNumType"));
    let mut page = i128::from(numbering(0).and_then(|n| n.num("w:start")).unwrap_or(1));
    let mut section = 0;
    for para in body.all_except("w:p", &["w:tbl", "w:del", "w:moveFrom", "w:txbxContent"]) {
        if para
            .path("w:pPr/w:pageBreakBefore")
            .is_some_and(|n| !matches!(n.attr("w:val"), Some("0" | "false" | "off")))
            && para.start > body.open_end
        {
            page += 1;
            explicit = true;
            content = false;
        }
        let text = super::parse::visible_text(para);
        if !text.trim().is_empty() {
            uncertain |= content || text.chars().count() > 80;
            content = true;
        }
        if let Some(level) =
            super::fields::heading_level(p, para).filter(|_| !text.trim().is_empty())
        {
            let anchor = para
                .named("w:bookmarkStart")
                .filter_map(|n| n.attr("w:name"))
                .find(|s| s.starts_with("_NecliHeading"))
                .ok_or("missing heading bookmark")?;
            let decimal = numbering(section)
                .and_then(|n| n.attr("w:fmt"))
                .unwrap_or("decimal")
                == "decimal";
            let cached_page = if decimal && explicit && !uncertain {
                u32::try_from(page).ok()
            } else {
                None
            };
            headings
                .push(json!({"level":level,"text":text,"pageAnchor":anchor,"pageNo":cached_page}));
        }
        let breaks = para
            .all_except(
                "w:br",
                &["w:del", "w:moveFrom", "w:txbxContent", "mc:Fallback"],
            )
            .iter()
            .filter(|b| b.attr("w:type") == Some("page"))
            .count() as i128;
        if breaks != 0 {
            page += breaks;
            explicit = true;
            content = false;
        }
        if para.path("w:pPr/w:sectPr").is_some() {
            section += 1;
            let next = sections.get(section);
            if !matches!(
                next.and_then(|s| s.val("w:type")),
                Some("continuous" | "nextColumn")
            ) {
                explicit = true;
                content = false;
            }
            match next.and_then(|s| s.val("w:type")) {
                Some("continuous" | "nextColumn") => (),
                Some("evenPage") => page += 2 - page % 2,
                Some("oddPage") => page += 1 + page % 2,
                _ => page += 1,
            }
            if let Some(start) = numbering(section).and_then(|n| n.num("w:start")) {
                page = i128::from(start);
            }
        }
    }
    Ok(headings)
}

fn numeric(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str()?.parse::<f64>().ok())
}
fn add_type(
    parts: &mut super::super::office_json::Parts,
    ext: &str,
    mime: &str,
    is_part: bool,
) -> Result<(), String> {
    let ct = parts
        .get_mut("[Content_Types].xml")
        .ok_or("missing DOCX content types")?;
    let mut xml = std::str::from_utf8(ct)
        .map_err(|e| e.to_string())?
        .to_owned();
    let (name, attr) = if is_part {
        ("Override", "PartName")
    } else {
        ("Default", "Extension")
    };
    let n = root(&xml)?;
    if n.named(name)
        .any(|t| t.attr(attr).is_some_and(|s| s.eq_ignore_ascii_case(ext)))
    {
        return Ok(());
    }
    let at = xml.rfind("</Types>").ok_or("missing content types root")?;
    xml.insert_str(
        at,
        &format!(
            r#"<{name} {attr}="{}" ContentType="{}"/>"#,
            escape_xml_attr(ext)?,
            escape_xml_attr(mime)?
        ),
    );
    *ct = xml.into_bytes();
    Ok(())
}
fn relationship(rels: &mut String, kind: &str, target: &str) -> Result<String, String> {
    relationship_mode(rels, kind, target, false)
}
fn relationship_mode(
    rels: &mut String,
    kind: &str,
    target: &str,
    external: bool,
) -> Result<String, String> {
    if rels.is_empty() {
        *rels=r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>"#.into()
    }
    let root = root(rels)?;
    if external {
        if let Some(id) = root
            .named("Relationship")
            .find(|rel| {
                rel.attr("TargetMode") == Some("External")
                    && rel.attr("Target") == Some(target)
                    && rel.attr("Type").and_then(|v| v.rsplit('/').next()) == Some(kind)
            })
            .and_then(|rel| rel.attr("Id"))
        {
            return Ok(id.to_owned());
        }
    }
    let seq = root
        .named("Relationship")
        .filter_map(|n| n.attr("Id")?.strip_prefix("rId")?.parse::<u64>().ok())
        .max()
        .unwrap_or(0)
        .checked_add(1)
        .ok_or("too many relationships")?;
    let id = format!("rId{seq}");
    if root.end == root.open_end && root.raw(rels).ends_with("/>") {
        rels.replace_range(root.end - 2..root.end, "></Relationships>");
    }
    let at = rels
        .rfind("</Relationships>")
        .ok_or("missing relationship root")?;
    let mode = if external {
        r#" TargetMode="External""#
    } else {
        ""
    };
    rels.insert_str(at,&format!(r#"<Relationship Id="{id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}" Target="{}"{mode}/>"#,escape_xml_attr(target)?));
    Ok(id)
}
pub fn image_mime(data: &[u8]) -> Result<&'static str, String> {
    if data.get(40..44) == Some(b" EMF") && data.starts_with(&[1, 0, 0, 0]) {
        return Ok("image/emf");
    }
    if data.starts_with(&[0xd7, 0xcd, 0xc6, 0x9a]) || matches!(data, [1 | 2, 0, 9, 0, 0, 3, ..]) {
        return Ok("image/wmf");
    }
    if let Ok(format) = image::guess_format(data) {
        return Ok(format.to_mime_type());
    }
    if std::str::from_utf8(data)
        .ok()
        .and_then(|xml| roxmltree::Document::parse(xml).ok())
        .is_some_and(|doc| doc.root_element().tag_name().name() == "svg")
    {
        return Ok("image/svg+xml");
    }
    Err("unrecognized image content".into())
}
fn embed_drawing(
    parts: &mut super::super::office_json::Parts,
    rels: &mut String,
    kind: &str,
    spec: &Value,
    id: i64,
    area: (i64, i64),
) -> Result<String, String> {
    use super::chart::{
        build_chart_part_xml, build_chart_workbook_xlsx, CHART_WORKBOOK_REL_TYPE, XML_DECL,
    };
    let image = kind == "image";
    let size = |key: &str, default: f64| -> Result<i64, String> {
        let n = match spec.get(key) {
            Some(v) => numeric(v),
            None if image => None,
            None => Some(default),
        }
        .ok_or(if image {
            "image widthPx/heightPx must be numeric"
        } else {
            "chart widthPx/heightPx must be finite positive numbers"
        })?;
        let emu = n * 9525.;
        if !emu.is_finite() || n <= 0. {
            return Err(format!(
                "{kind} widthPx/heightPx must be finite positive numbers"
            ));
        }
        Ok((emu.round_ties_even() as i64).max(1))
    };
    let (mut cx, mut cy) = (size("widthPx", 576.)?, size("heightPx", 336.)?);
    if image && spec["autoSize"] == true {
        let max_width = area.0 as f64 * 635.;
        let max_height = (area.1 as f64 - 480.) * 635.;
        let scale = (max_width / cx as f64).min(max_height / cy as f64).min(1.);
        if scale <= 0. {
            return Err("section has no usable image area".into());
        }
        cx = ((cx as f64 * scale).floor() as i64).max(1);
        cy = ((cy as f64 * scale).floor() as i64).max(1);
    }
    let align = spec["align"].as_str().unwrap_or("");
    if image && !matches!(align, "" | "left" | "center" | "right") {
        return Err("image align must be left, center, or right".into());
    }
    let ppr = if align.is_empty() || (image && align == "left") {
        String::new()
    } else {
        format!(
            r#"<w:pPr><w:jc w:val="{}"/></w:pPr>"#,
            escape_xml_attr(align)?
        )
    };
    let (label, uri, inner) = if image {
        let mime = spec["mime"].as_str().unwrap_or("").to_lowercase();
        let ext = match mime.as_str() {
            "image/png" => "png",
            "image/jpeg" | "image/jpg" => "jpg",
            "image/gif" => "gif",
            "image/bmp" => "bmp",
            "image/webp" => "webp",
            "image/svg+xml" => "svg",
            "image/tiff" => "tiff",
            "image/emf" => "emf",
            "image/wmf" => "wmf",
            _ => {
                return Err(format!(
                    "unsupported image MIME type: {}",
                    if mime.is_empty() { "<empty>" } else { &mime }
                ))
            }
        };
        let data = STANDARD
            .decode(
                spec["base64"]
                    .as_str()
                    .ok_or("image base64 must be valid base64")?,
            )
            .map_err(|_| "image base64 must be valid base64")?;
        let n = parts
            .keys()
            .filter_map(|path| {
                path.strip_prefix("word/media/necli")?
                    .split('.')
                    .next()?
                    .parse::<u64>()
                    .ok()
            })
            .max()
            .unwrap_or(0)
            .checked_add(1)
            .ok_or("too many images")?;
        let path = format!("media/necli{n}.{ext}");
        let rid = relationship(rels, "image", &path)?;
        parts.insert(format!("word/{path}"), data);
        add_type(
            parts,
            ext,
            if ext == "jpg" { "image/jpeg" } else { &mime },
            false,
        )?;
        (
            "Picture",
            "picture",
            format!(
                r#"<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="{id}" name="Picture {id}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>"#
            ),
        )
    } else {
        let n = (1..)
            .find(|n| {
                !parts.contains_key(&format!("word/charts/chart{n}.xml"))
                    && !parts.contains_key(&format!("word/charts/embeddings/workbook{n}.xlsx"))
            })
            .ok_or("too many charts")?;
        let path = format!("charts/chart{n}.xml");
        let rid = relationship(rels, "chart", &path)?;
        let wb = build_chart_workbook_xlsx(
            spec["categories"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default(),
            spec["series"].as_array().ok_or("chart requires series")?,
            spec["kind"].as_str().unwrap_or("line"),
        )?;
        let chart = build_chart_part_xml(spec, Some("rId1"))?;
        let chart_rels = format!(
            r#"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{CHART_WORKBOOK_REL_TYPE}" Target="embeddings/workbook{n}.xlsx"/></Relationships>"#
        );
        parts.insert(format!("word/{path}"), chart.into_bytes());
        parts.insert(
            format!("word/charts/_rels/chart{n}.xml.rels"),
            chart_rels.into_bytes(),
        );
        parts.insert(
            format!("word/charts/embeddings/workbook{n}.xlsx"),
            STANDARD.decode(wb).map_err(|e| e.to_string())?,
        );
        add_type(
            parts,
            &format!("/word/{path}"),
            "application/vnd.openxmlformats-officedocument.drawingml.chart+xml",
            true,
        )?;
        add_type(
            parts,
            "xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            false,
        )?;
        (
            "Chart",
            "chart",
            format!(
                r#"<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="{rid}"/>"#
            ),
        )
    };
    let xml = format!(
        r#"<w:p>{ppr}<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{id}" name="{label} {id}"/><a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/{uri}">{inner}</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"#
    );
    if image && spec["wrap"].is_string() {
        super::generate::apply_image_wrap(&xml, spec["wrap"].as_str(), None, None)
    } else {
        Ok(xml)
    }
}

use super::super::office_json::Parts;
use super::{
    blank::{abstract_num_xml, DOC_NS, XML_DECL},
    generate::{
        generate_paragraph_xml_with_context, inline_runs_xml_with_context, merge_r_pr_model,
        RevisionContext,
    },
    models::TOTAL_PAGES_MARK,
    protection::{DEFAULT_SPIN_COUNT, MAX_SPIN_COUNT},
    section::{apply_page_num_type, apply_section_start_type, section_text_area},
    text_patch::{decoded, patch_entry_paragraphs, patch_paragraph_texts},
    watermark::{watermark_paragraph_xml, WATERMARK_NS},
    xml_utils::{escape_xml_text, XNode},
};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

fn integer(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_str()?.trim().parse().ok())
}
fn text_part<'a>(parts: &'a Parts, name: &str) -> Result<Option<&'a str>, String> {
    parts
        .get(name)
        .map(|v| std::str::from_utf8(v).map_err(|e| e.to_string()))
        .transpose()
}
fn put_word_part(
    parts: &mut Parts,
    rels: &mut String,
    kind: &str,
    xml: String,
) -> Result<(), String> {
    let name = format!("{kind}.xml");
    let path = format!("word/{name}");
    if !parts.contains_key(&path) {
        relationship(rels, kind, &name)?;
        let mime =
            format!("application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml");
        if kind == "commentsExtended" {
            *rels=rels.replace("http://schemas.openxmlformats.org/officeDocument/2006/relationships/commentsExtended","http://schemas.microsoft.com/office/2011/relationships/commentsExtended");
        }
        add_type(parts, &format!("/{path}"), &mime, true)?;
    }
    parts.insert(path, xml.into_bytes());
    Ok(())
}
fn expanded(xml: &str) -> Result<String, String> {
    let n = root(xml)?;
    let mut out = xml.to_owned();
    if n.open_end == n.end && n.raw(xml).ends_with("/>") {
        out.replace_range(n.end - 2..n.end, &format!("></{}>", n.name));
    }
    Ok(out)
}
fn insert_child(xml: &str, fragment: &str, before: Option<&str>) -> Result<String, String> {
    if fragment.is_empty() {
        return Ok(xml.into());
    }
    let mut out = expanded(xml)?;
    let n = root(&out)?;
    let at = match before {
        Some("") => n.open_end,
        tag => tag
            .and_then(|k| n.child(k))
            .map(|c| c.start)
            .unwrap_or(out[..n.end].rfind("</").ok_or("missing closing tag")?),
    };
    out.insert_str(at, fragment);
    Ok(out)
}
fn replace_child(
    xml: &str,
    tag: &str,
    fragment: &str,
    before: Option<&str>,
) -> Result<String, String> {
    let n = root(xml)?;
    let mut out = xml.to_owned();
    for c in n.named(tag).collect::<Vec<_>>().into_iter().rev() {
        out.replace_range(c.start..c.end, "")
    }
    insert_child(&out, fragment, before)
}
pub(super) fn edit_attr(xml: &str, key: &str, val: Option<&str>) -> Result<String, String> {
    let n = root(xml)?;
    let re = Regex::new(&format!(
        r#"\s+{}\s*=\s*(?:"[^"]*"|'[^']*')"#,
        regex::escape(key)
    ))
    .map_err(|e| e.to_string())?;
    let mut opening = re.replace_all(&xml[n.start..n.open_end], "").into_owned();
    if let Some(val) = val {
        let pos = opening.len() - if opening.ends_with("/>") { 2 } else { 1 };
        opening.insert_str(pos, &format!(r#" {key}="{}""#, escape_xml_attr(val)?));
    }
    Ok(format!(
        "{}{}{}",
        &xml[..n.start],
        opening,
        &xml[n.open_end..]
    ))
}
pub fn apply_title_pg(xml: &str, on: bool) -> Result<String, String> {
    replace_child(
        xml,
        "w:titlePg",
        if on { "<w:titlePg/>" } else { "" },
        Some("w:docGrid"),
    )
}
pub fn apply_even_odd(xml: &str, on: bool) -> Result<String, String> {
    replace_child(
        xml,
        "w:evenAndOddHeaders",
        if on { "<w:evenAndOddHeaders/>" } else { "" },
        Some(""),
    )
}
pub fn apply_page_color(xml: &str, color: &str) -> Result<String, String> {
    let mut tag = String::new();
    if !color.is_empty() {
        let color = color.trim();
        let value = if color.eq_ignore_ascii_case("auto") {
            "auto".into()
        } else if color.len() == 6 && color.bytes().all(|b| b.is_ascii_hexdigit()) {
            color.to_ascii_uppercase()
        } else {
            return Err("pageColor must be 'auto' or a 6-digit RGB hex color".into());
        };
        tag = format!(r#"<w:background w:color="{value}"/>"#);
    }
    replace_child(xml, "w:background", &tag, Some(""))
}
pub fn apply_protection(xml: &str, p: &Value) -> Result<String, String> {
    let mut tag = String::new();
    if p.as_object().is_some_and(|o| !o.is_empty()) {
        let edit = p["edit"].as_str().unwrap_or("readOnly");
        if !matches!(edit, "readOnly" | "comments" | "trackedChanges" | "forms") {
            return Err(
                "protection edit must be readOnly, comments, trackedChanges, or forms".into(),
            );
        }
        tag = format!(r#"<w:documentProtection w:edit="{edit}""#);
        if p["enforced"] == true {
            tag += r#" w:enforcement="1""#;
        }
        if p["hash"].as_str().is_some_and(|s| !s.is_empty()) {
            let val = |k: &str, d: i64| {
                p.get(k)
                    .map_or(Some(d), integer)
                    .ok_or("protection spinCount/algorithmSid must be integers")
            };
            let spin = val("spinCount", DEFAULT_SPIN_COUNT as i64)?;
            let sid = val("algorithmSid", 14)?;
            if !(0..=MAX_SPIN_COUNT as i64).contains(&spin) {
                return Err(format!(
                    "protection spinCount must be between 0 and {MAX_SPIN_COUNT}"
                ));
            }
            if sid < 0 {
                return Err("protection algorithmSid must be non-negative".into());
            }
            tag += &format!(
                r#" w:cryptProviderType="rsaAES" w:cryptAlgorithmClass="hash" w:cryptAlgorithmType="typeAny" w:cryptAlgorithmSid="{sid}" w:cryptSpinCount="{spin}""#
            );
            for k in ["hash", "salt"] {
                if let Some(v) = p[k].as_str().filter(|v| !v.is_empty()) {
                    STANDARD
                        .decode(v)
                        .map_err(|_| format!("protection {k} must be valid base64"))?;
                    tag += &format!(r#" w:{k}="{v}""#);
                }
            }
        }
        tag += "/>";
    }
    replace_child(xml, "w:documentProtection", &tag, Some(""))
}
fn settings(
    parts: &mut Parts,
    rels: &mut String,
    opt: &Value,
    document: &str,
) -> Result<(), String> {
    static TOC: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"(?i)<w:(?:instrText\b[^>]*>\s*|fldSimple\b[^>]*w:instr\s*=\s*["']\s*)TOC\b"#)
            .unwrap()
    });
    let toc = TOC.is_match(document);
    let bg = opt["pageColor"].as_str().is_some_and(|s| !s.is_empty());
    if !bg && !toc && opt["protection"].is_null() && opt["evenAndOddHeaders"].is_null() {
        return Ok(());
    }
    let mut s = text_part(parts, "word/settings.xml")?
        .map(str::to_owned)
        .unwrap_or_else(|| format!(r#"{XML_DECL}<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"></w:settings>"#));
    if bg {
        s = replace_child(
            &s,
            "w:displayBackgroundShape",
            "<w:displayBackgroundShape/>",
            Some(""),
        )?
    }
    if !opt["protection"].is_null() {
        s = apply_protection(&s, &opt["protection"])?
    }
    if let Some(on) = opt["evenAndOddHeaders"].as_bool() {
        s = apply_even_odd(&s, on)?
    }
    if toc {
        let settings = root(&s)?;
        let before = settings.tags().find(|node| {
            matches!(
                node.name.as_str(),
                "w:hdrShapeDefaults"
                    | "w:footnotePr"
                    | "w:endnotePr"
                    | "w:compat"
                    | "w:docVars"
                    | "w:rsids"
                    | "m:mathPr"
                    | "w:attachedSchema"
                    | "w:themeFontLang"
                    | "w:clrSchemeMapping"
                    | "w:doNotIncludeSubdocsInStats"
                    | "w:doNotAutoCompressPictures"
                    | "w:forceUpgrade"
                    | "w:captions"
                    | "w:readModeInkLockDown"
                    | "w:smartTagType"
                    | "sl:schemaLibrary"
                    | "w:shapeDefaults"
                    | "w:doNotEmbedSmartTags"
                    | "w:decimalSymbol"
                    | "w:listSeparator"
            ) || node.name.starts_with("w1")
        });
        if let Some(update) = settings.child("w:updateFields") {
            if document.contains(" PAGEREF _NecliHeading") && !settings.prop("w:updateFields") {
                let tag = edit_attr(update.raw(&s), "w:val", Some("true"))?;
                s.replace_range(update.start..update.end, &tag);
            }
        } else {
            s = insert_child(
                &s,
                r#"<w:updateFields w:val="true"/>"#,
                before.map(|n| n.name.as_str()),
            )?;
        }
    }
    put_word_part(parts, rels, "settings", s)
}
fn core_props(parts: &mut Parts, opt: &Value) -> Result<(), String> {
    use chrono::{DateTime, NaiveDate, NaiveDateTime, SecondsFormat, Utc};
    let name = "docProps/core.xml";
    let original = text_part(parts, name)?;
    if original.is_none() && opt["savedAt"].is_null() {
        return Ok(());
    }
    let stamp = if opt["savedAt"].is_null() {
        Utc::now()
    } else {
        let raw = opt["savedAt"].as_str().unwrap_or("").trim();
        DateTime::parse_from_rfc3339(raw)
            .map(|dt| dt.with_timezone(&Utc))
            .ok()
            .or_else(|| {
                NaiveDateTime::parse_from_str(&raw.replace(' ', "T"), "%Y-%m-%dT%H:%M:%S%.f")
                    .ok()
                    .map(|dt| dt.and_utc())
            })
            .or_else(|| {
                NaiveDate::parse_from_str(raw, "%Y-%m-%d")
                    .ok()?
                    .and_hms_opt(0, 0, 0)
                    .map(|dt| dt.and_utc())
            })
            .ok_or("savedAt must be a valid ISO-8601 timestamp")?
    }
    .to_rfc3339_opts(SecondsFormat::Secs, true);
    let raw=original.unwrap_or(r#"<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"></cp:coreProperties>"#);
    let tag = format!(
        r#"<dcterms:modified xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified>"#
    );
    let mut xml = replace_child(raw, "dcterms:modified", &tag, None)?;
    if let Some(node) = root(&xml)?.child("cp:revision") {
        if let Some(v) = node
            .text()
            .parse::<u64>()
            .ok()
            .and_then(|v| v.checked_add(1))
        {
            xml.replace_range(
                node.start..node.end,
                &format!("<cp:revision>{v}</cp:revision>"),
            );
        }
    }
    if original.is_none() {
        add_type(
            parts,
            "/docProps/core.xml",
            "application/vnd.openxmlformats-package.core-properties+xml",
            true,
        )?
    }
    parts.insert(name.into(), xml.into_bytes());
    Ok(())
}
fn raw_parts(parts: &mut Parts, opt: &Value) -> Result<(), String> {
    for kind in ["partXml", "partBinary"] {
        for (name, v) in opt[kind].as_object().into_iter().flatten() {
            if kind == "partBinary" && opt["partXml"].get(name).is_some() {
                continue;
            }
            if name.contains(['\\', '\0']) || name.split('/').any(|s| matches!(s, "" | "." | ".."))
            {
                return Err(format!("invalid package part name: {name:?}"));
            }
            let value = v.as_str().ok_or("invalid package part content")?;
            let data = if kind == "partXml" {
                root(value)?;
                value.as_bytes().to_vec()
            } else {
                STANDARD.decode(value).map_err(|e| e.to_string())?
            };
            if !parts.contains_key(name) {
                let ext = name
                    .rsplit_once('.')
                    .map_or("", |x| x.1)
                    .to_ascii_lowercase();
                let known =
                    root(text_part(parts, "[Content_Types].xml")?.ok_or("missing content types")?)?
                        .named("Default")
                        .any(|d| {
                            d.attr("Extension")
                                .is_some_and(|e| e.eq_ignore_ascii_case(&ext))
                        });
                let explicit = opt["partContentTypes"][name]
                    .as_str()
                    .filter(|s| !s.is_empty());
                if explicit.is_some() || !known {
                    let mime = explicit.unwrap_or_else(|| {
                        if kind == "partXml" {
                            "application/xml"
                        } else {
                            match ext.as_str() {
                                "png" => "image/png",
                                "jpg" | "jpeg" => "image/jpeg",
                                "gif" => "image/gif",
                                "svg" => "image/svg+xml",
                                "webp" => "image/webp",
                                "bmp" => "image/bmp",
                                "pdf" => "application/pdf",
                                "txt" => "text/plain",
                                "csv" => "text/csv",
                                "json" => "application/json",
                                "zip" => "application/zip",
                                _ => "application/octet-stream",
                            }
                        }
                    });
                    add_type(parts, &format!("/{name}"), mime, true)?;
                }
            }
            parts.insert(name.clone(), data);
        }
    }
    Ok(())
}

pub fn build_comments_xml(comments: &[Value], original: Option<&str>) -> Result<String, String> {
    let xml = expanded(original.unwrap_or("<w:comments/>"))?;
    let source = root(&xml)?;
    let mut out = xml[source.start..source.open_end].to_owned() + "</w:comments>";
    for (key, val) in [
        (
            "xmlns:w",
            "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        ),
        (
            "xmlns:w14",
            "http://schemas.microsoft.com/office/word/2010/wordml",
        ),
    ] {
        if source.attr(key).is_none() {
            out = edit_attr(&out, key, Some(val))?
        }
    }
    let mut body = String::new();
    let mut seen = HashSet::new();
    for comment in comments {
        let id = value_text(&comment["id"]);
        if !seen.insert(id.clone()) {
            return Err(format!("duplicate comment id: {id}"));
        }
        let txt = comment["text"].as_str().unwrap_or("");
        let mut raw = if let Some(orig) = source
            .named("w:comment")
            .find(|n| n.attr("w:id") == Some(id.as_str()))
        {
            if comment.get("text").is_none() {
                orig.raw(&xml).to_owned()
            } else {
                patch_entry_paragraphs(orig.raw(&xml), txt, false).ok_or_else(|| {
                    format!("cannot safely edit comment {id} without losing formatting")
                })?
            }
        } else {
            let mut raw = format!(r#"<w:comment w:id="{}">"#, escape_xml_attr(&id)?);
            for line in txt.split('\n') {
                raw += &format!(
                    r#"<w:p><w:r><w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
                    escape_xml_text(line)?
                )
            }
            raw + "</w:comment>"
        };
        for key in ["author", "initials", "date"] {
            if comment.get(key).is_none()
                && (key != "author" || root(&raw)?.attr("w:author").is_some())
            {
                continue;
            }
            let val = comment[key]
                .as_str()
                .or_else(|| (key == "author").then_some(""));
            raw = edit_attr(&raw, &format!("w:{key}"), val)?;
        }
        if let Some(pid) = comment["paraId"].as_str().filter(|v| !v.is_empty()) {
            let entry = root(&raw)?;
            let paras = entry.all("w:p");
            if !paras.iter().any(|n| n.attr("w14:paraId") == Some(pid)) {
                if let Some(p) = paras.last() {
                    let replacement = edit_attr(p.raw(&raw), "w14:paraId", Some(pid))?;
                    raw.replace_range(p.start..p.end, &replacement)
                }
            }
        }
        body += &raw;
    }
    Ok(XML_DECL.to_owned() + &insert_child(&out, &body, None)?)
}
fn update_comments(
    parts: &mut Parts,
    rels: &mut String,
    items: &[Value],
    existing: &[super::models::CommentInfo],
) -> Result<(), String> {
    let mut all = Vec::new();
    let mut seen = HashSet::new();
    for item in items {
        let id = integer(&item["id"]).ok_or("comment id must be an integer")?;
        if !seen.insert(id) {
            return Err(format!("duplicate comment id: {id}"));
        }
    }
    if !items.is_empty() {
        for old in existing {
            let mut entry = json!({"id":old.id, "para_id":old.para_id,"parent_id":old.parent_id,"done":old.done});
            if let Some(item) = items.iter().find(|c| value_text(&c["id"]) == old.id) {
                entry
                    .as_object_mut()
                    .unwrap()
                    .extend(item.as_object().ok_or("comment must be an object")?.clone());
            }
            all.push(entry);
        }
    }
    all.extend(
        items
            .iter()
            .filter(|c| !existing.iter().any(|old| old.id == value_text(&c["id"])))
            .cloned(),
    );
    let mut seq = 1i64;
    for c in &mut all {
        if !c.is_object() {
            return Err("comment must be an object".into());
        }
        for (camel, snake) in [("paraId", "para_id"), ("parentId", "parent_id")] {
            if c[camel].is_null() {
                c[camel] = c[snake].clone()
            }
        }
        if c["paraId"].as_str().unwrap_or("").is_empty()
            && (!existing.iter().any(|old| old.id == value_text(&c["id"]))
                || items
                    .iter()
                    .any(|v| !v["parentId"].is_null() || v["done"] == true))
        {
            let id = integer(&c["id"]).ok_or("comment id must be an integer")?;
            let pid = id
                .checked_add(0x10000000 + seq * 0x1111)
                .ok_or("comment id overflow")?;
            c["paraId"] = json!(format!("{pid:08X}"));
            seq += 1;
        }
    }
    let comments = build_comments_xml(&all, text_part(parts, "word/comments.xml")?)?;
    put_word_part(parts, rels, "comments", comments)?;
    if parts.contains_key("word/commentsExtended.xml")
        || all
            .iter()
            .any(|c| !c["parentId"].is_null() || c["done"] == true)
    {
        let mut ext = format!(
            r#"{XML_DECL}<w15:commentsEx xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml" mc:Ignorable="w15">"#
        );
        for c in &all {
            let id = escape_xml_attr(c["paraId"].as_str().unwrap_or(""))?;
            let mut parent = String::new();
            if !c["parentId"].is_null() {
                if let Some(p) = all
                    .iter()
                    .find(|p| value_text(&p["id"]) == value_text(&c["parentId"]))
                {
                    parent = format!(
                        r#" w15:paraIdParent="{}""#,
                        escape_xml_attr(p["paraId"].as_str().unwrap_or(""))?
                    );
                } else {
                    return Err(format!("missing parent comment {}", c["parentId"]));
                }
            }
            ext += &format!(
                r#"<w15:commentEx w15:paraId="{id}"{parent} w15:done="{}"/>"#,
                u8::from(c["done"] == true)
            );
        }
        put_word_part(parts, rels, "commentsExtended", ext + "</w15:commentsEx>")?;
    }
    Ok(())
}
fn numbering(parts: &mut Parts, rels: &mut String, opt: &Value) -> Result<(), String> {
    let defs = opt["newDefs"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let restarts = opt["restartNums"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    if defs.is_empty() && restarts.is_empty() {
        return Ok(());
    }
    let mut xml = expanded(text_part(parts, "word/numbering.xml")?.unwrap_or(
        r#"<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>"#,
    ))?;
    let source = root(&xml)?;
    let mut max = source
        .named("w:abstractNum")
        .filter_map(|n| n.num("w:abstractNumId"))
        .max()
        .unwrap_or(-1);
    let mut ids = source
        .named("w:num")
        .filter_map(|n| n.num("w:numId"))
        .collect::<HashSet<_>>();
    let mut abstract_tags = String::new();
    let mut numbers = String::new();
    for d in defs {
        max = max.checked_add(1).ok_or("numbering id overflow")?;
        let id = integer(&d["numId"])
            .filter(|&i| i >= 0)
            .ok_or("numbering numId must be a non-negative integer")?;
        if !ids.insert(id) {
            return Err(format!("numbering numId already exists: {id}"));
        }
        let kind = d["kind"].as_str().unwrap_or("ordered");
        if !matches!(kind, "bullet" | "ordered" | "decimal") {
            return Err("numbering kind must be bullet or ordered".into());
        }
        abstract_tags += &abstract_num_xml(
            &max.to_string(),
            kind,
            d["levels"].as_array().map(Vec::as_slice),
        )?;
        numbers += &format!(r#"<w:num w:numId="{id}"><w:abstractNumId w:val="{max}"/></w:num>"#)
    }
    xml = insert_child(&xml, &abstract_tags, Some("w:num"))?;
    xml = insert_child(&xml, &numbers, None)?;
    for r in restarts {
        let err = "restartNums numId/abstractNumId must be non-negative integers";
        let num = integer(&r["numId"]).filter(|&i| i >= 0).ok_or(err)?;
        let aid = integer(&r["abstractNumId"])
            .filter(|&i| i >= 0)
            .ok_or(err)?;
        let n = root(&xml)?;
        let prev = n.named("w:num").find(|n| n.num("w:numId") == Some(num));
        let mut num_xml = prev.map(|n| n.raw(&xml).to_owned()).unwrap_or_else(|| {
            format!(r#"<w:num w:numId="{num}"><w:abstractNumId w:val="{aid}"/></w:num>"#)
        });
        for (level, v) in r["startOverrides"].as_object().into_iter().flatten() {
            let err = "numbering override levels/starts must be integers";
            let lvl = level.parse::<i64>().map_err(|_| err)?;
            let start = integer(v).ok_or(err)?;
            if !(0..=8).contains(&lvl) || start < 0 {
                return Err("numbering override level must be 0..8 and start non-negative".into());
            }
            let tag = format!(r#"<w:startOverride w:val="{start}"/>"#);
            let node = root(&num_xml)?;
            let prev = node
                .named("w:lvlOverride")
                .find(|n| n.num("w:ilvl") == Some(lvl));
            if let Some(entry) = prev {
                let replaced =
                    replace_child(entry.raw(&num_xml), "w:startOverride", &tag, Some(""))?;
                num_xml.replace_range(entry.start..entry.end, &replaced);
            } else {
                num_xml = insert_child(
                    &num_xml,
                    &format!(r#"<w:lvlOverride w:ilvl="{lvl}">{tag}</w:lvlOverride>"#),
                    None,
                )?;
            }
        }
        if let Some(prev) = prev {
            xml.replace_range(prev.start..prev.end, &num_xml)
        } else {
            xml = insert_child(&xml, &num_xml, None)?
        }
    }
    put_word_part(parts, rels, "numbering", xml)
}

pub fn patch_header_watermark(xml: &str, watermark: &str) -> Result<String, String> {
    if xml.is_empty() {
        return Ok(String::new());
    }
    let mut out = xml.to_owned();
    let n = root(xml)?;
    for p in n.named("w:p").collect::<Vec<_>>().into_iter().rev() {
        let owned = p
            .all("v:shape")
            .into_iter()
            .filter(|s| s.attr("id") == Some("NecliWatermark"))
            .collect::<Vec<_>>();
        for s in owned.into_iter().rev() {
            if let (Some(text), Some(shape_id), Some(type_id)) = (
                s.deep("v:textpath").and_then(|x| x.attr("string")),
                s.attr("o:spid"),
                s.attr("type").and_then(|v| v.strip_prefix('#')),
            ) {
                if p.raw(xml) == watermark_paragraph_xml(text, shape_id, type_id)? {
                    out.replace_range(p.start..p.end, "");
                    break;
                }
            }
            out.replace_range(s.start..s.end, "");
        }
    }
    if watermark.is_empty() || n.name != "w:hdr" {
        return Ok(out);
    }
    for entry in WATERMARK_NS.split_ascii_whitespace() {
        if let Some((key, value)) = entry.split_once('=') {
            if n.attr(key).is_none() {
                out = edit_attr(&out, key, Some(value.trim_matches('"')))?
            }
        }
    }
    let next = |prefix: &str, from: u64| {
        let used = out
            .split(prefix)
            .skip(1)
            .filter_map(|s| {
                s.split(|c: char| !c.is_ascii_digit())
                    .next()?
                    .parse::<u64>()
                    .ok()
            })
            .collect::<HashSet<_>>();
        let mut n = from;
        while used.contains(&n) {
            n += 1
        }
        format!("{prefix}{n}")
    };
    let watermark =
        watermark_paragraph_xml(watermark, &next("_x0000_s", 2049), &next("_x0000_t", 136))?;
    insert_child(&out, &watermark, Some(""))
}

fn field_xml(name: &str) -> String {
    format!(
        r#"<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> {name} </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>"#
    )
}
fn alignment(align: Option<&str>) -> Result<String, String> {
    let Some(s) = align.filter(|v| !v.is_empty()) else {
        return Ok(String::new());
    };
    let name = escape_xml_attr(if s == "justify" { "both" } else { s })?;
    Ok(format!(r#"<w:jc w:val="{name}"/>"#))
}
fn page_marker(text: &str) -> Option<usize> {
    let word = |c: char| c.is_alphanumeric() || matches!(c, '_' | '#');
    text.match_indices('#').map(|(i, _)| i).find(|i| {
        !text[..*i].chars().next_back().is_some_and(word)
            && !text[i + 1..].chars().next().is_some_and(word)
    })
}
fn fresh_hf_para(
    runs: &[Run],
    align: Option<&str>,
    page: &mut bool,
    ctx: &mut RevisionContext,
    template: &str,
) -> Result<String, String> {
    let mut xml = expanded(template)?;
    let para = root(&xml)?;
    let pr = para.child("w:pPr");
    let jc = alignment(align)?;
    let mut content = if jc.is_empty() {
        pr.map_or("", |n| n.raw(&xml)).to_owned()
    } else {
        replace_child(
            pr.map_or("<w:pPr/>", |n| n.raw(&xml)),
            "w:jc",
            &jc,
            Some(""),
        )?
    };
    for run in runs {
        if !run.text.contains(TOTAL_PAGES_MARK) && (!*page || page_marker(&run.text).is_none()) {
            content += &inline_runs_xml_with_context(std::slice::from_ref(run), ctx)?;
            continue;
        }
        if run.ref_field.is_some()
            || run.instr_field.is_some()
            || run.xe_term.is_some()
            || run.math.is_some()
            || run.ruby.is_some()
        {
            let mut payload = run.clone();
            payload.text.clear();
            content += &inline_runs_xml_with_context(&[payload], ctx)?;
        }
        let mut styled = |txt: &str| -> Result<String, String> {
            if txt.is_empty() {
                return Ok(String::new());
            }
            let mut r = run.clone();
            r.text = txt.into();
            r.ref_field = None;
            r.instr_field = None;
            r.xe_term = None;
            r.math = None;
            r.ruby = None;
            inline_runs_xml_with_context(&[r], ctx)
        };
        for (j, part) in run.text.split(TOTAL_PAGES_MARK).enumerate() {
            if j > 0 {
                content += &field_xml("NUMPAGES")
            }
            if *page {
                if let Some(at) = page_marker(part) {
                    let (left, right) = (&part[..at], &part[at + 1..]);
                    content += &styled(left)?;
                    content += &field_xml("PAGE");
                    content += &styled(right)?;
                    *page = false;
                    continue;
                }
            }
            content += &styled(part)?;
        }
    }
    xml.replace_range(
        para.open_end..xml.rfind("</w:p>").ok_or("missing paragraph end")?,
        &content,
    );
    Ok(xml)
}
fn style_opaque(fragment: &str, model: &Run) -> Result<String, String> {
    let mut out = fragment.to_owned();
    let n = root(fragment)?;
    let runs = if model.math.is_some() {
        n.all("m:r")
    } else if model.ruby.is_some() {
        n.deep("w:rubyBase")
            .map(|x| x.all("w:r"))
            .unwrap_or_default()
    } else {
        vec![]
    };
    for r in runs.into_iter().rev() {
        let raw = r.child("w:rPr");
        let pr = merge_r_pr_model(raw.map_or("", |p| p.raw(fragment)), model, false)?;
        if let Some(old) = raw {
            out.replace_range(old.start..old.end, &pr)
        } else {
            out.insert_str(r.open_end, &pr)
        }
    }
    Ok(out)
}
fn style_hf_runs(xml: &str, runs: &[Run]) -> Result<String, String> {
    let msg = "header/footer run text does not match the patched paragraph";
    if decoded(xml) != runs.iter().map(|r| r.text.as_str()).collect::<String>() {
        return Err(msg.into());
    }
    let n = root(xml)?;
    let links = n.all("w:hyperlink");
    let mut index = 0;
    let mut offset = 0;
    let mut edits = vec![];
    for r in n.all_except(
        "w:r",
        &["w:pPr", "w:rPr", "w:txbxContent", "w:ruby", "mc:Fallback"],
    ) {
        if r.open_end == r.end {
            continue;
        }
        let link = links.iter().any(|l| l.start < r.start && l.end > r.end);
        let old_pr = r.child("w:rPr").map_or("", |p| p.raw(xml));
        let mut groups = Vec::<(usize, String)>::new();
        let mut pending = String::new();
        for part in r.tags().filter(|n| n.name != "w:rPr") {
            let raw = part.raw(xml);
            let text = decoded(&format!("<w:r>{raw}</w:r>"));
            if text.is_empty() {
                if let Some((_, s)) = groups.last_mut() {
                    *s += raw
                } else {
                    pending += raw
                }
                continue;
            }
            let mut todo = text.as_str();
            while !todo.is_empty() {
                while index < runs.len() && offset >= runs[index].text.len() {
                    index += 1;
                    offset = 0
                }
                let model = runs.get(index).ok_or(msg)?;
                let size = todo.len().min(model.text.len() - offset);
                let chunk = todo.get(..size).ok_or(msg)?;
                if model.text.get(offset..offset + size) != Some(chunk) {
                    return Err(msg.into());
                }
                let mut sub = raw.to_owned();
                if chunk != text && matches!(part.name.as_str(), "w:t" | "w:delText") {
                    sub = format!(
                        r#"<{} xml:space="preserve">{}</{}>"#,
                        part.name,
                        escape_xml_text(chunk)?,
                        part.name
                    );
                }
                if groups.last().is_some_and(|(j, _)| *j == index) {
                    groups.last_mut().unwrap().1 += &sub
                } else {
                    groups.push((index, std::mem::take(&mut pending) + &sub))
                }
                offset += size;
                todo = &todo[size..];
            }
        }
        if groups.is_empty() {
            continue;
        }
        if groups.len() > 1 && old_pr.contains("<w:rPrChange") {
            return Err("cannot split a run containing a tracked formatting change".into());
        }
        let mut result = String::new();
        for (j, body) in groups {
            let model = &runs[j];
            let pr = if body.contains("necli-opaque=") && model.note_ref.is_none()
                || body.contains("necli-field=")
            {
                String::new()
            } else {
                merge_r_pr_model(old_pr, model, link)?
            };
            result += &format!("{}{pr}{body}</w:r>", &xml[r.start..r.open_end]);
        }
        edits.push((r.start..r.end, result));
    }
    let mut out = xml.to_owned();
    for (range, s) in edits.into_iter().rev() {
        out.replace_range(range, &s)
    }
    Ok(out)
}

fn mask_fields(xml: &str) -> Result<(String, Vec<(String, String)>), String> {
    let mut out = xml.to_owned();
    let mut fields = vec![];
    let mut spans = vec![];
    let mut active = None;
    let n = root(xml)?;
    for r in n.all_except("w:r", &["w:ruby", "w:txbxContent", "mc:Fallback"]) {
        for ch in r.named("w:fldChar") {
            match ch.attr("w:fldCharType") {
                Some("begin") => active = Some(r.start),
                Some("end") => {
                    let Some(start) = active.take() else { continue };
                    if start >= r.start {
                        continue;
                    }
                    let fragment = &xml[start..r.end];
                    let wrapper = root(&format!("<w:p>{fragment}</w:p>"))?;
                    if wrapper
                        .all("w:fldChar")
                        .iter()
                        .filter(|n| matches!(n.attr("w:fldCharType"), Some("begin" | "end")))
                        .count()
                        != 2
                    {
                        continue;
                    }
                    let instr = wrapper
                        .all("w:instrText")
                        .into_iter()
                        .map(XNode::text)
                        .collect::<Vec<_>>()
                        .join(" ");
                    let marker = if instr.split_whitespace().any(|v| v == "NUMPAGES") {
                        TOTAL_PAGES_MARK
                    } else if instr.split_whitespace().any(|v| v == "PAGE") {
                        "#"
                    } else {
                        continue;
                    };
                    let key = fields.len();
                    let replacement =
                        format!(r#"<w:r><w:t necli-field="{key}">{marker}</w:t></w:r>"#);
                    fields.push((replacement.clone(), fragment.to_owned()));
                    spans.push((start..r.end, replacement));
                }
                _ => {}
            }
        }
    }
    for (span, value) in spans.into_iter().rev() {
        out.replace_range(span, &value)
    }
    Ok((out, fields))
}
fn field_boundaries(xml: &str) -> Result<Vec<String>, String> {
    Ok(root(xml)?
        .all("w:fldChar")
        .into_iter()
        .filter(|n| matches!(n.attr("w:fldCharType"), Some("begin" | "separate" | "end")))
        .map(|n| n.raw(xml).to_owned())
        .collect())
}
fn patch_hf_para(
    original: &str,
    runs: &[Run],
    rich: bool,
    align: Option<&str>,
    page: &mut bool,
) -> Result<String, String> {
    let (mut masked, fields) = mask_fields(original)?;
    let before = field_boundaries(&masked)?;
    let mut rich_runs = runs.to_vec();
    let mut opaque = vec![];
    let desired = runs.iter().map(|r| r.text.as_str()).collect::<String>();
    let mut code = 0xf0000;
    if rich {
        for model in &mut rich_runs {
            let fragment = if let Some(m) = &model.math {
                m.get("omml").and_then(Value::as_str)
            } else if let Some(r) = &model.ruby {
                r.get("xml").and_then(Value::as_str)
            } else if let Some(note) = &model.note_ref {
                let id = value_text(note.get("id").unwrap_or(&Value::Null));
                let tag = if note.get("kind").and_then(Value::as_str) == Some("endnote") {
                    "w:endnoteReference"
                } else {
                    "w:footnoteReference"
                };
                root(&masked)?
                    .all(tag)
                    .into_iter()
                    .find(|n| n.attr("w:id") == Some(id.as_str()))
                    .map(|n| n.raw(&masked))
            } else {
                continue;
            };
            let raw = fragment
                .filter(|v| !v.is_empty() && masked.contains(v))
                .ok_or("header/footer rich content does not match the original")?;
            let marker = loop {
                let c = char::from_u32(code).ok_or("too many inline objects")?;
                code += 1;
                if !masked.contains(c) && !desired.contains(c) {
                    break c;
                }
            };
            let mut placeholder = format!(r#"<w:t necli-opaque="1">{marker}</w:t>"#);
            if model.math.is_some() {
                placeholder = format!("<w:r>{placeholder}</w:r>")
            }
            let styled = style_opaque(raw, model)?;
            masked = masked.replacen(raw, &placeholder, 1);
            opaque.push((placeholder, styled));
            model.text = marker.to_string();
        }
    }
    let desired = rich_runs
        .iter()
        .map(|r| r.text.as_str())
        .collect::<String>();
    let mut patched = patch_paragraph_texts(&masked, &desired, false)
        .ok_or("cannot safely edit header/footer paragraph")?;
    if rich && !rich_runs.is_empty() {
        patched = style_hf_runs(&patched, &rich_runs)?
    }
    let mut field_models = vec![];
    let mut cursor = 0;
    for node in root(&patched)?.all_except("w:r", &["w:ruby", "w:txbxContent", "mc:Fallback"]) {
        if let Some(id) = node.child("w:t").and_then(|n| n.num("necli-field")) {
            let mut next = 0;
            if let Some(model) = rich_runs.iter().find(|run| {
                next += run.text.len();
                cursor < next
            }) {
                field_models.push((id as usize, model.clone()));
            }
        }
        cursor += decoded(node.raw(&patched)).len();
    }
    if fields.iter().any(|(_, s)| s.contains(" PAGE ")) {
        *page = false
    }
    if *page || desired.contains(TOTAL_PAGES_MARK) {
        let mut edits = vec![];
        for t in root(&patched)?.all_except("w:t", &["w:ruby", "w:txbxContent", "mc:Fallback"]) {
            if t.attr("necli-field").is_some() || t.attr("necli-opaque").is_some() {
                continue;
            }
            let mut v = t.raw(&patched).to_string();
            let encoded = |name: &str| {
                format!(
                    r#"</w:t><w:fldChar w:fldCharType="begin"/><w:instrText xml:space="preserve"> {name} </w:instrText><w:fldChar w:fldCharType="separate"/><w:t>1</w:t><w:fldChar w:fldCharType="end"/><w:t xml:space="preserve">"#
                )
            };
            if let Some(at) = page_marker(&v).filter(|_| *page) {
                v.replace_range(at..at + 1, &encoded("PAGE"));
                *page = false
            }
            v = v.replace(TOTAL_PAGES_MARK, &encoded("NUMPAGES"));
            edits.push((t.start..t.end, v));
        }
        for (span, text) in edits.into_iter().rev() {
            patched.replace_range(span, &text)
        }
    }
    for (marker, fragment) in opaque {
        if !patched.contains(&marker) {
            return Err("cannot safely edit header/footer rich content".into());
        }
        patched = patched.replacen(&marker, &fragment, 1)
    }
    for (i, (marker, mut field)) in fields.into_iter().enumerate() {
        if rich {
            if let Some((_, model)) = field_models.iter().find(|(n, _)| *n == i) {
                let wrapped = format!("<w:p>{field}</w:p>");
                let mut model = model.clone();
                model.text = decoded(&wrapped);
                if !model.text.is_empty() {
                    let styled = style_hf_runs(&wrapped, &[model])?;
                    field = styled[5..styled.len() - 6].to_owned();
                }
            }
        }
        patched = patched.replacen(&marker, &field, 1);
    }
    let mut orig = before.iter().peekable();
    for tag in field_boundaries(&patched)? {
        if orig.peek() == Some(&&tag) {
            orig.next();
        }
    }
    if orig.peek().is_some() {
        return Err("cannot safely edit header/footer text across field boundaries".into());
    }
    let jc = alignment(align)?;
    if rich && !jc.is_empty() {
        let node = root(&patched)?;
        let pr = node.child("w:pPr");
        let updated = replace_child(
            pr.map_or("<w:pPr/>", |n| n.raw(&patched)),
            "w:jc",
            &jc,
            Some(""),
        )?;
        if let Some(p) = pr {
            patched.replace_range(p.start..p.end, &updated)
        } else {
            patched = insert_child(&patched, &updated, Some(""))?
        }
    }
    Ok(patched)
}
pub fn header_footer_part_xml(
    kind: &str,
    hf: &Value,
    watermark: Option<&str>,
    original: Option<&str>,
) -> Result<String, String> {
    hf_with_context(
        kind,
        hf,
        watermark,
        original,
        &mut RevisionContext::default(),
    )
}
fn hf_with_context(
    kind: &str,
    hf: &Value,
    watermark: Option<&str>,
    original: Option<&str>,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let name = if kind == "header" { "w:hdr" } else { "w:ftr" };
    let mut page = hf["pageNumber"] == true || hf["page_number"] == true;
    let paras = hf["paras"].as_array().filter(|p| !p.is_empty());
    let rich = paras.is_some();
    let mut rows = Vec::<(Option<&str>, Vec<Run>)>::new();
    if let Some(paras) = paras {
        for p in paras {
            let runs = p["runs"]
                .as_array()
                .into_iter()
                .flatten()
                .map(coerce_run)
                .collect::<Result<Vec<_>, _>>()?;
            rows.push((p["align"].as_str(), runs));
        }
        if page
            && !rows.iter().any(|(_, runs)| {
                runs.iter().any(|r| {
                    page_marker(&r.text).is_some()
                        && (original.is_none()
                            || (r.math.is_none() && r.ruby.is_none() && r.note_ref.is_none()))
                })
            })
        {
            rows.push((
                Some("center"),
                vec![Run {
                    text: "#".into(),
                    ..Default::default()
                }],
            ));
        }
    } else {
        let mut text = hf["text"].as_str().unwrap_or("").to_owned();
        if page && page_marker(&text).is_none() {
            if !text.is_empty() {
                text.push(' ');
            }
            text.push('#')
        }
        rows.push((
            Some("center"),
            vec![Run {
                text,
                ..Default::default()
            }],
        ));
    }
    let mut out = if let Some(orig) = original {
        expanded(orig)?
    } else {
        format!("{XML_DECL}<{name} {DOC_NS}{WATERMARK_NS}></{name}>")
    };
    if kind == "header" {
        if let Some(w) = watermark {
            out = patch_header_watermark(&out, w)?
        }
    }
    let n = root(&out)?;
    if n.name != name {
        return Err("malformed header/footer part".into());
    }
    let candidates = n
        .named("w:p")
        .filter(|p| {
            let x = p.raw(&out);
            !x.contains("NecliWatermark")
                && !x.contains("PowerPlusWaterMarkObject")
                && (!decoded(x).is_empty()
                    || ["w:drawing", "w:pict", "w:object"]
                        .iter()
                        .all(|tag| p.deep(tag).is_none()))
        })
        .collect::<Vec<_>>();
    let mut edits = vec![];
    for (i, p) in candidates.iter().enumerate() {
        let (align, runs) = rows
            .get(i)
            .map(|(a, r)| (*a, r.as_slice()))
            .unwrap_or((None, &[]));
        let needs_new_content = rich
            && runs.iter().any(|r| {
                r.link.as_ref().is_some_and(|link| {
                    let anchor = link
                        .get("href")
                        .and_then(Value::as_str)
                        .and_then(|s| s.strip_prefix('#'));
                    let id = link.get("rId").and_then(Value::as_str);
                    !p.all("w:hyperlink").iter().any(|n| {
                        if let Some(name) = anchor {
                            n.attr("w:anchor") == Some(name)
                        } else {
                            id.is_some() && n.attr("r:id") == id
                        }
                    })
                }) || (r.math.is_some() && p.deep("m:oMath").is_none())
                    || (r.ins.is_some() && p.deep("w:ins").is_none())
                    || (r.del_.is_some() && p.deep("w:del").is_none())
            });
        let s = if needs_new_content {
            if [
                "w:drawing",
                "w:pict",
                "w:object",
                "w:sdt",
                "w:bookmarkStart",
                "w:bookmarkEnd",
                "w:fldChar",
                "w:fldSimple",
                "w:ins",
                "w:del",
                "w:commentReference",
                "w:footnoteReference",
                "w:endnoteReference",
                "w:ruby",
                "m:oMath",
            ]
            .iter()
            .any(|k| p.deep(k).is_some())
            {
                return Err("cannot replace structured header/footer content safely".into());
            }
            fresh_hf_para(runs, align, &mut page, ctx, p.raw(&out))?
        } else {
            patch_hf_para(p.raw(&out), runs, rich, align, &mut page)?
        };
        edits.push((p.start..p.end, s));
    }
    for (r, s) in edits.into_iter().rev() {
        out.replace_range(r, &s)
    }
    let mut extra = String::new();
    for (align, runs) in rows.iter().skip(candidates.len()) {
        extra += &fresh_hf_para(runs, *align, &mut page, ctx, "<w:p/>")?
    }
    out = insert_child(&out, &extra, None)?;
    if page && !out.contains(" PAGE ") {
        let n = root(&out)?;
        if let Some(p) = n.named("w:p").find(|p| !decoded(p.raw(&out)).is_empty()) {
            let s = insert_child(p.raw(&out), &field_xml("PAGE"), None)?;
            out.replace_range(p.start..p.end, &s);
        };
    }
    Ok(out)
}

pub(super) const HF_KEYS: [(&str, &str, &str); 6] = [
    ("header", "header", "default"),
    ("footer", "footer", "default"),
    ("headerFirst", "header", "first"),
    ("footerFirst", "footer", "first"),
    ("headerEven", "header", "even"),
    ("footerEven", "footer", "even"),
];
fn plan_hf(
    parts: &mut Parts,
    rels: &mut String,
    opt: &Value,
    effective: &Value,
    ctx: &mut RevisionContext,
) -> Result<(String, String), String> {
    let mut seen = HashSet::new();
    let mut added = String::new();
    let mut defaults = String::new();
    for (key, kind, subtype) in HF_KEYS {
        let tag = format!("w:{kind}Reference");
        if let ("default", Some(id)) = (subtype, effective[key].as_str()) {
            let id = escape_xml_attr(id)?;
            defaults += &format!(r#"<{tag} w:type="default" r:id="{id}"/>"#);
        }
        let hf = &opt[key];
        let mark = if key == "header" {
            opt["watermark"].as_str()
        } else {
            None
        };
        if hf.is_null() && mark.is_none() {
            continue;
        }
        let path = if let Some(reference) = effective.get(key) {
            let err = format!("invalid {kind} reference: missing relationship");
            let id = reference.as_str().ok_or(&err)?;
            let rn = root(rels)?;
            let target = rn
                .named("Relationship")
                .find(|r| r.attr("Id") == Some(id))
                .and_then(|r| r.attr("Target"))
                .ok_or(err)?;
            let path = super::parse::resolve_part_target("word", target);
            if !parts.contains_key(&path) {
                return Err(format!("missing referenced header/footer part: {path}"));
            }
            path
        } else {
            if hf.is_null() && mark.unwrap_or("").is_empty() {
                continue;
            }
            let count = (1u64..)
                .find(|i| !parts.contains_key(&format!("word/{kind}{i}.xml")))
                .ok_or("too many headers/footers")?;
            let filename = format!("{kind}{count}.xml");
            let path = format!("word/{filename}");
            let rid = relationship(rels, kind, &filename)?;
            let entry = format!(r#"<{tag} w:type="{subtype}" r:id="{rid}"/>"#);
            added += &entry;
            if subtype == "default" {
                defaults += &entry;
            }
            add_type(
                parts,
                &format!("/{path}"),
                &format!(
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml"
                ),
                true,
            )?;
            path
        };
        if !seen.insert(path.clone()) {
            return Err(format!(
                "multiple header/footer edits target the same part: {path}"
            ));
        }
        let local = super::package::rel_path(&path);
        let mut links = text_part(parts, &local)?.unwrap_or("").to_owned();
        let mut model = hf.clone();
        prepare_links(&mut model, &mut links, &mut Default::default())?;
        let raw = text_part(parts, &path)?;
        let xml = if let Some(raw) = raw.filter(|_| hf.is_null()) {
            patch_header_watermark(raw, mark.unwrap_or(""))?
        } else {
            hf_with_context(kind, &model, mark, raw, ctx)?
        };
        if !links.is_empty() {
            parts.insert(local, links.into_bytes());
        }
        parts.insert(path, super::package::namespaces(xml)?.into_bytes());
    }
    Ok((added, defaults))
}

fn patch_style(up: &Value) -> Result<String, String> {
    let r = &up["rPr"];
    let mut rp = String::new();
    if let Some(f) = r["font"].as_str().filter(|v| !v.is_empty()) {
        let f = escape_xml_attr(f)?;
        rp += &format!(r#"<w:rFonts w:ascii="{f}" w:hAnsi="{f}" w:eastAsia="{f}"/>"#)
    }
    for (k, s) in [("bold", "b"), ("italic", "i"), ("strike", "strike")] {
        if r[k] == true {
            rp += &format!("<w:{s}/>")
        }
    }
    if let Some(c) = r["color"].as_str().filter(|v| !v.is_empty()) {
        rp += &format!(r#"<w:color w:val="{}"/>"#, escape_xml_attr(c)?)
    }
    if !r["sizeHalfPoints"].is_null() {
        let size = integer(&r["sizeHalfPoints"])
            .filter(|&i| i > 0)
            .ok_or("style sizeHalfPoints must be positive")?;
        rp += &format!(r#"<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>"#);
    }
    if r["underline"] == true {
        rp += r#"<w:u w:val="single"/>"#
    }
    let p = &up["pPr"];
    let mut pp = String::new();
    let mut attr = String::new();
    for (k, tag) in [("spaceBeforeTwips", "before"), ("spaceAfterTwips", "after")] {
        if !p[k].is_null() {
            attr += &format!(
                r#" w:{tag}="{}""#,
                integer(&p[k]).ok_or("invalid style spacing")?
            )
        }
    }
    if !p["lineSpacing"].is_null() {
        let line = (numeric(&p["lineSpacing"]).ok_or("invalid style lineSpacing")? * 240.)
            .round_ties_even() as i64;
        attr += &format!(r#" w:line="{line}" w:lineRule="auto""#);
    }
    if !attr.is_empty() {
        pp += &format!("<w:spacing{attr}/>")
    }
    pp += &alignment(p["align"].as_str())?;
    let ty = up["type"].as_str().unwrap_or("");
    if !matches!(ty, "paragraph" | "character" | "table" | "numbering") {
        return Err("style type must be paragraph, character, table, or numbering".into());
    }
    let id = escape_xml_attr(up["styleId"].as_str().ok_or("missing styleId")?)?;
    let name = escape_xml_attr(up["name"].as_str().ok_or("missing style name")?)?;
    let mut style = format!(
        r#"<w:style w:type="{ty}" w:styleId="{id}" w:customStyle="1"><w:name w:val="{name}"/>"#
    );
    if let Some(base) = up["basedOn"].as_str().filter(|s| !s.is_empty()) {
        style += &format!(r#"<w:basedOn w:val="{}"/>"#, escape_xml_attr(base)?)
    }
    style += "<w:qFormat/>";
    if !pp.is_empty() {
        style += &format!("<w:pPr>{pp}</w:pPr>")
    }
    if !rp.is_empty() {
        style += &format!("<w:rPr>{rp}</w:rPr>")
    }
    Ok(style + "</w:style>")
}
fn styles(
    parts: &mut Parts,
    rels: &mut String,
    blocks: &[Value],
    opt: &Value,
) -> Result<(), String> {
    let presets = blocks
        .iter()
        .filter(|b| matches!(b["kind"].as_str(), Some("table" | "tablePatch")))
        .filter_map(|b| {
            b["table"]["style"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
        })
        .collect::<std::collections::BTreeSet<_>>();
    let upserts = opt["styleUpserts"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    if upserts.is_empty() && presets.is_empty() {
        return Ok(());
    }
    let mut xml = expanded(
        &text_part(parts, "word/styles.xml")?
            .map(str::to_owned)
            .unwrap_or_else(|| format!("{XML_DECL}<w:styles {DOC_NS}/>")),
    )?;
    for up in upserts {
        let style = patch_style(up)?;
        let doc = root(&xml)?;
        let old = doc
            .named("w:style")
            .find(|c| c.attr("w:styleId") == up["styleId"].as_str());
        if let Some(c) = old {
            xml.replace_range(c.start..c.end, &style)
        } else {
            xml = insert_child(&xml, &style, None)?
        }
    }
    put_word_part(
        parts,
        rels,
        "styles",
        super::table_format::table_styles_xml(&xml, &presets)?,
    )
}
fn notes_and_sources(
    parts: &mut Parts,
    rels: &mut String,
    opt: &Value,
    document: &XNode,
) -> Result<(), String> {
    use super::{
        notes::build_notes_xml,
        sources::{build_sources_item_props_xml, build_sources_xml},
        theme::*,
    };
    for kind in ["footnote", "endnote"] {
        let filename = format!("{kind}s");
        let Some(notes) = opt[&filename].as_array() else {
            continue;
        };
        let mut items = notes
            .iter()
            .map(|n| super::models::NoteInfo {
                id: n.get("id").map(value_text).unwrap_or_default(),
                text: n["text"].as_str().unwrap_or("").into(),
                rich_paras: n["richParas"]
                    .as_array()
                    .or_else(|| n["rich_paras"].as_array())
                    .cloned(),
            })
            .collect::<Vec<_>>();
        let original = text_part(parts, &format!("word/{filename}.xml"))?;
        if let Some(xml) = original.filter(|_| !items.is_empty()) {
            for old in super::notes::parse_notes_xml(xml, kind)? {
                if let Some(index) = items.iter().position(|v| v.id == old.id) {
                    if notes[index].get("text").is_none() {
                        items[index].text = old.text;
                    }
                } else {
                    items.push(old);
                }
            }
        }
        let mut order = std::collections::HashMap::new();
        for anchor in document.all_except(
            &format!("w:{kind}Reference"),
            &["w:del", "w:moveFrom", "mc:Fallback"],
        ) {
            if let Some(id) = anchor.attr("w:id") {
                let num = order.len();
                order.entry(id).or_insert(num);
            }
        }
        items.sort_by_key(|note| order.get(note.id.as_str()).copied().unwrap_or(usize::MAX));
        let xml = build_notes_xml(kind, &items, original)?;
        put_word_part(parts, rels, &filename, xml)?;
    }
    if let Some(sources) = opt["sources"].as_array() {
        let mut items = Vec::new();
        for s in sources {
            let mut model = normalized(s);
            if !model.is_object() {
                return Err("source must be an object".into());
            }
            if model["type"].is_null() {
                model["type"] = json!("Misc")
            }
            for k in ["tag", "type", "author", "title", "year"] {
                if let Some(v) = model.get(k) {
                    model[k] = json!(value_text(v))
                }
            }
            items.push(serde_json::from_value(model).map_err(|e| e.to_string())?)
        }
        let current = parts.iter().find_map(|(path, data)| {
            path.strip_prefix("customXml/item")?
                .strip_suffix(".xml")?
                .parse::<u64>()
                .ok()?;
            std::str::from_utf8(data)
                .ok()?
                .contains("<b:Sources")
                .then_some(path.clone())
        });
        let xml = build_sources_xml(
            &items,
            current
                .as_deref()
                .map(|p| text_part(parts, p))
                .transpose()?
                .flatten(),
        )?;
        let path = if let Some(path) = current {
            path
        } else {
            let i = (1u64..)
                .find(|i| !parts.contains_key(&format!("customXml/item{i}.xml")))
                .ok_or("too many custom XML parts")?;
            let path = format!("customXml/item{i}.xml");
            let props = format!("itemProps{i}.xml");
            relationship(rels, "customXml", &format!("../{path}"))?;
            add_type(
                parts,
                &format!("/customXml/{props}"),
                "application/vnd.openxmlformats-officedocument.customXmlProperties+xml",
                true,
            )?;
            parts.insert(
                format!("customXml/{props}"),
                build_sources_item_props_xml().into_bytes(),
            );
            let mut rel = String::new();
            relationship(&mut rel, "customXmlProps", &props)?;
            parts.insert(
                format!("customXml/_rels/item{i}.xml.rels"),
                (XML_DECL.to_owned() + &rel).into_bytes(),
            );
            path
        };
        parts.insert(path, xml.into_bytes());
    }
    let fonts = opt["themeFonts"].as_object().filter(|o| !o.is_empty());
    let colors = opt["themeColors"].as_object().filter(|o| !o.is_empty());
    if fonts.is_some() || colors.is_some() {
        let xml = if let Some(old) = text_part(parts, THEME_PART_PATH)? {
            let mut xml = old.to_owned();
            if let Some(f) = fonts {
                xml = apply_theme_fonts(&xml, f)?
            }
            if let Some(c) = colors {
                xml = apply_theme_colors(&xml, c)?
            }
            xml
        } else {
            relationship(rels, "theme", "theme/theme1.xml")?;
            add_type(
                parts,
                &format!("/{THEME_PART_PATH}"),
                THEME_CONTENT_TYPE,
                true,
            )?;
            let default =
                json!({"major":"Times New Roman","minor":"Times New Roman","eastAsia":""});
            build_theme_xml(
                fonts.unwrap_or(default.as_object().unwrap()),
                colors.unwrap_or(&Default::default()),
            )?
        };
        parts.insert(THEME_PART_PATH.into(), xml.into_bytes());
    }
    Ok(())
}

fn revision_context(
    parts: &Parts,
    indexed: &std::collections::HashMap<i64, &super::models::Block>,
    blocks: &[Value],
    opt: &Value,
) -> Result<RevisionContext, String> {
    static RE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"<w:(?:ins|del|moveFrom|moveTo|pPrChange|rPrChange|tblPrChange|trPrChange|tcPrChange|sectPrChange)\b[^>]*\bw:id\s*=\s*['"](\d+)['"]"#).unwrap()
    });
    let mut ctx = RevisionContext::default();
    let mut ids = HashSet::new();
    let mut collect = |raw: &str| {
        for m in RE.captures_iter(raw) {
            ids.insert(m[1].to_owned());
        }
    };
    for (name, bytes) in parts {
        if name.starts_with("word/") && name.ends_with(".xml") && name != "word/document.xml" {
            collect(std::str::from_utf8(bytes).map_err(|e| e.to_string())?)
        }
    }
    for block in indexed.values().filter(|b| b.hidden) {
        collect(block.original_xml.as_deref().unwrap_or(""))
    }
    for block in blocks {
        if block["kind"] == "original" {
            if let Some(b) = block["docxIndex"].as_i64().and_then(|id| indexed.get(&id)) {
                collect(b.original_xml.as_deref().unwrap_or(""))
            }
        } else {
            collect(block["xml"].as_str().unwrap_or(""))
        }
        if !block["revision"]["id"].is_null() {
            ctx.reserve(&value_text(&block["revision"]["id"]))?
        }
        if block["table"].is_object() {
            visit_runs(&mut block["table"].clone(), &mut |run| {
                for key in ["ins", "del", "del_"] {
                    if !run[key]["id"].is_null() {
                        ctx.reserve(&value_text(&run[key]["id"]))?;
                    }
                }
                Ok(())
            })?;
        }
        if block["kind"] == "generated" {
            collect(block["block"]["sourceXml"].as_str().unwrap_or(""));
            let b = coerce_generated_block(&block["block"])?;
            collect(b.raw_p_pr.as_deref().unwrap_or(""));
            collect(b.p_pr_change.as_deref().unwrap_or(""));
            for r in &b.runs {
                collect(r.raw_r_pr.as_deref().unwrap_or(""));
                for (obj, key) in [(&r.math, "omml"), (&r.ruby, "xml")] {
                    if let Some(s) = obj
                        .as_ref()
                        .and_then(|o| o.get(key))
                        .and_then(Value::as_str)
                    {
                        collect(s)
                    }
                }
                for info in [r.ins.as_ref(), r.del_.as_ref()].into_iter().flatten() {
                    if let Some(id) = &info.id {
                        ctx.reserve(id)?
                    }
                }
            }
        }
    }
    for (key, _, _) in HF_KEYS {
        for para in opt[key]["paras"].as_array().into_iter().flatten() {
            for r in para["runs"].as_array().into_iter().flatten() {
                for k in ["ins", "del", "del_"] {
                    if !r[k]["id"].is_null() {
                        ctx.reserve(&value_text(&r[k]["id"]))?
                    }
                }
            }
        }
    }
    for id in ids {
        ctx.allocate_revision_id(Some(&id))?;
    }
    Ok(ctx)
}
fn wrap_revision(xml: &str, rev: &Value, ctx: &mut RevisionContext) -> Result<String, String> {
    let kind = rev["kind"].as_str().unwrap_or("");
    if !matches!(kind, "ins" | "del" | "moveFrom" | "moveTo") {
        return Err("revision kind must be ins, del, moveFrom, or moveTo".into());
    }
    let n = root(xml)?;
    if n.name == format!("w:{kind}") {
        return Ok(xml.to_owned());
    }
    if n.name != "w:p" {
        return Err("revision requires a paragraph or an existing revision wrapper".into());
    }
    let req = rev.get("id").filter(|id| !id.is_null()).map(value_text);
    let id = ctx.allocate_revision_id(req.as_deref())?;
    let author = escape_xml_attr(rev["author"].as_str().unwrap_or(""))?;
    let mut attr = format!(r#" w:id="{id}" w:author="{author}""#);
    if let Some(date) = rev["date"].as_str().filter(|d| !d.is_empty()) {
        attr += &format!(r#" w:date="{}""#, escape_xml_attr(date)?)
    }
    let mut out = expanded(xml)?;
    let n = root(&out)?;
    let start = n.child("w:pPr").map_or(n.open_end, |pr| pr.end);
    let end = out.rfind("</w:p>").ok_or("invalid paragraph")?;
    if start > end {
        return Err("invalid paragraph properties".into());
    }
    let mut body = out[start..end].to_owned();
    if matches!(kind, "del" | "moveFrom") {
        static DEL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<(/?)w:t([\s>])").unwrap());
        body = DEL.replace_all(&body, "<${1}w:delText${2}").into_owned();
    }
    out.replace_range(start..end, &format!("<w:{kind}{attr}>{body}</w:{kind}>"));
    Ok(out)
}
fn clear_ink(parts: &mut Parts, rels: &mut String) -> Result<(), String> {
    static PATH: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:word/)?media/necliink\d+\.png$").unwrap());
    parts.retain(|name, _| !PATH.is_match(name));
    if !rels.is_empty() {
        let n = root(rels)?;
        for r in n
            .named("Relationship")
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
        {
            if r.attr("Target").is_some_and(|p| PATH.is_match(p)) {
                rels.replace_range(r.start..r.end, "")
            }
        }
    }
    Ok(())
}
fn apply_inks(
    parts: &mut Parts,
    rels: &mut String,
    xml: &str,
    items: &[Value],
    i: usize,
    seq: &mut u64,
    id: &mut i64,
) -> Result<String, String> {
    use super::ink::{
        anchored_ink_run_xml, inject_ink_runs_into_paragraph, strip_ink_runs, INK_MEDIA_PREFIX,
    };
    let raw = strip_ink_runs(xml);
    if root(&raw)?.name != "w:p" {
        return Ok(raw);
    }
    let mut runs = String::new();
    for item in items
        .iter()
        .filter(|v| v["blockIndex"].as_u64() == Some(i as u64))
    {
        let name = format!("media/{INK_MEDIA_PREFIX}{seq}.png");
        let bytes = STANDARD
            .decode(item["base64"].as_str().ok_or("missing ink data")?)
            .map_err(|e| e.to_string())?;
        let rid = relationship(rels, "image", &name)?;
        parts.insert(format!("word/{name}"), bytes);
        add_type(parts, "png", "image/png", false)?;
        *id = id.checked_add(1).ok_or("too many drawings")?;
        runs += &anchored_ink_run_xml(item, &rid, *id)?;
        *seq += 1;
    }
    if runs.is_empty() {
        Ok(raw)
    } else {
        Ok(inject_ink_runs_into_paragraph(&raw, &runs).unwrap_or(raw))
    }
}
