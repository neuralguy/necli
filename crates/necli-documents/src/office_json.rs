//! Lossless Office package import / export, with bounded decompression and
//! no reads of user-provided filenames outside the supplied archive.
use crate::core::{model_mapper::string_repr, models::primitives::JsonMap};
use base64::{engine::general_purpose::STANDARD, Engine};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    io::{Cursor, Read, Write},
    path::{Path, PathBuf},
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

pub fn resolve_json_asset(asset: &str, source: &Path) -> Result<PathBuf, String> {
    use necli_application::workspace_context::{resolve_non_strict, resolve_path};
    let source = resolve_non_strict(source).map_err(|e| e.to_string())?;
    let directory = source.parent().ok_or("missing source directory")?;
    let path =
        resolve_path(&directory.join(asset).to_string_lossy(), None).map_err(|e| e.to_string())?;
    let path = resolve_non_strict(&path).map_err(|e| e.to_string())?;
    if !path.starts_with(directory) || necli_infra::configuration::paths::is_protected_path(&path) {
        return Err(format!(
            "JSON asset must be an unprotected file in {}: {asset}",
            directory.display()
        ));
    }
    Ok(path)
}

pub(super) const MAX_PARTS: usize = 10_000;
pub(super) const MAX_PACKAGE_BYTES: usize = 268_435_456;
pub(super) type Parts = IndexMap<String, Vec<u8>>;
pub(super) type Options = IndexMap<String, SimpleFileOptions>;
const EXPORT_LIMIT: &str = "Office package exceeds JSON export size limits";
const IMPORT_LIMIT: &str = "Office package exceeds JSON import size limits";
/// zip's indexed API de-duplicates same-name parts. Inspect the central
/// directory too, so no overwritten entry can be silently lost on export.
fn check_directory(data: &[u8], start: u64, pptx: bool) -> Result<(), String> {
    let mut entries = HashSet::new();
    let mut offset = start as usize;
    while let Some(header) = data
        .get(offset..offset.saturating_add(46))
        .filter(|h| h.starts_with(b"PK\x01\x02"))
    {
        let n = |i| u16::from_le_bytes([header[i], header[i + 1]]) as usize;
        let (namesize, extra, comment) = (n(28), n(30), n(32));
        offset += 46;
        let name = data
            .get(offset..offset + namesize)
            .ok_or("Malformed ZIP directory")?;
        if !name.ends_with(b"/") && !entries.insert(name) {
            return Err(format!(
                "Duplicate {} part: {}",
                if pptx { "PPTX" } else { "package" },
                String::from_utf8_lossy(name)
            ));
        }
        offset += namesize + extra + comment;
        if entries.len() > MAX_PARTS {
            return Err(if pptx {
                "PPTX contains too many parts (>10000)"
            } else {
                EXPORT_LIMIT
            }
            .into());
        }
    }
    Ok(())
}
pub(super) fn read_parts(data: &[u8], pptx: bool) -> Result<(Parts, Options), String> {
    let invalid = if pptx {
        "Input is not a valid PPTX/ZIP package"
    } else {
        "File is not a zip file"
    };
    let mut package = ZipArchive::new(Cursor::new(data)).map_err(|_| invalid)?;
    check_directory(data, package.central_directory_start(), pptx)?;
    let mut parts = Parts::new();
    let mut info = Options::new();
    let mut remaining = MAX_PACKAGE_BYTES;
    for i in 0..package.len() {
        let mut part = package.by_index(i).map_err(|_| invalid)?;
        if part.is_dir() {
            continue;
        }
        let name = part.name().to_owned();
        if parts.len() >= MAX_PARTS {
            return Err(if pptx {
                "PPTX contains too many parts (>10000)"
            } else {
                EXPORT_LIMIT
            }
            .into());
        }
        if parts.contains_key(&name) {
            return Err(format!(
                "Duplicate {} part: {name}",
                if pptx { "PPTX" } else { "package" }
            ));
        }
        let expected = part.size();
        if pptx && expected > 64 * 1024 * 1024 {
            return Err(format!("PPTX part '{name}' exceeds the 64MB limit"));
        }
        if expected > remaining as u64 {
            return Err(if pptx {
                "PPTX exceeds the uncompressed archive limit"
            } else {
                EXPORT_LIMIT
            }
            .into());
        }
        let limit = if pptx {
            remaining.min(64 * 1024 * 1024)
        } else {
            remaining
        };
        let mut bytes = Vec::new();
        (&mut part)
            .take(limit as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| invalid)?;
        if bytes.len() > limit {
            return Err(if pptx {
                format!("PPTX part '{name}' exceeds uncompressed limits")
            } else {
                EXPORT_LIMIT.into()
            });
        }
        if bytes.len() as u64 != expected {
            return Err(if pptx {
                format!("PPTX part '{name}' has an incorrect uncompressed size")
            } else {
                invalid.into()
            });
        }
        let mut options = SimpleFileOptions::default().compression_method(part.compression());
        if let Some(time) = part.last_modified() {
            options = options.last_modified_time(time)
        }
        if let Some(mode) = part.unix_mode() {
            options = options.unix_permissions(mode)
        }
        info.insert(name.clone(), options);
        remaining -= bytes.len();
        parts.insert(name, bytes);
    }
    Ok((parts, info))
}
fn xml_name(name: &str) -> bool {
    name.rsplit_once('.')
        .is_some_and(|(_, ext)| ext.eq_ignore_ascii_case("xml") || ext.eq_ignore_ascii_case("rels"))
}
pub(super) fn write_parts(
    parts: &Parts,
    options: &Options,
    deflate_all: bool,
) -> Result<Vec<u8>, String> {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    for (name, data) in parts {
        let opt = options.get(name).copied().unwrap_or_else(|| {
            SimpleFileOptions::default().compression_method(if deflate_all || xml_name(name) {
                CompressionMethod::Deflated
            } else {
                CompressionMethod::Stored
            })
        });
        zip.start_file(name.as_str(), opt)
            .map_err(|e| e.to_string())?;
        zip.write_all(data).map_err(|e| e.to_string())?;
    }
    Ok(zip.finish().map_err(|e| e.to_string())?.into_inner())
}
pub fn package_to_json(data: &[u8], format_name: &str) -> Result<JsonMap, String> {
    let mut parts = JsonMap::new();
    for (name, content) in read_parts(data, false)?.0 {
        if xml_name(&name) {
            if let Ok(xml) = std::str::from_utf8(&content) {
                parts.insert(name, Value::String(xml.to_owned()));
                continue;
            }
        }
        parts.insert(name, json!({"base64":STANDARD.encode(content)}));
    }
    Ok(json!({"format":format_name,"parts":parts})
        .as_object()
        .unwrap()
        .clone())
}
pub fn package_from_json(parts: &JsonMap) -> Result<Vec<u8>, String> {
    if parts.len() > MAX_PARTS {
        return Err(IMPORT_LIMIT.into());
    }
    let mut content = Parts::new();
    let mut size = 0usize;
    for (name, value) in parts {
        if name.split('/').any(|s| matches!(s, "" | "." | "..")) || name.contains(['\\', ':', '\0'])
        {
            return Err(format!("Invalid package part path: {}", string_repr(name)));
        }
        let bytes = if let Some(s) = value.as_str() {
            s.as_bytes().to_vec()
        } else {
            value
                .get("base64")
                .and_then(Value::as_str)
                .and_then(|s| STANDARD.decode(s).ok())
                .ok_or_else(|| format!("Invalid base64 in package part: {name}"))?
        };
        size += bytes.len();
        if size > MAX_PACKAGE_BYTES {
            return Err(IMPORT_LIMIT.into());
        }
        content.insert(name.clone(), bytes);
    }
    let missing = ["[Content_Types].xml", "_rels/.rels"]
        .into_iter()
        .filter(|name| !parts.contains_key(*name))
        .collect::<Vec<_>>();
    if !missing.is_empty() {
        return Err(format!(
            "Missing required Office package parts: {}",
            missing.join(", ")
        ));
    }
    write_parts(&content, &Options::new(), true)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn lossless_unknown_parts_and_path_validation() {
        let mut parts=json!({"[Content_Types].xml":"<Types/>","_rels/.rels":"<Relationships/>","word/media/picture.png":{"base64":"AAH/"},"word/legacy.XML":{"base64":"/w=="}}).as_object().unwrap().clone();
        assert_eq!(
            package_to_json(&package_from_json(&parts).unwrap(), "docx").unwrap()["parts"],
            Value::Object(parts.clone())
        );
        for name in [
            "../bad", "/bad", "dir//bad", "C:/drive", "file\\x", "./file", "dir/", "",
        ] {
            parts.insert(name.into(), json!(""));
            assert!(package_from_json(&parts)
                .unwrap_err()
                .starts_with("Invalid package part path:"));
            parts.remove(name);
        }
    }
}
