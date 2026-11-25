use base64::Engine;
use regex::Regex;
use serde_json::{json, Value};

use crate::archive::{DocxArchive, REL_NS};
use crate::edit::Editor;
use crate::xml::{self, escape_attr};

pub fn find_inks(node: roxmltree::Node<'_, '_>, archive: &DocxArchive) -> Vec<Value> {
    let mut result = Vec::new();
    let rels = archive.optional_xml("word/_rels/document.xml.rels");
    let rel_doc = rels.as_deref().and_then(|xml| xml::parse(xml).ok());

    for shape in node
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "docPr")
    {
        let Some(name) = shape
            .attribute("name")
            .filter(|n| n.starts_with("necli-ink "))
        else {
            continue;
        };
        let Some(anchor) = shape
            .ancestors()
            .find(|n| n.is_element() && n.tag_name().name() == "anchor")
        else {
            continue;
        };
        let extent = anchor
            .descendants()
            .find(|n| n.is_element() && n.tag_name().name() == "extent");
        let offset = |axis: &str| -> f64 {
            anchor
                .descendants()
                .find(|n| n.is_element() && n.tag_name().name() == axis)
                .and_then(|parent| {
                    parent
                        .descendants()
                        .find(|n| n.is_element() && n.tag_name().name() == "posOffset")
                })
                .and_then(|n| n.text())
                .and_then(|s| s.parse::<f64>().ok())
                .unwrap_or(0.0)
                / 9525.0
        };
        let width = extent
            .and_then(|n| n.attribute("cx"))
            .and_then(|s| s.parse::<f64>().ok())
            .unwrap_or(0.0)
            / 9525.0;
        let height = extent
            .and_then(|n| n.attribute("cy"))
            .and_then(|s| s.parse::<f64>().ok())
            .unwrap_or(0.0)
            / 9525.0;
        let id = anchor
            .descendants()
            .find(|n| n.is_element() && n.tag_name().name() == "blip")
            .and_then(|n| n.attribute((REL_NS, "embed")));
        let mut data = Value::Null;

        if let (Some(id), Some(rel_doc)) = (id, rel_doc.as_ref()) {
            if let Some(target) = rel_doc
                .descendants()
                .find(|n| n.is_element() && n.attribute("Id") == Some(id))
                .and_then(|n| n.attribute("Target"))
            {
                let path = format!("word/{}", target.trim_start_matches('/'));

                if let Some(bytes) = archive.entries.get(&path) {
                    data = json!(format!(
                        "data:image/png;base64,{}",
                        base64::engine::general_purpose::STANDARD.encode(bytes)
                    ));
                }
            }
        }

        result.push(json!({
            "offsetXPx": offset("positionH"),
            "offsetYPx": offset("positionV"),
            "widthPx": width,
            "heightPx": height,
            "payload": shape.attribute("descr"),
            "dataUrl": data,
            "name": name
        }));
    }

    result
}

pub fn strip_inks(xml: &str) -> Result<String, String> {
    if !xml.contains("necli-ink ") {
        return Ok(xml.to_owned());
    }

    // Only remove our drawing, not the surrounding run: Word may place text,
    // other drawings or formatting in that same run.
    let drawing =
        Regex::new(r"(?s)<w:drawing\b[^>]*>.*?</w:drawing>").map_err(|e| e.to_string())?;
    let ink_marker = Regex::new(r#"<wp:docPr\b[^>]*\bname\s*=\s*["']necli-ink [0-9]+["']"#)
        .map_err(|e| e.to_string())?;
    let cleaned = drawing.replace_all(xml, |captures: &regex::Captures<'_>| {
        let part = captures.get(0).map(|m| m.as_str()).unwrap_or("");
        if ink_marker.is_match(part) {
            String::new()
        } else {
            part.to_owned()
        }
    });
    let empty_run = Regex::new(r"(?s)<w:r(?:\s[^>]*)?>\s*</w:r>").map_err(|e| e.to_string())?;
    Ok(empty_run.replace_all(&cleaned, "").to_string())
}

pub fn inject_inks(xml: &str, runs: &str) -> Option<String> {
    if runs.is_empty() {
        return Some(xml.to_owned());
    }

    if xml.starts_with("<w:p/") {
        return Some(format!("<w:p>{runs}</w:p>"));
    }

    if !xml.starts_with("<w:p ") && !xml.starts_with("<w:p>") {
        return None;
    }

    let end = xml.rfind("</w:p>")?;
    let mut result = xml.to_owned();
    result.insert_str(end, runs);
    Some(result)
}

