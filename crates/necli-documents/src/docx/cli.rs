//! Line-oriented JSON protocol for the DOCX module.
use super::{
    api::*,
    generate::{caption_xml, document_integer},
    protection::DEFAULT_SPIN_COUNT,
    serialization::paragraph_format_to_json,
};
use crate::{
    core::{
        json_parser::{decode_error_text, loads_strict},
        model_mapper::{json_dumps, truthy, value_repr, value_text},
    },
    infrastructure::persistence::atomic::atomic_write_bytes,
};
use serde_json::{json, Value};
use std::io::{BufRead, IsTerminal, Write};
fn camel(raw: &str) -> String {
    let mut out = String::new();
    let mut cap = false;
    for c in raw.chars() {
        if c == '_' {
            cap = true
        } else {
            out.push(if cap { c.to_ascii_uppercase() } else { c });
            cap = false
        }
    }
    out
}
fn item(input: Value) -> Value {
    Value::Object(
        input
            .as_object()
            .into_iter()
            .flat_map(|o| o.iter())
            .filter(|(_, v)| !v.is_null())
            .map(|(k, v)| (camel(k), v.clone()))
            .collect(),
    )
}
fn run_to_json(r: &Run) -> Value {
    let mut d = item(json!(r));
    d.as_object_mut()
        .unwrap()
        .retain(|k, v| v != false && k != "ins" && k != "del");
    for (key, revision) in [("ins", &r.ins), ("del", &r.del_)] {
        if let Some(rev) = revision {
            d[key] = item(json!(rev))
        }
    }
    d
}
fn block_to_json(b: &Block) -> Value {
    // Keep insertion order identical to the JSON-lines protocol, including
    // explicit null indices, false flags, and text before its run list.
    let mut d = json!({"id":b.id,"type":b.r#type,"docxIndex":b.docx_index,"hidden":b.hidden,"decorative":b.decorative});
    for (key, value) in item(json!(b)).as_object().unwrap() {
        if !matches!(key.as_str(), "runs" | "format") && d.get(key).is_none() {
            d[key] = value.clone();
        }
    }
    if let Some(fmt) = paragraph_format_to_json(b.format.as_ref()) {
        d["format"] = json!(fmt)
    }
    if let Some(runs) = &b.runs {
        d["text"] = json!(runs.iter().map(|r| r.text.as_str()).collect::<String>());
        d["runs"] = Value::Array(runs.iter().map(run_to_json).collect());
    }
    d
}
fn parsed_json(p: &ParsedDoc) -> Value {
    let styles = p
        .styles
        .values()
        .filter(|s| s.get("semiHidden") != Some(&Value::Bool(true)))
        .collect::<Vec<_>>();
    let comments = p
        .comments
        .iter()
        .map(|c| {
            item(json!({
                "id":c.id,"author":c.author,"text":c.text,"done":c.done,
                "initials":c.initials,"date":c.date,"parentId":c.parent_id,"paraId":c.para_id,
            }))
        })
        .collect::<Vec<_>>();
    let sources = p
        .sources
        .iter()
        .map(|s| {
            item(json!({
                "tag":s.tag,"type":s.r#type,"author":s.author,"corporateAuthor":s.corporate_author,
                "title":s.title,"year":s.year,"publisher":s.publisher,"url":s.url,
            }))
        })
        .collect::<Vec<_>>();
    json!({
        "ok":true,
        "blocks":p.blocks.iter().map(block_to_json).collect::<Vec<_>>(),
        "comments":comments,
        "footnotes":p.footnotes.iter().map(|v|item(json!(v))).collect::<Vec<_>>(),
        "endnotes":p.endnotes.iter().map(|v|item(json!(v))).collect::<Vec<_>>(),
        "sources":sources,
        "inks":p.inks,"protection":p.protection,
        "headerText":p.header_text,"footerText":p.footer_text,"footerHasPageNumber":p.footer_has_page_number,
        "watermarkText":p.watermark_text,"titlePg":p.title_pg,"evenAndOddHeaders":p.even_and_odd_headers,
        "headingStyleIds":p.heading_style_ids,"listParagraphStyleId":p.list_paragraph_style_id,
        "themeFonts":p.theme_fonts,"themeColors":p.theme_colors,"styles":styles,
        "docDefaults":p.doc_defaults,"numbering":p.numbering
    })
}
// Convert to an integer before clamping. Distinguish missing dimensions
// (default 2) from explicit null or malformed dimensions (an error).
fn table_dimension(value: Option<&Value>) -> Result<usize, String> {
    const BAD: &str = "table rows/cols must be integers";
    let number = match value {
        None => return Ok(2),
        Some(v) => document_integer(v).ok_or(BAD)?,
    };
    // Clamp only after conversion; the table generator applies its own
    // narrower bounds. A valid decimal may be larger than any machine integer.
    if number.as_str().starts_with('-') {
        return Ok(0);
    }
    Ok(number.as_str().parse::<usize>().unwrap_or(usize::MAX))
}

fn file_error(path: &str, error: std::io::Error) -> String {
    let message = error.to_string();
    let Some(code) = error.raw_os_error() else {
        return message;
    };
    let detail = message
        .strip_suffix(&format!(" (os error {code})"))
        .unwrap_or(&message);
    format!("[Errno {code}] {detail}: {}", value_repr(&json!(path)))
}

pub fn handle(cmd: &Value) -> Result<Option<Value>, String> {
    if !cmd.is_object() {
        return Err("command must be a JSON object".into());
    }
    let required = |k: &str| cmd.get(k).ok_or_else(|| format!("missing field: {k}"));
    let text = |k: &str| -> Result<&str, String> {
        required(k)?
            .as_str()
            .ok_or_else(|| format!("{k} must be a string"))
    };
    let read = || -> Result<ParsedDoc, String> {
        let path = text("path")?;
        parse_docx(&std::fs::read(path).map_err(|e| file_error(path, e))?)
    };
    let output = |data: &[u8], validate: bool| -> Result<Value, String> {
        if let Some(out) = cmd["out"].as_str().filter(|s| !s.is_empty()) {
            if validate {
                parse_docx(data)?;
            }
            atomic_write_bytes(out, data).map_err(|e| e.to_string())?;
        }
        Ok(json!({"ok":true,"bytes":data.len(),"out":cmd["out"]}))
    };
    let xml = |x: String| json!({"ok":true,"xml":x});
    Ok(Some(match cmd["cmd"].as_str().unwrap_or("") {
        "new" => output(&build_blank_docx(cmd["eastAsiaFont"].as_str())?, false)?,
        "parse" => parsed_json(&read()?),
        "blockXml" => {
            let p = read()?;
            let index = required("index")?;
            let b = p
                .blocks
                .iter()
                .find(|b| match (b.docx_index, index) {
                    (None, Value::Null) => true,
                    (Some(n), Value::Bool(v)) => n == i64::from(*v),
                    (Some(n), Value::Number(v)) => v.as_f64() == Some(n as f64),
                    _ => false,
                })
                .ok_or_else(|| format!("docxIndex not found: {}", value_text(index)))?;
            json!({"ok":true,"xml":b.original_xml})
        }
        "save" => output(
            &save_docx(
                &read()?,
                cmd["blocks"]
                    .as_array()
                    .map(Vec::as_slice)
                    .unwrap_or_default(),
                &cmd["options"],
            )?,
            true,
        )?,
        "latex2omml" => {
            let o = latex_to_omml(text("latex")?)?;
            json!({"ok":true,"omml":o,"mathml":omml_to_mathml(&o)?})
        }
        "toc" => xml(generate_toc_field_xml(
            cmd["entries"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default(),
        )?
        .concat()),
        "caption" => xml(caption_xml(
            &value_text(required("label")?),
            Some(
                &document_integer(required("number")?)
                    .ok_or("caption number must be an integer")?,
            ),
            &cmd.get("text")
                .filter(|v| truthy(v))
                .map(value_text)
                .unwrap_or_default(),
            false,
            None,
        )?),
        "table" => xml(generate_table_xml(
            table_dimension(cmd.get("rows"))?,
            table_dimension(cmd.get("cols"))?,
            truthy(&cmd["headerRow"]),
        )?),
        "textbox" => xml(build_textbox_paragraph_xml(
            1800000, 1080000, 1, "FFFFFF", "000000",
        )?),
        "wordart" => xml(build_word_art_paragraph_xml(
            &cmd.get("text")
                .map(value_text)
                .unwrap_or_else(|| "WordArt".into()),
            cmd["wordArtId"].as_str(),
            2700000,
            720000,
            1,
        )?),
        "patchChart" => xml(patch_chart_part_xml(text("xml")?, required("patch")?)?),
        "hashPassword" => {
            let mut result = hash_protection_password(
                required("password")?,
                cmd.get("spinCount").unwrap_or(&json!(DEFAULT_SPIN_COUNT)),
            )?;
            result["ok"] = json!(true);
            result
        }
        "quit" | "exit" => return Ok(None),
        _ => json!({"ok":false,"error":format!("unknown command: {}",value_text(&cmd["cmd"]))}),
    }))
}
pub fn main() -> std::io::Result<()> {
    let interactive = std::io::stdin().is_terminal();
    run(
        std::io::stdin().lock(),
        std::io::stdout().lock(),
        interactive,
    )
}

/// Run consecutive JSON commands over a single pair of streams.
pub fn run(mut input: impl BufRead, mut out: impl Write, interactive: bool) -> std::io::Result<()> {
    if interactive {
        eprintln!(r#"DOCX CLI — JSON-команды (help: {{"cmd":"..."}})"#)
    }
    let mut line = String::new();
    loop {
        if interactive {
            eprint!("> ");
            std::io::stderr().flush()?
        }
        line.clear();
        if input.read_line(&mut line)? == 0 {
            break;
        }
        if line.trim().is_empty() {
            continue;
        }
        let source = line.trim();
        let result = loads_strict(source)
            .map_err(|e| {
                if e.is_data() {
                    e.to_string()
                } else {
                    format!("invalid JSON: {}", decode_error_text(source, &e))
                }
            })
            .and_then(|cmd| handle(&cmd));
        let payload = match result {
            Ok(Some(v)) => v,
            Ok(None) => break,
            Err(e) => json!({"ok":false,"error":e}),
        };
        writeln!(out, "{}", json_dumps(&payload, false))?;
        out.flush()?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_lines_reports_unicode_character_offsets_and_continues() {
        let input="{\"я\": ]\n{\"cmd\":\"caption\",\"label\":\"图\",\"number\":\" ٢_٧ \",\"text\":true}\n{\"cmd\":\"quit\"}\n{bad";
        let mut out = Vec::new();
        run(input.as_bytes(), &mut out, false).unwrap();
        let lines = std::str::from_utf8(&out)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .collect::<Vec<_>>();
        assert_eq!(lines.len(), 2);
        assert_eq!(
            lines[0]["error"],
            "invalid JSON: Expecting value: line 1 column 7 (char 6)"
        );
        let xml = lines[1]["xml"].as_str().unwrap();
        assert!(xml.contains("<w:t>27</w:t>") && xml.contains(". True</w:t>"));
    }

    #[test]
    fn captions_and_contents_apply_integer_conversion_before_bounds() {
        let huge = "123456789012345678901234567890";
        let caption = handle(&json!({"cmd":"caption","label":"A","number":huge}))
            .unwrap()
            .unwrap();
        assert!(caption["xml"].as_str().unwrap().contains(huge));
        for (level, expected) in [
            (json!(false), 1),
            (json!(-3), 1),
            (json!(2.9), 2),
            (json!("٣"), 3),
            (json!(huge), 9),
        ] {
            let toc = handle(&json!({"cmd":"toc","entries":[{"level":level,"text":"Title"}]}))
                .unwrap()
                .unwrap();
            assert!(toc["xml"]
                .as_str()
                .unwrap()
                .contains(&format!(r#"<w:pStyle w:val="TOC{expected}"/>"#)));
        }
        assert_eq!(
            handle(&json!({"cmd":"caption","label":"A","number":"1.2"})).unwrap_err(),
            "caption number must be an integer"
        );
    }

    #[test]
    fn parse_fields_keep_original_json_order() {
        let block = Block {
            id: "b0".into(),
            r#type: "paragraph".into(),
            docx_index: Some(0),
            runs: Some(vec![Run {
                text: "x".into(),
                bold: true,
                ..Default::default()
            }]),
            ..Default::default()
        };
        assert_eq!(
            json_dumps(&block_to_json(&block), false),
            r#"{"id": "b0", "type": "paragraph", "docxIndex": 0, "hidden": false, "decorative": false, "text": "x", "runs": [{"text": "x", "bold": true}]}"#
        );
    }
}
