pub mod create;
pub mod forms;
pub mod layout;
pub mod pages;
pub mod render;

use lopdf::{Document, Object, ObjectId};
use serde_json::{json, Value};
use std::{collections::HashSet, path::Path};

fn parse(path: &Path, bytes: &[u8]) -> Result<Document, String> {
    let mut doc = Document::load_mem(bytes)
        .map_err(|_| format!("Failed to open file '{}' as type pdf.", path.display()))?;
    if doc.is_encrypted() {
        doc.decrypt("").map_err(|_| "Password-protected PDF")?;
    }
    doc.catalog().map_err(|e| e.to_string())?;
    Ok(doc)
}

pub fn open(path: &Path) -> Result<Document, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    parse(path, &bytes)
}

fn metadata(doc: &Document) -> Value {
    let mut data = json!({});
    if let Ok(info) = doc
        .trailer
        .get_deref(b"Info", doc)
        .and_then(Object::as_dict)
    {
        for key in [
            "Title",
            "Author",
            "Subject",
            "Keywords",
            "Creator",
            "Producer",
            "CreationDate",
            "ModDate",
        ] {
            if let Ok(text) = info
                .get_deref(key.as_bytes(), doc)
                .and_then(lopdf::decode_text_string)
            {
                data[key.to_ascii_lowercase()] = Value::String(text);
            }
        }
    }
    data
}

fn select(ids: &[ObjectId], pages: &[u32]) -> Result<Vec<ObjectId>, String> {
    let mut seen = HashSet::new();
    pages
        .iter()
        .map(|&number| {
            if !seen.insert(number) {
                return Err(format!("Duplicate page {number}"));
            }
            ids.get((number as usize).wrapping_sub(1))
                .copied()
                .ok_or_else(|| format!("Page {number} outside 1..={}", ids.len()))
        })
        .collect()
}
