//! Compact inspection and package-integrity checks for the standalone PPTX CLI.
//! The checks report concrete problems rather than silently repairing user files.
use crate::archive::{resolve, PptxArchive};
use crate::xml::{self, A, P, REL};
use serde_json::{json, Value};
use std::collections::HashSet;

fn snippet(element: &Value) -> String {
    let text = element["text"]["paragraphs"]
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(|p| p["runs"].as_array().into_iter().flatten())
        .filter_map(|r| r["text"].as_str())
        .collect::<Vec<_>>()
        .join("");
    let mut trimmed = text.chars().take(100).collect::<String>();
    if text.chars().count() > 100 {
        trimmed.push('…');
    }
    trimmed
}
fn compact_element(e: &Value) -> Value {
    let mut out = json!({
        "id":e["id"], "type":e["type"], "name":e["name"],
        "transform":e["transform"], "text":snippet(e),
    });
    if e["type"] == "picture" {
        out["media_ref"] = e["media_ref"].clone();
    }
    if e["type"] == "shape" {
        out["geometry"] = e["preset_geometry"].clone();
    }
    if e["type"] == "table" {
        out["rows"] = json!(e["row_heights"].as_array().map_or(0, Vec::len));
        out["columns"] = json!(e["col_widths"].as_array().map_or(0, Vec::len));
    }
    if let Some(children) = e["children"].as_array().filter(|v| !v.is_empty()) {
        out["children"] = json!(children.iter().map(compact_element).collect::<Vec<_>>());
    }
    out
}
pub fn summary(deck: &Value) -> Value {
    let slides = deck["slides"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    json!({"ok":true,"slide_count":slides.len(),"size":deck["size"],
        "slides":slides.iter().enumerate().map(|(index,slide)| json!({
            "index":index,"path":slide["path"],"background":slide["background"],
            "element_count":slide["elements"].as_array().map_or(0,Vec::len),
            "elements":slide["elements"].as_array().into_iter().flatten()
                .map(compact_element).collect::<Vec<_>>()
        })).collect::<Vec<_>>()})
}
// Keep text-body "anchor" (vertical text alignment). Only element OOXML anchors
// and internal bookkeeping should be hidden from normal inspection.
fn clean_element(element: &mut Value) {
    if let Some(fields) = element.as_object_mut() {
        fields.remove("anchor");
        fields.remove("dirty");
        if let Some(children) = fields.get_mut("children").and_then(Value::as_array_mut) {
            for child in children {
                clean_element(child);
            }
        }
    }
}
fn clean_slide(slide: &mut Value) {
    if let Some(fields) = slide.as_object_mut() {
        for key in ["structure_dirty", "body_prefix", "body_suffix"] {
            fields.remove(key);
        }
        if let Some(elements) = fields.get_mut("elements").and_then(Value::as_array_mut) {
            for element in elements {
                clean_element(element);
            }
        }
    }
}
pub fn inspect(deck: &Value, slide_index: usize, full_model: bool) -> Result<Value, String> {
    let slide = deck["slides"]
        .as_array()
        .and_then(|slides| slides.get(slide_index))
        .ok_or_else(|| format!("slide index {slide_index} is out of range"))?;
    let mut cleaned = slide.clone();
    if !full_model {
        clean_slide(&mut cleaned);
    }
    Ok(
        json!({"ok":true,"slide_index":slide_index,"size":deck["size"],
        "slide":cleaned,"element_count":slide["elements"].as_array().map_or(0,Vec::len)}),
    )
}

struct Problems {
    entries: Vec<Value>,
    errors: usize,
    warnings: usize,
}
impl Problems {
    fn new() -> Self {
        Self {
            entries: Vec::new(),
            errors: 0,
            warnings: 0,
        }
    }
    fn add(&mut self, severity: &str, code: &str, part: &str, detail: impl Into<String>) {
        if severity == "error" {
            self.errors += 1;
        } else {
            self.warnings += 1;
        }
        if self.entries.len() < 250 {
            self.entries
                .push(json!({"severity":severity,"code":code,"part":part,"detail":detail.into()}));
        }
    }
}

pub fn validate(archive: &PptxArchive) -> Value {
    let mut problems = Problems::new();
    for required in [
        "[Content_Types].xml",
        "ppt/presentation.xml",
        "ppt/_rels/presentation.xml.rels",
    ] {
        if !archive.parts.contains_key(required) {
            problems.add(
                "error",
                "missing_package_part",
                required,
                "Required PPTX package part is missing",
            );
        }
    }
    let mut total_size = 0usize;
    for (part, bytes) in &archive.parts {
        total_size = total_size.saturating_add(bytes.len());
        if bytes.len() > 64 * 1024 * 1024 {
            problems.add(
                "error",
                "oversized_part",
                part,
                "Package part exceeds native engine 64MB limit",
            );
        }
    }
    if total_size > 256 * 1024 * 1024 {
        problems.add(
            "error",
            "oversized_package",
            "[Content_Types].xml",
            "Uncompressed PPTX exceeds native engine 256MB limit",
        );
    }
    for (part, bytes) in &archive.parts {
        if part.to_ascii_lowercase().ends_with(".xml")
            || part.to_ascii_lowercase().ends_with(".rels")
        {
            match std::str::from_utf8(bytes) {
                Ok(xml) => {
                    if let Err(error) = roxmltree::Document::parse(xml) {
                        problems.add("error", "invalid_xml", part, error.to_string());
                    }
                }
                Err(e) => problems.add("error", "invalid_utf8", part, e.to_string()),
            }
        }
    }
    for (path, bytes) in &archive.parts {
        if !path.ends_with(".rels") {
            continue;
        }
        let Some(raw) = std::str::from_utf8(bytes).ok() else {
            continue;
        };
        let Ok(xml) = roxmltree::Document::parse(raw) else {
            continue;
        };
        let base = if path == "_rels/.rels" {
            String::new()
        } else if let Some((parent, filename)) = path.rsplit_once("/_rels/") {
            let Some(filename) = filename.strip_suffix(".rels") else {
                continue;
            };
            format!("{parent}/{filename}")
        } else {
            problems.add(
                "warning",
                "unknown_rels_location",
                path,
                "Unrecognized relationships file location",
            );
            continue;
        };
        if !base.is_empty() && !archive.parts.contains_key(&base) {
            problems.add(
                "error",
                "orphan_relationships",
                path,
                format!("Owning part {base} is missing"),
            );
        }
        let mut ids = HashSet::new();
        for relation in xml
            .descendants()
            .filter(|n| xml::is(*n, REL, "Relationship"))
        {
            let id = relation.attribute("Id");
            let target = relation.attribute("Target");
            let kind = relation.attribute("Type");
            if id.is_none_or(str::is_empty)
                || target.is_none_or(str::is_empty)
                || kind.is_none_or(str::is_empty)
            {
                problems.add(
                    "error",
                    "incomplete_relationship",
                    path,
                    "Relationship requires Id, Type and Target",
                );
                continue;
            }
            if !ids.insert(id.unwrap()) {
                problems.add(
                    "error",
                    "duplicate_relationship_id",
                    path,
                    format!("Duplicate relationship ID {}", id.unwrap()),
                );
            }
            if relation.attribute("TargetMode") == Some("External") {
                continue;
            }
            let target_part = target.unwrap().split('#').next().unwrap_or("");
            let resolved = if target_part.is_empty() {
                base.clone()
            } else {
                resolve(&base, target_part)
            };
            if !archive.parts.contains_key(&resolved) {
                problems.add(
                    "error",
                    "broken_relationship",
                    path,
                    format!("{} -> {} does not exist", id.unwrap(), resolved),
                );
            }
        }
    }
    match archive.slide_paths() {
        Ok(slides) => {
            if slides.is_empty() {
                problems.add(
                    "warning",
                    "no_slides",
                    "ppt/presentation.xml",
                    "Deck has no slides",
                );
            }
            for path in &slides {
                if let Ok(source) = archive.xml(path) {
                    if let Ok(doc) = roxmltree::Document::parse(&source) {
                        if xml::descendant(doc.root_element(), P, "spTree").is_none() {
                            problems.add(
                                "warning",
                                "missing_shape_tree",
                                path,
                                "Slide does not have p:spTree",
                            );
                        }
                        let relations = archive.rels(path).unwrap_or_default();
                        let ids: HashSet<&str> = relations.iter().map(|r| r.id.as_str()).collect();
                        for picture in doc.descendants().filter(|n| xml::is(*n, P, "pic")) {
                            if xml::descendant(picture, A, "blip").is_none() {
                                problems.add(
                                    "warning",
                                    "picture_missing_image",
                                    path,
                                    "Picture has no a:blip",
                                );
                            }
                        }
                        // A valid .rels list can still be referenced through a bogus r:id.
                        // Such a picture/chart silently disappears in PowerPoint.
                        for node in doc.descendants().filter(|n| n.is_element()) {
                            for attr in ["embed", "link", "id"] {
                                if let Some(rid) = node.attribute((xml::R, attr)) {
                                    if !ids.contains(rid) {
                                        problems.add(
                                            "error",
                                            "unresolved_reference",
                                            path,
                                            format!(
                                                "{} references nonexistent relationship {rid}",
                                                node.tag_name().name()
                                            ),
                                        );
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        Err(err) => problems.add("error", "invalid_slide_list", "ppt/presentation.xml", err),
    }
    match archive.size() {
        Ok(size) => {
            if size["cx"].as_i64().unwrap_or(0) <= 0 || size["cy"].as_i64().unwrap_or(0) <= 0 {
                problems.add(
                    "error",
                    "invalid_slide_size",
                    "ppt/presentation.xml",
                    "Slide dimensions must be positive",
                );
            }
        }
        Err(err) => problems.add("error", "invalid_presentation", "ppt/presentation.xml", err),
    }
    json!({"ok":true,"valid":problems.errors == 0,"errors":problems.errors,
        "warnings":problems.warnings,"issues":problems.entries,
        "truncated": problems.errors+problems.warnings > 250,
        "part_count":archive.parts.len()})
}