impl Editor {
    pub fn clear_ink_media(&mut self) -> Result<(), String> {
        use std::collections::HashSet;

        // The filename prefix is not ownership. Only an actual drawing marked
        // as Necli ink authorizes removal of its document relationship.
        let document_xml = self.archive.xml("word/document.xml")?;
        let document = xml::parse(&document_xml)?;
        let ink_relationships: HashSet<String> = document
            .descendants()
            .filter(|node| node.is_element() && node.tag_name().name() == "docPr")
            .filter(|node| {
                node.attribute("name")
                    .is_some_and(|name| name.starts_with("necli-ink "))
            })
            .filter_map(|node| {
                node.ancestors()
                    .find(|parent| parent.is_element() && parent.tag_name().name() == "anchor")
            })
            .flat_map(|anchor| {
                anchor
                    .descendants()
                    .filter(|node| node.is_element() && node.tag_name().name() == "blip")
                    .filter_map(|node| node.attribute((REL_NS, "embed")).map(ToOwned::to_owned))
            })
            .collect();

        if ink_relationships.is_empty() {
            return Ok(());
        }

        let rel_document = xml::parse(&self.rels)?;
        let mut changes = Vec::new();
        let mut removed_targets = Vec::new();

        for relation in rel_document
            .descendants()
            .filter(|node| node.is_element() && node.tag_name().name() == "Relationship")
        {
            if !relation
                .attribute("Id")
                .is_some_and(|id| ink_relationships.contains(id))
            {
                continue;
            }
            if relation.attribute("TargetMode") == Some("External") {
                continue;
            }
            if let Some(target) = relation.attribute("Target") {
                // Never delete arbitrary OOXML parts through an ink drawing.
                if target.starts_with("media/necliink")
                    && target.ends_with(".png")
                    && target["media/necliink".len()..target.len() - ".png".len()]
                        .bytes()
                        .all(|digit| digit.is_ascii_digit())
                {
                    removed_targets.push(target.to_owned());
                }
            }
            changes.push((relation.range(), String::new()));
        }

        if !changes.is_empty() {
            self.rels = xml::replace_in_document(&self.rels, &changes);
            self.mark_rels_changed();
        }

        // Preserve media that another relationship still references, including
        // images in headers/footers and unrelated OOXML extensions.
        for target in removed_targets {
            let filename = target.trim_start_matches("media/");
            let used = self.rels.contains(&target)
                || self.archive.entries.iter().any(|(path, bytes)| {
                    path.ends_with(".rels")
                        && path != "word/_rels/document.xml.rels"
                        && String::from_utf8_lossy(bytes).contains(filename)
                });
            if !used {
                self.archive.entries.remove(&format!("word/{target}"));
            }
        }

        Ok(())
    }

