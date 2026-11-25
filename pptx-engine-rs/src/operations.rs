use crate::archive::{relative, PptxArchive, Relationship};
use crate::serialize;
use crate::xml::{self, number, str_};
use base64::Engine;
use serde_json::{json, Value};
use std::fs;

fn index(op: &Value) -> Result<usize, String> {
    op["slide_index"]
        .as_u64()
        .map(|n| n as usize)
        .ok_or("slide_index must be non-negative integer".into())
}
fn slide(deck: &mut Value, idx: usize) -> Result<&mut Value, String> {
    let count = deck["slides"].as_array().map_or(0, Vec::len);
    deck["slides"]
        .as_array_mut()
        .and_then(|list| list.get_mut(idx))
        .ok_or(format!(
            "slide_index {idx} is outside [0, {}]",
            count.saturating_sub(1)
        ))
}
fn walk_mut<'a>(objects: &'a mut [Value], id: &str) -> Option<&'a mut Value> {
    for object in objects {
        if object["id"] == id {
            return Some(object);
        }
        if let Some(children) = object["children"].as_array_mut() {
            if let Some(node) = walk_mut(children, id) {
                return Some(node);
            }
        }
    }
    None
}
fn element_mut<'a>(
    deck: &'a mut Value,
    slide_index: usize,
    id: &str,
) -> Result<&'a mut Value, String> {
    walk_mut(
        slide(deck, slide_index)?["elements"]
            .as_array_mut()
            .ok_or("elements missing")?,
        id,
    )
    .ok_or(format!("element {id} was not found on slide {slide_index}"))
}
fn next_element(slide: &Value) -> i64 {
    fn max_id(children: &Value) -> i64 {
        let mut value = 1;
        if let Some(list) = children.as_array() {
            for e in list {
                value = value.max(
                    e["id"]
                        .as_str()
                        .and_then(|s| s.parse::<i64>().ok())
                        .unwrap_or(0),
                );
                value = value.max(max_id(&e["children"]));
            }
        }
        value
    }
    max_id(&slide["elements"]) + 1
}
fn insert_element(
    deck: &mut Value,
    index: usize,
    mut element: Value,
    name: Option<&str>,
) -> Result<String, String> {
    let slide = slide(deck, index)?;
    let id = next_element(slide).to_string();
    element["id"] = json!(id);
    let kind = element["type"].as_str().unwrap_or("shape");
    let display = match kind {
        "text" => "Text",
        "shape" => "Shape",
        "picture" => "Picture",
        "table" => "Table",
        "group" => "Group",
        _ => "Element",
    };
    element["name"] = json!(name
        .map(ToOwned::to_owned)
        .unwrap_or_else(|| format!("{display} {id}")));
    slide["elements"]
        .as_array_mut()
        .ok_or("elements missing")?
        .push(element);
    slide["structure_dirty"] = json!(true);
    Ok(id)
}
// Python's str(value) for JSON table cells, including nested list/dict repr.
fn python_quote(value: &str) -> String {
    let quote = if value.contains('\'') && !value.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut text = String::new();
    text.push(quote);
    for ch in value.chars() {
        match ch {
            '\\' => text.push_str("\\\\"),
            '\n' => text.push_str("\\n"),
            '\r' => text.push_str("\\r"),
            '\t' => text.push_str("\\t"),
            '\u{000C}' => text.push_str("\\x0c"),
            '\u{000B}' => text.push_str("\\x0b"),
            c if c == quote => {
                text.push('\\');
                text.push(c);
            }
            c if c.is_control() => text.push_str(&format!("\\x{:02x}", c as u32)),
            c => text.push(c),
        }
    }
    text.push(quote);
    text
}
fn python_repr(value: &Value) -> String {
    match value {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Number(v) => v.to_string(),
        Value::String(s) => python_quote(s),
        Value::Array(items) => format!(
            "[{}]",
            items.iter().map(python_repr).collect::<Vec<_>>().join(", ")
        ),
        Value::Object(items) => format!(
            "{{{}}}",
            items
                .iter()
                .map(|(k, v)| format!("{}: {}", python_quote(k), python_repr(v)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}
fn python_str(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        _ => python_repr(value),
    }
}

fn from_text(txt: &str, style: &Value) -> Value {
    let mut body = xml::text_body(txt);
    for key in [
        "bold",
        "italic",
        "underline",
        "strike",
        "font_size",
        "font_family",
        "color",
    ] {
        if !style[key].is_null() {
            body["paragraphs"][0]["runs"][0][key] = style[key].clone()
        }
    }
    body["paragraphs"][0]["align"] = style["align"].clone();
    body
}
// Python's re.sub replacement syntax is not a literal string. In particular,
// \n, \\, and \g<0> have meaning, even when the search term is escaped.
#[derive(Clone)]
enum ReplacementPart {
    Literal(String),
    Match,
}

fn parse_replacement(template: &str) -> Result<Vec<ReplacementPart>, String> {
    let mut chars = template.chars().peekable();
    let mut result = Vec::new();
    let mut literal = String::new();
    while let Some(ch) = chars.next() {
        if ch != '\\' {
            literal.push(ch);
            continue;
        }
        let next = chars.next().ok_or("bad escape (end of replacement)")?;
        match next {
            'n' => literal.push('\n'),
            'r' => literal.push('\r'),
            't' => literal.push('\t'),
            'f' => literal.push('\u{000C}'),
            'v' => literal.push('\u{000B}'),
            'a' => literal.push('\u{0007}'),
            '\\' => literal.push('\\'),
            'g' => {
                if chars.next() != Some('<') {
                    return Err("missing < in group name".into());
                }
                let mut name = String::new();
                loop {
                    match chars.next() {
                        Some('>') => break,
                        Some(c) => name.push(c),
                        None => return Err("missing > in group name".into()),
                    }
                }
                if name != "0" {
                    return Err(format!("invalid group reference: {name}"));
                }
                if !literal.is_empty() {
                    result.push(ReplacementPart::Literal(std::mem::take(&mut literal)));
                }
                result.push(ReplacementPart::Match);
            }
            '0'..='7' => {
                let mut digits = next.to_digit(8).unwrap();
                let mut count = 1;
                while count < 3 && chars.peek().is_some_and(|c| matches!(c, '0'..='7')) {
                    digits = digits * 8 + chars.next().unwrap().to_digit(8).unwrap();
                    count += 1;
                }
                if next != '0' && count < 3 {
                    return Err(format!("invalid group reference: {next}"));
                }
                let val = char::from_u32(digits).ok_or("invalid octal escape")?;
                if digits > 255 {
                    return Err("octal escape outside of range 0-0o377".into());
                }
                literal.push(val);
            }
            '8' | '9' => return Err(format!("invalid group reference: {next}")),
            c if c.is_ascii_alphabetic() => return Err(format!("bad escape \\{c}")),
            c => {
                literal.push('\\');
                literal.push(c);
            }
        }
    }
    if !literal.is_empty() {
        result.push(ReplacementPart::Literal(literal));
    }
    Ok(result)
}

fn replace_text(el: &mut Value, re: &regex::Regex, replacement: &[ReplacementPart]) -> usize {
    let mut count = 0;
    let replace_body = |body: &mut Value| -> usize {
        let mut hits = 0;
        // Indexing a serde_json::Value mutably creates missing fields. A
        // textless picture/shape must not acquire a fabricated text body when
        // replace_all visits it: duplicate_slide(clear_text) would later mark
        // that picture dirty and rewrite its unrelated OOXML properties.
        if let Some(paras) = body.get_mut("paragraphs").and_then(Value::as_array_mut) {
            for p in paras {
                if let Some(runs) = p["runs"].as_array_mut() {
                    for run in runs {
                        let original = run["text"].as_str().unwrap_or("").to_string();
                        let matches = re.find_iter(&original).count();
                        if matches > 0 {
                            run["text"] = json!(re
                                .replace_all(&original, |caps: &regex::Captures| {
                                    let mut result = String::new();
                                    for fragment in replacement {
                                        match fragment {
                                            ReplacementPart::Literal(s) => result.push_str(s),
                                            ReplacementPart::Match => {
                                                result.push_str(caps.get(0).unwrap().as_str())
                                            }
                                        }
                                    }
                                    result
                                })
                                .to_string());
                            hits += matches;
                        }
                    }
                }
            }
        }
        hits
    };
    count += replace_body(&mut el["text"]);
    if let Some(rows) = el["rows"].as_array_mut() {
        for row in rows {
            for cell in row.as_array_mut().into_iter().flatten() {
                count += replace_body(&mut cell["text"]);
            }
        }
    }
    if let Some(children) = el["children"].as_array_mut() {
        for child in children {
            count += replace_text(child, re, replacement)
        }
    }
    if count > 0 {
        el["dirty"] = json!(true)
    }
    count
}
fn update_bg(slide: &mut Value, colour: &str) -> Result<(), String> {
    slide["background"] = json!({"type":"solid","color":colour});
    let background = format!(
        "<p:bg><p:bgPr><a:solidFill>{}</a:solidFill><a:effectLst/></p:bgPr></p:bg>",
        serialize::col(colour)
    );
    let raw = slide["body_prefix"]
        .as_str()
        .ok_or("slide body prefix missing")?;
    let re = regex::Regex::new(r"(?s)<p:bg(?:\s[^>]*)?>.*?</p:bg>").map_err(|e| e.to_string())?;
    let updated = if re.is_match(raw) {
        re.replace(raw, background).to_string()
    } else {
        let csld = regex::Regex::new(r"<p:cSld\b[^>]*>").map_err(|e| e.to_string())?;
        let match_ = csld.find(raw).ok_or("p:cSld root missing")?;
        let mut result = raw.to_owned();
        result.insert_str(match_.end(), &background);
        result
    };
    slide["body_prefix"] = json!(updated);
    slide["structure_dirty"] = json!(true);
    Ok(())
}
fn update_hidden(slide: &mut Value, hidden: bool) -> Result<(), String> {
    let raw = slide["body_prefix"]
        .as_str()
        .ok_or("slide prefix missing")?;
    let re = regex::Regex::new(r#"<p:sld\b[^>]*>"#).map_err(|e| e.to_string())?;
    let found = re.find(raw).ok_or("slide root not found")?;
    let stripped = regex::Regex::new(r#"\s+show="[^"]*""#)
        .unwrap()
        .replace(found.as_str(), "")
        .to_string();
    let new = if hidden {
        stripped.replacen("<p:sld", "<p:sld show=\"0\"", 1)
    } else {
        stripped
    };
    let mut result = raw.to_owned();
    result.replace_range(found.range(), &new);
    slide["body_prefix"] = json!(result);
    slide["structure_dirty"] = json!(true);
    Ok(())
}
fn image(
    archive: &mut PptxArchive,
    slide_path: &str,
    op: &Value,
) -> Result<(String, String), String> {
    let (data, extension) = if let Some(file) = op["image_path"].as_str() {
        // Match pathlib.Path(image_path).suffix: periods in parent directories
        // do not count as a file extension. A suffixless file falls back to
        // the caller-provided extension, or to PNG.
        let ext = std::path::Path::new(file)
            .extension()
            .and_then(|ext| ext.to_str())
            .filter(|ext| !ext.is_empty())
            .unwrap_or_else(|| op["extension"].as_str().unwrap_or("png"));
        (fs::read(file).map_err(|e| e.to_string())?, ext.to_owned())
    } else {
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(
                op["data_base64"]
                    .as_str()
                    .ok_or("add_picture requires image_path or data_base64")?,
            )
            .map_err(|e| e.to_string())?;
        (bytes, str_(op, "extension", "png"))
    };
    let ext = extension.trim_start_matches('.').to_ascii_lowercase();
    let ext = if ext.is_empty() {
        "png".to_owned()
    } else {
        ext
    };
    // Python accepts arbitrary extension names, including formats such as
    // AVIF, HEIC and ICO. Restrict only unsafe package-path characters.
    if ext.len() > 64
        || !ext
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '_' || ch == '-')
    {
        return Err(format!("invalid image extension: {ext}"));
    }
    let mut seq = 1;
    while archive
        .parts
        .contains_key(&format!("ppt/media/image{seq}.{ext}"))
    {
        seq += 1
    }
    let media = format!("ppt/media/image{seq}.{ext}");
    archive.put(&media, data);
    // Matches Python mimetypes.types_map for common image extensions,
    // falling back to image/<extension> for unknown formats.
    let mime = match ext.as_str() {
        "jpg" | "jpeg" | "jpe" => "image/jpeg".to_owned(),
        "png" => "image/png".to_owned(),
        "ico" => "image/vnd.microsoft.icon".to_owned(),
        "svg" => "image/svg+xml".to_owned(),
        "tif" | "tiff" => "image/tiff".to_owned(),
        "bmp" => "image/x-ms-bmp".to_owned(),
        "webp" => "image/webp".to_owned(),
        other => format!("image/{other}"),
    };
    archive.ensure_extension(&ext, &mime)?;
    let mut rels = archive.rels(slide_path)?;
    let next = rels
        .iter()
        .filter_map(|r| r.id.strip_prefix("rId")?.parse::<u64>().ok())
        .max()
        .unwrap_or(0)
        + 1;
    let rid = format!("rId{next}");
    rels.push(Relationship {
        id: rid.clone(),
        kind: format!("{}/image", crate::xml::R),
        target: relative(slide_path, &media),
        mode: None,
    });
    archive.set_rels(slide_path, &rels);
    Ok((media, rid))
}
fn delete_nested(list: &mut Vec<Value>, id: &str) -> bool {
    let len = list.len();
    list.retain(|e| e["id"] != id);
    if list.len() != len {
        return true;
    }
    for child in list {
        if let Some(els) = child["children"].as_array_mut() {
            if delete_nested(els, id) {
                child["dirty"] = json!(true);
                return true;
            }
        }
    }
    false
}
pub fn apply_one(archive: &mut PptxArchive, deck: &mut Value, op: &Value) -> Result<Value, String> {
    let name = op["op"].as_str().ok_or("operation.op required")?;
    if name == "set_slide_size" {
        let cx = number(op, "cx", 0);
        let cy = number(op, "cy", 0);
        archive.set_slide_size(cx, cy)?;
        deck["size"] = json!({"cx":cx,"cy":cy});
        return Ok(json!({"op":name,"cx":cx,"cy":cy}));
    }
    if name == "replace_all" {
        let search = op["search"].as_str().ok_or("replace_all.search required")?;
        if search.is_empty() {
            return Err("replace_all search cannot be empty".into());
        }
        let replacement = parse_replacement(op["replacement"].as_str().unwrap_or(""))?;
        let re = regex::RegexBuilder::new(&regex::escape(search))
            .case_insensitive(!xml::flag(op, "case_sensitive", true))
            .build()
            .map_err(|e| e.to_string())?;
        let mut count = 0;
        for slide in deck["slides"].as_array_mut().ok_or("slides missing")? {
            if let Some(objects) = slide["elements"].as_array_mut() {
                for object in objects {
                    count += replace_text(object, &re, &replacement)
                }
            }
        }
        return Ok(json!({"op":name,"replacements":count}));
    }
    if name == "move_slide" {
        let from = op["from_index"].as_u64().ok_or("from_index required")? as usize;
        let to = op["to_index"].as_u64().ok_or("to_index required")? as usize;
        archive.move_slide(from, to)?;
        let deck_slides = deck["slides"].as_array_mut().ok_or("slides missing")?;
        let entry = deck_slides.remove(from);
        deck_slides.insert(to, entry);
        return Ok(json!({"op":name,"from_index":from,"to_index":to}));
    }
    let idx = index(op)?;
    match name {
        "insert_blank_slide" => {
            let positions = deck["slides"].as_array().ok_or("slides missing")?.len();
            if idx > positions {
                return Err("slide insertion index out of range".into());
            }
            // The Python API inserts a slide at index by cloning the document's
            // first compatible layout, not by copying the visible objects.
            let after = if idx == 0 { 0 } else { idx - 1 };
            let path = archive.append_slide(after, None)?;
            let template = PptxArchive::blank()?.xml("ppt/slides/slide1.xml")?;
            archive.put(&path, template);
            let model = crate::model::parse_slide(archive, &path, &crate::model::theme(archive))?;
            if idx == 0 {
                archive.move_slide(1, 0)?;
            }
            deck["slides"].as_array_mut().unwrap().insert(idx, model);
            let slide_index = idx;
            Ok(json!({"op":name,"slide_index":slide_index,"path":path}))
        }
        "duplicate_slide" => {
            let path = slide(deck, idx)?["path"]
                .as_str()
                .ok_or("slide path missing")?
                .to_owned();
            let new = archive.append_slide(idx, Some(&path))?;
            let mut model = slide(deck, idx)?.clone();
            model["path"] = json!(new.clone());
            if xml::flag(op, "clear_text", false) {
                fn clear(items: &mut [Value]) {
                    for item in items {
                        let mut changed = false;
                        if item["text"].is_object() {
                            item["text"]["paragraphs"] = json!([{"runs":[{"text":""}]}]);
                            changed = true;
                        }
                        if let Some(rows) = item["rows"].as_array_mut() {
                            for row in rows {
                                for cell in row.as_array_mut().into_iter().flatten() {
                                    if cell["text"].is_object() {
                                        cell["text"]["paragraphs"] =
                                            json!([{"runs":[{"text":""}]}]);
                                        changed = true;
                                    }
                                }
                            }
                        }
                        if changed {
                            item["dirty"] = json!(true);
                        }
                        if let Some(children) = item["children"].as_array_mut() {
                            clear(children)
                        }
                    }
                }
                if let Some(items) = model["elements"].as_array_mut() {
                    clear(items)
                }
            }
            deck["slides"]
                .as_array_mut()
                .unwrap()
                .insert(idx + 1, model);
            Ok(json!({"op":name,"slide_index":idx+1,"path":new}))
        }
        "delete_slide" => {
            let path = archive.remove_slide(idx)?;
            deck["slides"]
                .as_array_mut()
                .ok_or("slides missing")?
                .remove(idx);
            Ok(json!({"op":name,"path":path}))
        }
        "set_slide_background" => {
            update_bg(
                slide(deck, idx)?,
                op["color"].as_str().ok_or("background color required")?,
            )?;
            Ok(json!({"op":name,"slide_index":idx}))
        }
        "set_slide_hidden" => {
            let hidden = xml::flag(op, "hidden", true);
            update_hidden(slide(deck, idx)?, hidden)?;
            Ok(json!({"op":name,"slide_index":idx}))
        }
        "add_shape" | "add_text" | "add_picture" | "add_table" => {
            let path = slide(deck, idx)?["path"]
                .as_str()
                .ok_or("slide path missing")?
                .to_owned();
            let kind = match name {
                "add_shape" => "shape",
                "add_text" => "text",
                "add_picture" => "picture",
                _ => "table",
            };
            let mut el = xml::default_element("0", kind, "", xml::transform_from(&op["transform"]));
            match kind {
                "shape" => {
                    el["preset_geometry"] = json!(op["shape"].as_str().unwrap_or("rect"));
                    el["fill"] = if op["fill"].is_object() {
                        op["fill"].clone()
                    } else {
                        json!({"type":"solid","color":"#FFFFFF"})
                    };
                    el["stroke"] = op["stroke"].clone();
                    if let Some(value) = op["text"].as_str() {
                        el["text"] = xml::text_body(value)
                    }
                }
                "text" => {
                    el["fill"] = json!({"type":"none"});
                    el["text"] = from_text(op["text"].as_str().unwrap_or(""), &op["style"])
                }
                "picture" => {
                    let (media, rid) = image(archive, &path, op)?;
                    el["media_ref"] = json!(media);
                    el["media_r_id"] = json!(rid);
                    el["fill"] = json!({"type":"none"});
                }
                "table" => {
                    let rows = op["rows"].as_array().cloned().unwrap_or_default();
                    let col_count = rows
                        .iter()
                        .filter_map(Value::as_array)
                        .map(Vec::len)
                        .max()
                        .unwrap_or(1)
                        .max(1);
                    let widths = op["col_widths"]
                        .as_array()
                        .filter(|v| !v.is_empty())
                        .cloned()
                        .unwrap_or_else(|| {
                            vec![
                                json!(number(&op["transform"], "cx", 5000000) / col_count as i64);
                                col_count
                            ]
                        });
                    let heights = op["row_heights"]
                        .as_array()
                        .filter(|v| !v.is_empty())
                        .cloned()
                        .unwrap_or_else(|| {
                            vec![
                                json!(
                                    number(&op["transform"], "cy", 2000000)
                                        / rows.len().max(1) as i64
                                );
                                rows.len().max(1)
                            ]
                        });
                    let mut cells = Vec::new();
                    for row in rows {
                        cells.push(json!(row
                            .as_array()
                            .into_iter()
                            .flatten()
                            .map(|v| json!({"text":xml::text_body(&python_str(v))}))
                            .collect::<Vec<_>>()))
                    }
                    el["col_widths"] = json!(widths);
                    el["row_heights"] = json!(heights);
                    el["rows"] = json!(cells);
                }
                _ => {}
            }
            let id = insert_element(deck, idx, el, op["name"].as_str())?;
            if kind == "picture" {
                let element = element_mut(deck, idx, &id)?;
                Ok(json!({"op":name,"element_id":id,"media_ref":element["media_ref"]}))
            } else {
                Ok(json!({"op":name,"element_id":id}))
            }
        }
        "delete_element" => {
            let id = op["element_id"].as_str().ok_or("element_id required")?;
            let sl = slide(deck, idx)?;
            let deleted =
                delete_nested(sl["elements"].as_array_mut().ok_or("elements missing")?, id);
            if deleted {
                sl["structure_dirty"] = json!(true)
            }
            Ok(json!({"op":name,"deleted":deleted}))
        }
        "group" => {
            let ids = op["element_ids"]
                .as_array()
                .ok_or("element_ids required")?
                .iter()
                .filter_map(Value::as_str)
                .map(ToOwned::to_owned)
                .collect::<Vec<_>>();
            if ids.len() < 2 {
                return Err("group requires at least two elements".into());
            }
            let sl = slide(deck, idx)?;
            let elements = sl["elements"].as_array().ok_or("elements missing")?;
            let selected = elements
                .iter()
                .filter(|e| ids.iter().any(|id| e["id"] == id.as_str()))
                .cloned()
                .collect::<Vec<_>>();
            if selected.len() != ids.len() {
                return Err("group element not found or not top-level".into());
            }
            let x = selected
                .iter()
                .map(|e| number(&e["transform"]["offset"], "x", 0))
                .min()
                .unwrap_or(0);
            let y = selected
                .iter()
                .map(|e| number(&e["transform"]["offset"], "y", 0))
                .min()
                .unwrap_or(0);
            let mx = selected
                .iter()
                .map(|e| {
                    number(&e["transform"]["offset"], "x", 0)
                        + number(&e["transform"]["offset"], "cx", 0)
                })
                .max()
                .unwrap_or(x);
            let my = selected
                .iter()
                .map(|e| {
                    number(&e["transform"]["offset"], "y", 0)
                        + number(&e["transform"]["offset"], "cy", 0)
                })
                .max()
                .unwrap_or(y);
            let mut group = xml::default_element(
                &next_element(sl).to_string(),
                "group",
                op["name"].as_str().unwrap_or("Group"),
                xml::transform_from(&json!({"x":x,"y":y,"cx":mx-x,"cy":my-y})),
            );
            if op["name"].is_null() {
                group["name"] = json!(format!("Group {}", group["id"].as_str().unwrap_or("0")));
            }
            group["children"] = json!(selected.clone());
            group["child_offset"] = json!({"x":x,"y":y,"cx":mx-x,"cy":my-y});
            let id = group["id"].as_str().unwrap().to_string();
            let mut new = Vec::new();
            let mut inserted = false;
            for element in sl["elements"].as_array().unwrap() {
                if ids.iter().any(|a| element["id"] == a.as_str()) {
                    if !inserted {
                        new.push(group.clone());
                        inserted = true
                    }
                } else {
                    new.push(element.clone())
                }
            }
            sl["elements"] = json!(new);
            sl["structure_dirty"] = json!(true);
            Ok(
                json!({"op":name,"element_id":id,"children":selected.iter().map(|e|e["id"].clone()).collect::<Vec<_>>()}),
            )
        }
        "ungroup" => {
            let id = op["element_id"].as_str().ok_or("element_id required")?;
            let sl = slide(deck, idx)?;
            let mut out = Vec::new();
            let mut children = Vec::new();
            let mut found = false;
            for el in sl["elements"].as_array().ok_or("elements missing")? {
                if el["id"] == id && el["type"] == "group" {
                    children = el["children"].as_array().cloned().unwrap_or_default();
                    out.extend(children.clone());
                    found = true;
                } else {
                    out.push(el.clone())
                }
            }
            if !found {
                return Err(format!("group {id} not found"));
            }
            sl["elements"] = json!(out);
            sl["structure_dirty"] = json!(true);
            Ok(
                json!({"op":name,"element_ids":children.iter().map(|e|e["id"].clone()).collect::<Vec<_>>()}),
            )
        }
        _ => {
            let id = op["element_id"].as_str().ok_or("element_id required")?;
            let el = element_mut(deck, idx, id)?;
            match name {
                "set_text" => {
                    let text = op["text"].as_str().unwrap_or("");
                    if !el["text"].is_object() {
                        if !matches!(el["type"].as_str(), Some("shape" | "text")) {
                            return Err(format!("element {id} has no editable text"));
                        }
                        el["text"] = xml::text_body("");
                    }
                    if xml::flag(op, "replace_all", true) {
                        el["text"]["paragraphs"] = json!([{"runs":[{"text":text}]}]);
                    } else {
                        if el["text"]["paragraphs"][0]["runs"][0].is_object() {
                            el["text"]["paragraphs"][0]["runs"][0]["text"] = json!(text);
                        } else {
                            el["text"]["paragraphs"] = json!([{"runs":[{"text":text}]}]);
                        }
                    }
                }
                "transform" | "set_transform" => {
                    if !matches!(
                        el["type"].as_str(),
                        Some("shape" | "text" | "picture" | "group" | "table")
                    ) {
                        return Err(format!("element {id} does not support transforms"));
                    }
                    let patch = &op["patch"];
                    for field in ["x", "y", "cx", "cy"] {
                        if !patch[field].is_null() {
                            el["transform"]["offset"][field] = patch[field].clone()
                        }
                    }
                    for field in ["rot", "flip_h", "flip_v"] {
                        if !patch[field].is_null() {
                            el["transform"][field] = patch[field].clone()
                        }
                    }
                }
                "set_fill" => {
                    if !matches!(el["type"].as_str(), Some("shape" | "text" | "picture")) {
                        return Err(format!("element {id} does not support fill edits"));
                    }
                    el["fill"] = op["fill"].clone()
                }
                "set_stroke" => {
                    if !matches!(el["type"].as_str(), Some("shape" | "text" | "picture")) {
                        return Err(format!("element {id} does not support stroke edits"));
                    }
                    el["stroke"] = op["stroke"].clone()
                }
                "set_font" => {
                    if !el["text"].is_object() {
                        return Err("element has no text".into());
                    }
                    for p in el["text"]["paragraphs"]
                        .as_array_mut()
                        .ok_or("paragraphs missing")?
                    {
                        for r in p["runs"].as_array_mut().ok_or("runs missing")? {
                            for key in [
                                "font_size",
                                "font_family",
                                "color",
                                "bold",
                                "italic",
                                "underline",
                                "strike",
                            ] {
                                if let Some(value) = op["patch"].get(key) {
                                    r[key] = value.clone()
                                }
                            }
                        }
                    }
                }
                "set_paragraph_format" => {
                    if !el["text"].is_object() {
                        return Err("element has no text".into());
                    }
                    let list = el["text"]["paragraphs"]
                        .as_array_mut()
                        .ok_or("paragraphs missing")?;
                    let indexes = op["paragraph_indices"]
                        .as_array()
                        .map(|a| {
                            a.iter()
                                .filter_map(Value::as_u64)
                                .map(|v| v as usize)
                                .collect::<Vec<_>>()
                        })
                        .unwrap_or_else(|| (0..list.len()).collect());
                    for i in indexes {
                        let p = list.get_mut(i).ok_or("paragraph index out of range")?;
                        for key in [
                            "align",
                            "level",
                            "line_height",
                            "line_exact",
                            "space_before",
                            "space_after",
                            "mar_l",
                            "indent",
                        ] {
                            if let Some(v) = op["patch"].get(key) {
                                p[key] = v.clone()
                            }
                        }
                    }
                }
                "edit_table_cell" => {
                    if el["type"] != "table" {
                        return Err("element is not a table".into());
                    }
                    let row = op["row"].as_u64().ok_or("row required")? as usize;
                    let col = op["column"].as_u64().ok_or("column required")? as usize;
                    if row >= el["row_heights"].as_array().map_or(0, Vec::len)
                        || col >= el["col_widths"].as_array().map_or(0, Vec::len)
                    {
                        return Err("table row or column out of bounds".into());
                    }
                    let rows = el["rows"].as_array_mut().ok_or("rows missing")?;
                    while rows.len() <= row {
                        rows.push(json!([]))
                    }
                    let cells = rows[row].as_array_mut().ok_or("cells missing")?;
                    while cells.len() <= col {
                        cells.push(json!({"text":xml::text_body("")}))
                    }
                    cells[col]["text"] = xml::text_body(op["text"].as_str().unwrap_or(""));
                }
                "set_picture_crop" => {
                    if el["type"] != "picture" {
                        return Err("set_picture_crop applies only to pictures".into());
                    }
                    el["src_rect"] = op["src_rect"].clone();
                }
                "set_picture_opacity" => {
                    if el["type"] != "picture" {
                        return Err("set_picture_opacity applies only to pictures".into());
                    }
                    el["opacity"] = op["opacity"].clone();
                }
                _ => return Err(format!("unsupported operation: {name}")),
            }
            el["dirty"] = json!(true);
            Ok(json!({"op":name,"element_id":id}))
        }
    }
}
pub fn apply_operations(
    archive: &mut PptxArchive,
    deck: &mut Value,
    operations: &[Value],
    atomic: bool,
) -> Result<Vec<Value>, String> {
    let mut backup = if atomic {
        Some((archive.clone(), deck.clone()))
    } else {
        None
    };
    type PreparedEdits = (Vec<Value>, Vec<(String, String)>);
    let changes = (|| -> Result<PreparedEdits, String> {
        let mut results = Vec::new();
        for (index, op) in operations.iter().enumerate() {
            let mut r = apply_one(archive, deck, op)
                .map_err(|e| format!("operation {index} ({}) failed: {e}", op["op"]))?;
            r["index"] = json!(index);
            results.push(r);
        }
        // Prepare all XML first. If any element cannot be serialized, do not
        // write a partially saved deck (and restore the model for atomic mode).
        let mut parts = Vec::new();
        for sl in deck["slides"].as_array().ok_or("slides missing")? {
            if sl["structure_dirty"] == true
                || sl["elements"]
                    .as_array()
                    .is_some_and(|list| list.iter().any(serialize::is_dirty))
            {
                parts.push((
                    sl["path"].as_str().ok_or("slide.path missing")?.to_owned(),
                    serialize::slide(sl)?,
                ));
            }
        }
        Ok((results, parts))
    })();
    match changes {
        Ok((results, parts)) => {
            for (path, xml) in parts {
                archive.put(&path, xml);
            }
            Ok(results)
        }
        Err(err) => {
            if let Some((original_archive, original_deck)) = backup.take() {
                *archive = original_archive;
                *deck = original_deck;
            }
            Err(err)
        }
    }
}
