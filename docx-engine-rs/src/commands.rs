use base64::Engine;
use rand::{rngs::OsRng, RngCore};
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::fs;

use crate::archive::{blank_docx, DocxArchive};
use crate::edit::save_document;
use crate::generate::{caption_xml, table_xml, toc_xml};
use crate::math::{latex_to_omml, omml_to_mathml};
use crate::parse::parse_document;
use crate::shapes::{textbox_xml, wordart_xml};
use crate::xml::{escape_text, get_number};

fn path<'a>(command: &'a Value, key: &str) -> Result<&'a str, String> {
    command[key]
        .as_str()
        .ok_or_else(|| format!("{key} is required"))
}

fn read(path: &str) -> Result<Vec<u8>, String> {
    fs::read(path).map_err(|e| format!("{path}: {e}"))
}

fn output(command: &Value, bytes: &[u8]) -> Result<Value, String> {
    let out = command["out"].as_str();

    if let Some(out) = out {
        fs::write(out, bytes).map_err(|e| format!("{out}: {e}"))?;
    }

    Ok(json!({"ok": true, "bytes": bytes.len(), "out": out}))
}

fn hash_password(password: &str, spin: i64) -> Result<Value, String> {
    if !(0..=10_000_000).contains(&spin) {
        return Err("spinCount must be between 0 and 10000000".into());
    }

    let mut salt = [0u8; 16];
    OsRng.fill_bytes(&mut salt);
    let mut password_bytes = Vec::new();

    for unit in password.encode_utf16() {
        password_bytes.extend_from_slice(&unit.to_le_bytes());
    }

    let mut digest = Sha512::new();
    digest.update(salt);
    digest.update(&password_bytes);
    let mut state = digest.finalize().to_vec();

    for index in 0..spin as u32 {
        let mut hasher = Sha512::new();
        hasher.update(&state);
        hasher.update(index.to_le_bytes());
        state = hasher.finalize().to_vec();
    }

    let base64 = base64::engine::general_purpose::STANDARD;
    Ok(json!({
        "ok": true,
        "hash": base64.encode(state),
        "salt": base64.encode(salt),
        "spinCount": spin,
        "algorithmSid": 14
    }))
}

fn update_points(
    chart: roxmltree::Node<'_, '_>,
    texts: &[Value],
    source: &str,
    changes: &mut Vec<(std::ops::Range<usize>, String)>,
) {
    for point in chart
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "pt")
    {
        let index = point.attribute("idx").and_then(|v| v.parse::<usize>().ok());
        let Some(index) = index else { continue };
        let Some(value) = texts.get(index).filter(|v| !v.is_null()) else {
            continue;
        };
        let Some(v) = point
            .descendants()
            .find(|n| n.is_element() && n.tag_name().name() == "v")
        else {
            continue;
        };
        let Some(t) = v.children().find(|n| n.is_text()) else {
            continue;
        };
        let value = value
            .as_str()
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| value.to_string());
        changes.push((t.range(), escape_text(&value)));
    }
    let _ = source;
}

pub fn patch_chart(xml: &str, patch: &Value) -> Result<String, String> {
    let doc = roxmltree::Document::parse(xml).map_err(|e| e.to_string())?;
    let root = doc.root_element();
    let mut changes = Vec::new();

    if let Some(title) = patch["title"].as_str() {
        if let Some(title_node) = root
            .descendants()
            .find(|n| n.is_element() && n.tag_name().name() == "title")
        {
            let mut first = true;

            for child in title_node
                .descendants()
                .filter(|n| n.is_element() && n.tag_name().name() == "t")
            {
                if let Some(text) = child.children().find(|n| n.is_text()) {
                    changes.push((
                        text.range(),
                        if first {
                            escape_text(title)
                        } else {
                            String::new()
                        },
                    ));
                    first = false;
                }
            }
        }
    }

    for (index, series) in root
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "ser")
        .enumerate()
    {
        let entry = &patch["series"][index];

        if let Some(name) = entry["name"].as_str() {
            if let Some(tx) = series
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "tx")
            {
                if let Some(value) = tx
                    .descendants()
                    .find(|n| n.is_element() && n.tag_name().name() == "v")
                {
                    if let Some(t) = value.children().find(|n| n.is_text()) {
                        changes.push((t.range(), escape_text(name)));
                    }
                }
            }
        }

        if let Some(values) = entry["values"].as_array() {
            if let Some(val) = series
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "val")
            {
                update_points(val, values, xml, &mut changes);
            }
        }

        if let Some(categories) = patch["categories"].as_array() {
            if let Some(cat) = series
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "cat")
            {
                update_points(cat, categories, xml, &mut changes);
            }
        }
    }

    Ok(crate::xml::replace_in_document(xml, &changes))
}