    pub fn ink_run(&mut self, ink: &Value, index: usize) -> Result<String, String> {
        let width = ink["widthPx"].as_f64().ok_or("ink.widthPx required")?;
        let height = ink["heightPx"].as_f64().ok_or("ink.heightPx required")?;
        let x = ink["offsetXPx"].as_f64().unwrap_or(0.0);
        let y = ink["offsetYPx"].as_f64().unwrap_or(0.0);

        if [width, height, x, y].iter().any(|value| !value.is_finite())
            || width <= 0.0
            || height <= 0.0
        {
            return Err("ink dimensions must be finite, with positive width/height".into());
        }

        let bytes = base64::engine::general_purpose::STANDARD
            .decode(ink["base64"].as_str().ok_or("ink.base64 required")?)
            .map_err(|e| format!("invalid ink.base64: {e}"))?;
        let mut media_id = index;
        let path = loop {
            let candidate = format!("word/media/necliink{media_id}.png");
            if !self.archive.entries.contains_key(&candidate) {
                break candidate;
            }
            media_id += 1;
        };
        self.archive.entries.insert(path, bytes);
        self.ensure_extension("png", "image/png");
        let id = self.alloc_rel("image", &format!("media/necliink{media_id}.png"), false);
        let original_document = self.archive.xml("word/document.xml")?;
        let max_existing = xml::parse(&original_document)?
            .descendants()
            .filter(|node| node.is_element() && node.tag_name().name() == "docPr")
            .filter_map(|node| node.attribute("id").and_then(|s| s.parse::<usize>().ok()))
            .max()
            .unwrap_or(0);
        let doc_pr = std::cmp::max(9000, max_existing.saturating_add(1))
            .saturating_add(index.saturating_sub(1));
        let name = format!("necli-ink {doc_pr}");
        let payload = ink["payload"]
            .as_str()
            .map(|p| format!(" descr=\"{}\"", escape_attr(p)))
            .unwrap_or_default();
        let cx = (width * 9525.0).round() as i64;
        let cy = (height * 9525.0).round() as i64;
        let pos_x = (x * 9525.0).round() as i64;
        let pos_y = (y * 9525.0).round() as i64;

        Ok(format!(
            "<w:r><w:drawing><wp:anchor xmlns:wp=\"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing\" distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\" simplePos=\"0\" relativeHeight=\"{}\" behindDoc=\"0\" locked=\"0\" layoutInCell=\"1\" allowOverlap=\"1\"><wp:simplePos x=\"0\" y=\"0\"/><wp:positionH relativeFrom=\"column\"><wp:posOffset>{pos_x}</wp:posOffset></wp:positionH><wp:positionV relativeFrom=\"paragraph\"><wp:posOffset>{pos_y}</wp:posOffset></wp:positionV><wp:extent cx=\"{cx}\" cy=\"{cy}\"/><wp:effectExtent l=\"0\" t=\"0\" r=\"0\" b=\"0\"/><wp:wrapNone/><wp:docPr id=\"{doc_pr}\" name=\"{name}\"{payload}/><wp:cNvGraphicFramePr/><a:graphic xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\"><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\"><pic:pic xmlns:pic=\"http://schemas.openxmlformats.org/drawingml/2006/picture\"><pic:nvPicPr><pic:cNvPr id=\"{doc_pr}\" name=\"{name}\"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed=\"{id}\"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"{cx}\" cy=\"{cy}\"/></a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>",
            251658240 + doc_pr
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_only_own_ink() {
        let xml = "<w:p><w:r><w:drawing><wp:anchor><wp:docPr name=\"necli-ink 1\"/></wp:anchor></w:drawing></w:r><w:r><w:t>Other</w:t></w:r></w:p>";
        assert!(!strip_inks(xml).unwrap().contains("necli-ink 1"));
        assert!(strip_inks(xml).unwrap().contains("Other"));
    }

    #[test]
    fn removing_ink_keeps_other_drawings_and_text_inside_same_run() {
        let xml = "<w:p><w:r w:rsidR=\"7777\"><w:rPr><w:b/></w:rPr><w:t>Before</w:t><w:drawing><wp:anchor><wp:docPr name=\"Ordinary picture\"/></wp:anchor></w:drawing><w:drawing><wp:anchor><wp:docPr id=\"12\" name=\"necli-ink 12\"/></wp:anchor></w:drawing><w:t>After</w:t></w:r><w:r><w:t>Following</w:t></w:r></w:p>";
        let cleaned = strip_inks(xml).unwrap();
        assert!(!cleaned.contains("necli-ink 12"));
        assert!(cleaned.contains("Ordinary picture"));
        assert!(cleaned.contains("<w:t>Before</w:t>"));
        assert!(cleaned.contains("<w:t>After</w:t>"));
        assert!(cleaned.contains("<w:rPr><w:b/></w:rPr>"));
        assert!(cleaned.contains("<w:t>Following</w:t>"));
    }

    #[test]
    fn ink_cleanup_does_not_delete_other_images_with_same_filename_prefix() {
        use crate::archive::blank_docx;

        let mut archive = DocxArchive::open(&blank_docx(None).unwrap()).unwrap();
        let xml = archive.xml("word/document.xml").unwrap().replacen(
            "<w:p/>",
            "<w:p><w:r><w:drawing><wp:anchor><wp:docPr name=\"necli-ink 9001\"/><a:blip r:embed=\"rId10\"/></wp:anchor></w:drawing></w:r></w:p>",
            1,
        );
        archive.set_xml("word/document.xml", xml);
        let rels = archive.xml("word/_rels/document.xml.rels").unwrap().replace(
            "</Relationships>",
            "<Relationship Id=\"rId10\" Type=\"image\" Target=\"media/necliink1.png\"/><Relationship Id=\"rId11\" Type=\"image\" Target=\"media/necliink2.png\"/></Relationships>"
        );
        archive.set_xml("word/_rels/document.xml.rels", rels);
        archive
            .entries
            .insert("word/media/necliink1.png".into(), vec![1]);
        archive
            .entries
            .insert("word/media/necliink2.png".into(), vec![2]);

        let mut editor = Editor::new(archive).unwrap();
        editor.clear_ink_media().unwrap();
        assert!(!editor.rels.contains("rId10"));
        assert!(editor.rels.contains("rId11"));
        assert!(!editor
            .archive
            .entries
            .contains_key("word/media/necliink1.png"));
        assert_eq!(editor.archive.entries["word/media/necliink2.png"], vec![2]);

        // The ink media must survive if a header still refers to that image.
        let mut shared = DocxArchive::open(&blank_docx(None).unwrap()).unwrap();
        let body = shared.xml("word/document.xml").unwrap().replacen(
            "<w:p/>",
            "<w:p><w:r><w:drawing><wp:anchor><wp:docPr name=\"necli-ink 9001\"/><a:blip r:embed=\"rId10\"/></wp:anchor></w:drawing></w:r></w:p>",
            1,
        );
        shared.set_xml("word/document.xml", body);
        let rels = shared.xml("word/_rels/document.xml.rels").unwrap().replace(
            "</Relationships>",
            "<Relationship Id=\"rId10\" Type=\"image\" Target=\"media/necliink1.png\"/></Relationships>",
        );
        shared.set_xml("word/_rels/document.xml.rels", rels);
        shared.set_xml("word/_rels/header1.xml.rels", "<Relationships><Relationship Id=\"rId1\" Target=\"media/necliink1.png\"/></Relationships>");
        shared
            .entries
            .insert("word/media/necliink1.png".into(), vec![3]);

        let mut editor = Editor::new(shared).unwrap();
        editor.clear_ink_media().unwrap();
        assert!(editor
            .archive
            .entries
            .contains_key("word/media/necliink1.png"));
    }
}
