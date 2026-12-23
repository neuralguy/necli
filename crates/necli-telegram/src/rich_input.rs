use crate::{application::splitlines, core::model_mapper::value_text};
use serde_json::Value;

pub type FileRef = (String, String, Option<String>);
pub(crate) fn array(value: &Value) -> &[Value] {
    value.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub(crate) fn field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}
pub fn _inline(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Array(values) => values.iter().map(_inline).collect(),
        Value::Object(_) => {
            let text = _inline(&value["text"]);
            match field(value, "type") {
                "custom_emoji" => field(value, "alternative_text").into(),
                "mathematical_expression" => format!("{}{}$", '$', field(value, "expression")),
                "url" if text != field(value, "url") => {
                    format!("[{text}]({})", field(value, "url"))
                }
                "code" => format!("\u{60}{text}\u{60}"),
                "bold" => format!("**{text}**"),
                "italic" => format!("*{text}*"),
                _ => text,
            }
        }
        _ => String::new(),
    }
}
pub fn child_blocks(block: &Value) -> Vec<&Value> {
    if block["type"] == "list" {
        return array(&block["items"])
            .iter()
            .flat_map(|item| array(&item["blocks"]))
            .collect();
    }
    array(&block["blocks"]).iter().collect()
}
fn sections(texts: impl IntoIterator<Item = String>) -> String {
    texts
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n\n")
}
pub fn _block_text(block: &Value) -> String {
    let title = match field(block, "type") {
        "heading" => {
            return format!(
                "{} {}",
                "#".repeat(block["size"].as_u64().unwrap_or(1).min(6) as usize),
                _inline(&block["text"])
            )
        }
        "pre" => {
            let code = _inline(&block["text"]);
            let mut fence = "\u{60}".repeat(3);
            while code.contains(&fence) {
                fence.push('\u{60}');
            }
            return format!("{fence}{}\n{code}\n{fence}", field(block, "language"));
        }
        "mathematical_expression" => return format!("$$\n{}\n$$", field(block, "expression")),
        "divider" => return "---".into(),
        "table" => {
            return array(&block["cells"])
                .iter()
                .map(|row| {
                    array(row)
                        .iter()
                        .map(|cell| _inline(&cell["text"]))
                        .collect::<Vec<_>>()
                        .join(" | ")
                })
                .collect::<Vec<_>>()
                .join("\n")
        }
        "list" => {
            return array(&block["items"])
                .iter()
                .map(|item| {
                    let label = if item["has_checkbox"] == true {
                        if item["is_checked"] == true {
                            "- [x]"
                        } else {
                            "- [ ]"
                        }
                    } else {
                        item["label"]
                            .as_str()
                            .filter(|s| !s.is_empty())
                            .unwrap_or("-")
                    };
                    let body = sections(array(&item["blocks"]).iter().map(_block_text));
                    format!("{label} {}", body.replace('\n', "\n  "))
                })
                .collect::<Vec<_>>()
                .join("\n")
        }
        "details" => _inline(&block["summary"]),
        "map" => {
            return format!(
                "{}, {}",
                value_text(&block["location"]["latitude"]),
                value_text(&block["location"]["longitude"])
            )
        }
        "buttons" => return String::new(),
        _ => _inline(&block["text"]),
    };
    let mut values = vec![title];
    let caption = &block["caption"];
    if !caption.is_null() {
        values.extend([_inline(&caption["text"]), _inline(&caption["credit"])]);
    }
    values.extend(child_blocks(block).into_iter().map(_block_text));
    sections(values)
}
pub fn rich_text(message: &Value) -> String {
    sections(array(&message["blocks"]).iter().map(_block_text))
}
pub fn quote_context(text: &Value) -> String {
    let quote = _inline(&text["rich_texts"]);
    splitlines(&quote)
        .into_iter()
        .map(|line| format!("> {line}"))
        .collect::<Vec<_>>()
        .join("\n")
}
pub(crate) fn file_ref(kind: &str, media: &Value) -> Option<FileRef> {
    let id = media["file_id"].as_str()?;
    let name = if kind == "photo" {
        None
    } else {
        media["file_name"].as_str().map(str::to_owned)
    };
    Some((kind.into(), id.into(), name))
}
pub(crate) fn largest_photo(photos: &Value) -> Option<FileRef> {
    file_ref("photo", array(photos).last()?)
}
pub fn rich_files(blocks: &[Value]) -> Vec<FileRef> {
    fn walk(block: &Value, files: &mut Vec<FileRef>) {
        let kind = field(block, "type");
        match kind {
            "photo" => files.extend(largest_photo(&block["photo"])),
            "animation" | "audio" | "document" | "video" | "voice_note" => {
                files.extend(file_ref(kind, &block[kind]))
            }
            _ => {
                for child in child_blocks(block) {
                    walk(child, files);
                }
            }
        }
    }
    let mut files = vec![];
    for block in blocks {
        walk(block, &mut files);
    }
    files
}