pub fn handle(command: &Value) -> Result<Option<Value>, String> {
    let cmd = path(command, "cmd")?;

    match cmd {
        "quit" | "exit" => Ok(None),
        "new" => {
            let bytes = blank_docx(command["eastAsiaFont"].as_str())?;
            Ok(Some(output(command, &bytes)?))
        }
        "parse" => {
            let archive = DocxArchive::open(&read(path(command, "path")?)?)?;
            Ok(Some(parse_document(&archive)?))
        }
        "blockXml" => {
            let archive = DocxArchive::open(&read(path(command, "path")?)?)?;
            let parsed = parse_document(&archive)?;
            let index = get_number(command, "index", -1)?;
            let block = parsed["blocks"]
                .as_array()
                .and_then(|items| items.iter().find(|b| b["docxIndex"] == index));
            let block = block.ok_or(format!("docxIndex not found: {index}"))?;
            Ok(Some(json!({"ok": true, "xml": block["originalXml"]})))
        }
        "save" => {
            let original = read(path(command, "path")?)?;
            let archive = DocxArchive::open(&original)?;
            let blocks = command["blocks"]
                .as_array()
                .ok_or("blocks must be an array")?;
            let options = command.get("options").unwrap_or(&Value::Null);

            if options
                .as_object()
                .map_or(true, |object| object.values().all(Value::is_null))
            {
                let parsed = parse_document(&archive)?;
                let visible = parsed["blocks"]
                    .as_array()
                    .ok_or("parsed blocks are not an array")?
                    .iter()
                    .filter(|block| block["hidden"] != true)
                    .collect::<Vec<_>>();
                let unchanged = blocks.len() == visible.len()
                    && blocks.iter().zip(&visible).all(|(requested, existing)| {
                        requested["kind"] == "original"
                            && requested["docxIndex"] == existing["docxIndex"]
                            && requested["revision"].is_null()
                    });

                if unchanged {
                    return Ok(Some(output(command, &original)?));
                }
            }

            let bytes = save_document(&archive, blocks, options)?;
            Ok(Some(output(command, &bytes)?))
        }
        "latex2omml" => {
            let omml = latex_to_omml(path(command, "latex")?)?;
            let mathml = omml_to_mathml(&omml)?;
            Ok(Some(json!({"ok": true, "omml": omml, "mathml": mathml})))
        }
        "toc" => {
            let entries = command["entries"].as_array().cloned().unwrap_or_default();
            Ok(Some(json!({"ok": true, "xml": toc_xml(&entries)?})))
        }
        "caption" => {
            let label = path(command, "label")?;
            let number = get_number(command, "number", 0)?;
            let text = command["text"].as_str().unwrap_or("");
            Ok(Some(
                json!({"ok": true, "xml": caption_xml(label, number, text)}),
            ))
        }
        "table" => {
            let rows = get_number(command, "rows", 2)?;
            let cols = get_number(command, "cols", 2)?;
            let header = command["headerRow"].as_bool().unwrap_or(false);
            Ok(Some(
                json!({"ok": true, "xml": table_xml(rows, cols, header)}),
            ))
        }
        "textbox" => Ok(Some(json!({"ok": true, "xml": textbox_xml()}))),
        "wordart" => {
            let word = command["text"].as_str().unwrap_or("WordArt");
            let id = command["wordArtId"]
                .as_str()
                .map(ToOwned::to_owned)
                .or_else(|| command["wordArtId"].as_i64().map(|v| v.to_string()));
            Ok(Some(
                json!({"ok": true, "xml": wordart_xml(word, id.as_deref())}),
            ))
        }
        "patchChart" => {
            let xml = path(command, "xml")?;
            let patch = &command["patch"];
            Ok(Some(json!({"ok": true, "xml": patch_chart(xml, patch)?})))
        }
        "hashPassword" => {
            let password = path(command, "password")?;
            let spin = get_number(command, "spinCount", 100_000)?;
            Ok(Some(hash_password(password, spin)?))
        }
        _ => Ok(Some(
            json!({"ok": false, "error": format!("unknown command: {cmd}")}),
        )),
    }
}
