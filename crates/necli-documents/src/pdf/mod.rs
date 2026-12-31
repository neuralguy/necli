pub mod create;
mod flow;
pub mod forms;
mod formula;
mod graphics;
pub mod layout;
mod tables;
mod typeset;
pub use typeset::measure;
mod editing;
mod navigation;
mod streams;
pub use navigation::extract_attachment;
pub mod pages;
pub mod preview;
pub mod render;
mod xmp;

use base64::{engine::general_purpose::STANDARD, Engine};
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

fn bytes(path: &Path) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let file = std::fs::File::open(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut bytes = Vec::new();
    file.take(256 * 1024 * 1024 + 1)
        .read_to_end(&mut bytes)
        .map_err(|e| e.to_string())?;
    if bytes.len() > 256 * 1024 * 1024 {
        return Err("PDF exceeds 256 MiB".into());
    }
    Ok(bytes)
}

pub fn open(path: &Path) -> Result<Document, String> {
    parse(path, &bytes(path)?)
}

pub fn archive(path: &Path) -> Result<(Vec<u8>, usize), String> {
    let data = bytes(path)?;
    let count = parse(path, &data)?.page_iter().count();
    let json = serde_json::to_vec(&json!({"format":"pdf","base64":STANDARD.encode(data)}))
        .map_err(|e| e.to_string())?;
    Ok((json, count))
}

pub fn restore(base64: &str) -> Result<(Vec<u8>, Value), String> {
    let data = STANDARD.decode(base64).map_err(|e| e.to_string())?;
    let doc = parse(Path::new("archive.pdf"), &data)?;
    Ok((data, json!({"pageCount":doc.page_iter().count()})))
}

fn metadata(doc: &Document) -> Value {
    let mut data = xmp::read(doc).unwrap_or_else(|_| json!({}));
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
