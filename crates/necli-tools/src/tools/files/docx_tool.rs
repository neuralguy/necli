use crate::infrastructure::documents::docx::{
    models::Block,
    parse::{inspect_docx, parse_docx, validate_docx},
};
use serde_json::Value;
use std::path::Path;
fn one_line(value: &str, limit: usize) -> String {
    let s = value.split_whitespace().collect::<Vec<_>>().join(" ");
    if s.chars().count() <= limit {
        s
    } else {
        s.chars()
            .take(limit.saturating_sub(1).max(1))
            .collect::<String>()
            + "…"
    }
}
fn block_text(b: &Block) -> String {
    let Some(runs) = &b.runs else {
        return b.preview_text.clone().unwrap_or_default();
    };
    runs.iter()
        .map(|r| {
            let text = r.text.replace('\u{c}', " [page break] ");
            if r.hidden {
                format!("[hidden: {text}]")
            } else if let Some(direction) = &r.move_revision {
                format!("[move {direction}: {text}]")
            } else if r.del_.is_some() {
                format!("[del: {text}]")
            } else if r.ins.is_some() {
                format!("[ins: {text}]")
            } else {
                text
            }
        })
        .collect()
}
fn table_preview(rows: &[Value], max_rows: usize, max_cols: usize) -> String {
    let mut rendered = vec![];
    for row in rows.iter().take(max_rows) {
        let Some(row) = row.as_array() else { continue };
        let mut vals = vec![];
        for cell in row.iter().take(max_cols) {
            let text = cell["paras"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|p| p.as_str().or_else(|| p["text"].as_str()).unwrap_or(""))
                .collect::<Vec<_>>()
                .join(" / ");
            let mut text = text;
            if cell["hasRevisions"] == true {
                text.push_str(" [revisions]");
            }
            if let Some(nested) = cell["nestedTables"].as_array() {
                text += &format!(" [nested tables: {}]", nested.len());
            }
            vals.push(text)
        }
        if row.len() > max_cols {
            vals.push("…".into())
        }
        rendered.push(vals.join(" | "))
    }
    if rows.len() > max_rows {
        rendered.push("…".into())
    }
    one_line(&rendered.join(" / "), 2000)
}
fn format_flags(b: &Block) -> String {
    let mut flags = Vec::new();
    if let Some(fmt) = &b.format {
        if let Some(a) = fmt.align.as_deref().filter(|s| !matches!(*s, "left" | "")) {
            flags.push(format!("align={a}"))
        }
        if fmt.page_break_before {
            flags.push("pageBreak".into())
        }
        if fmt.keep_next {
            flags.push("keepNext".into())
        }
    }
    if let Some(runs) = &b.runs {
        for (on, key) in [
            (runs.iter().any(|r| r.bold), "bold"),
            (runs.iter().any(|r| r.italic), "italic"),
            (runs.iter().any(|r| r.underline), "underline"),
            (runs.iter().any(|r| r.link.is_some()), "link"),
            (runs.iter().any(|r| r.note_ref.is_some()), "note"),
            (
                runs.iter()
                    .any(|r| r.comment_ids.as_ref().is_some_and(|ids| !ids.is_empty())),
                "comment",
            ),
            (runs.iter().any(|r| r.math.is_some()), "math"),
        ] {
            if on {
                flags.push(key.into())
            }
        }
    }
    if flags.is_empty() {
        String::new()
    } else {
        format!(" {{{}}}", flags.join(","))
    }
}
/// Produce the outline used by the generic paginated read tool.
pub fn read_docx_compact(path: &Path) -> Result<String, String> {
    let parsed = inspect_docx(
        &std::fs::read(path).map_err(|e| e.to_string())?,
        false,
        false,
    )?;
    let visible = parsed
        .blocks
        .iter()
        .filter(|b| !b.hidden)
        .collect::<Vec<_>>();
    let mut lines = vec![format!("[DOCX blocks: {}]", visible.len())];
    for b in visible {
        let text = || one_line(&block_text(b), 2000);
        let (kind, payload) = match b.r#type.as_str() {
            "heading" => (format!("h{}", b.level.unwrap_or(1)), text()),
            "listItem" => {
                let kind = b
                    .list
                    .as_ref()
                    .and_then(|m| m.get("kind"))
                    .and_then(Value::as_str)
                    .unwrap_or("list");
                let level = b
                    .list
                    .as_ref()
                    .and_then(|m| m.get("ilvl"))
                    .and_then(Value::as_i64)
                    .unwrap_or(0);
                (format!("li:{kind}:{level}"), text())
            }
            "paragraph"
                if b.runs.as_ref().is_some_and(|rs| {
                    !rs.is_empty()
                        && rs
                            .iter()
                            .all(|r| r.text == "\u{c}" && r.ins.is_none() && r.del_.is_none())
                }) =>
            {
                ("pageBreak".into(), String::new())
            }
            "paragraph" => ("p".into(), text()),
            "table" => {
                let rows = b
                    .table
                    .as_ref()
                    .and_then(|m| m["rows"].as_array())
                    .map(Vec::as_slice)
                    .unwrap_or_default();
                let cols = rows
                    .iter()
                    .filter_map(|r| r.as_array().map(Vec::len))
                    .max()
                    .unwrap_or(0);
                (
                    format!("table:{}x{cols}", rows.len()),
                    table_preview(rows, 3, 6),
                )
            }
            "image" => {
                let dims = match (b.image_width_px, b.image_height_px) {
                    (Some(w), Some(h)) if w != 0 && h != 0 => format!("{w}x{h}px "),
                    _ => String::new(),
                };
                (
                    "image".into(),
                    format!(
                        "{dims}align={} wrap={}",
                        b.image_align.as_deref().unwrap_or("left"),
                        b.image_wrap.as_deref().unwrap_or("inline")
                    ),
                )
            }
            _ if b.chart_display.is_some() => {
                let c = b.chart_display.as_ref().unwrap();
                (
                    "chart".into(),
                    one_line(
                        c.get("title")
                            .and_then(Value::as_str)
                            .filter(|s| !s.is_empty())
                            .or_else(|| c.get("kind")?.as_str())
                            .unwrap_or(""),
                        2000,
                    ),
                )
            }
            _ if b.formula_display.is_some() => {
                let f = b.formula_display.as_ref().unwrap();
                let text = b
                    .preview_text
                    .clone()
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| {
                        f.get("tokens")
                            .and_then(Value::as_array)
                            .into_iter()
                            .flatten()
                            .filter_map(Value::as_str)
                            .collect()
                    });
                ("math".into(), one_line(&text, 2000))
            }
            _ if b
                .field_display
                .as_ref()
                .is_some_and(|f| f["kind"] == "tocLine") =>
            {
                let f = b.field_display.as_ref().unwrap();
                let text = [b.label.as_deref(), f["left"].as_str(), f["right"].as_str()]
                    .into_iter()
                    .flatten()
                    .filter(|s| !s.is_empty())
                    .collect::<Vec<_>>()
                    .join(" | ");
                ("toc".into(), one_line(&text, 2000))
            }
            _ => (
                if b.r#type.is_empty() {
                    "object".into()
                } else {
                    b.r#type.clone()
                },
                one_line(
                    &[
                        b.label.clone(),
                        b.drawing_count.map(|n| format!("drawings={n}")),
                        b.preview_text.clone(),
                    ]
                    .into_iter()
                    .flatten()
                    .filter(|s| !s.is_empty())
                    .collect::<Vec<_>>()
                    .join(" | "),
                    2000,
                ),
            ),
        };
        lines.push(format!("{} {kind}{} | {payload}", b.id, format_flags(b)))
    }
    let mut meta = vec![];
    for (k, v) in [
        ("header", &parsed.header_text),
        ("footer", &parsed.footer_text),
    ] {
        if v.as_ref().is_some_and(|s| !s.is_empty()) {
            meta.push(k.to_owned())
        }
    }
    for (k, n) in [
        ("comments", parsed.comments.len()),
        ("footnotes", parsed.footnotes.len()),
        ("endnotes", parsed.endnotes.len()),
    ] {
        if n > 0 {
            meta.push(format!("{k}={n}"))
        }
    }
    if parsed.watermark_text.is_some() {
        meta.push("watermark".into())
    }
    if parsed.protection.is_some() {
        meta.push("protected".into())
    }
    if !meta.is_empty() {
        lines.push(format!("meta | {}", meta.join(", ")))
    }
    Ok(lines.join("\n"))
}
pub static MODEL_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    super::docx_schema::expand(
        r###"{"type":"object","properties":{"action":{"type":"string","enum":["create","edit","inspect","export_json"]},"path":{"type":"string"},"jsonPath":{"type":"string"},"blocks":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}]},"description":"Strings are paragraphs"},"ops":{"type":"array","description":"Required for edit. Targets use current bN ids","items":{"type":"object","properties":{"blocks":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}]}},"table":{"type":"object"},"chart":{"type":"object"}}}},"target":{"description":"Block id/index or array; omit for metadata"},"options":{"type":"object","description":"Document options"},"includeRaw":{"type":"boolean","description":"Expensive raw OOXML inspection","default":false},"includeMedia":{"type":"boolean","description":"Expensive media inspection","default":false},"includeMeta":{"type":"boolean","description":"Include metadata"},"overwrite":{"type":"boolean"},"eastAsiaFont":{"type":"string"}},"required":["action","path"]}"###,
    )
});
pub static INPUT_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    super::docx_schema::expand(
        r###"{"type":"object","properties":{"action":{"type":"string","enum":["create","edit","inspect","export_json"]},"path":{"type":"string"},"jsonPath":{"type":"string"},"blocks":{"$source":"_DOCX_BLOCKS_SCHEMA","description":"Strings are paragraphs"},"ops":{"type":"array","description":"Required for edit. Targets use current bN ids","items":{"type":"object","properties":{"blocks":{"$source":"_DOCX_BLOCKS_SCHEMA"},"table":{"type":"object","properties":{"width":{"oneOf":[{"type":"object","properties":{"unit":{"const":"twips"},"value":{"type":"integer","minimum":1}},"additionalProperties":false,"required":["unit","value"]},{"type":"object","properties":{"unit":{"const":"percent"},"value":{"type":"number","exclusiveMinimum":0,"maximum":100}},"additionalProperties":false,"required":["unit","value"]}]},"layout":{"enum":["fixed","autoFit"]},"align":{"enum":["left","center","right"]},"style":{"enum":["grid","striped","minimal","academic"]},"styleId":{"type":"string","minLength":1},"look":{"type":"object","properties":{"header":{"type":"boolean"},"total":{"type":"boolean"},"firstColumn":{"type":"boolean"},"lastColumn":{"type":"boolean"},"bandRows":{"type":"boolean"},"bandColumns":{"type":"boolean"}},"additionalProperties":false},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"headerRows":{"type":"integer","minimum":0},"rowProperties":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"object","properties":{"height":{"type":"integer","minimum":1},"heightRule":{"enum":["atLeast","exact"]},"cantSplit":{"type":"boolean"},"repeatHeader":{"type":"boolean"}},"additionalProperties":false,"dependentRequired":{"heightRule":["height"]}}},"additionalProperties":false},"colWidthsTwips":{"type":"array","items":{"type":"integer","minimum":1},"minItems":1},"colWidthsPct":{"type":"array","items":{"type":"number","exclusiveMinimum":0},"minItems":1},"cellMargins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"cellSpacing":{"type":"integer","minimum":0},"rowFormats":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"object","properties":{"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"margins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}}},"additionalProperties":false}},"additionalProperties":false},"columnFormats":{"type":"object","patternProperties":{"^(0|[1-9][0-9]*)$":{"type":"object","properties":{"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"margins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}}},"additionalProperties":false}},"additionalProperties":false},"structure":{"type":"array","items":{"oneOf":[{"type":"object","properties":{"op":{"enum":["insertRow","insertColumn"]},"index":{"type":"integer","minimum":0},"cells":{"type":"array","items":{"anyOf":[{"anyOf":[{"type":"string"},{"type":"object","properties":{"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"margins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}},"text":{"type":"string"},"paras":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}],"properties":{"text":{"type":"string"},"runs":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}]}},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}}},"if":{"type":"object"},"then":{"oneOf":[{"required":["text"]},{"required":["runs"]}]}}},"colSpan":{"type":"integer","minimum":1},"vMerge":{"enum":["restart","continue"]}},"oneOf":[{"required":["text"]},{"required":["paras"]},{"required":["vMerge"],"properties":{"vMerge":{"const":"continue"}},"not":{"anyOf":[{"required":["text"]},{"required":["paras"]}]}}]}]},{"type":"null"}]},"minItems":0}},"additionalProperties":false,"required":["op","index"]},{"type":"object","properties":{"op":{"enum":["deleteRow","deleteColumn"]},"index":{"type":"integer","minimum":0}},"additionalProperties":false,"required":["op","index"]},{"type":"object","properties":{"op":{"const":"merge"},"row":{"type":"integer","minimum":0},"column":{"type":"integer","minimum":0},"rowSpan":{"type":"integer","minimum":1},"colSpan":{"type":"integer","minimum":1}},"additionalProperties":false,"required":["op","row","column","rowSpan","colSpan"]},{"type":"object","properties":{"op":{"const":"split"},"row":{"type":"integer","minimum":0},"column":{"type":"integer","minimum":0}},"additionalProperties":false,"required":["op","row","column"]}]},"minItems":0},"cells":{"type":"array","items":{"type":"object","properties":{"row":{"type":"integer","minimum":0},"column":{"type":"integer","minimum":0},"vAlign":{"enum":["top","center","bottom"]},"fill":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"none"}]},"borders":{"type":"object","properties":{"top":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"left":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"bottom":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"right":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideH":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false},"insideV":{"type":"object","properties":{"style":{"enum":["single","double","dotted","dashed","thick","nil","none"]},"width":{"type":"integer","minimum":2,"maximum":96},"color":{"anyOf":[{"type":"string","pattern":"^[0-9A-Fa-f]{6}$"},{"const":"auto"}]}},"additionalProperties":false}},"additionalProperties":false},"margins":{"type":"object","properties":{"top":{"type":"integer","minimum":0},"left":{"type":"integer","minimum":0},"bottom":{"type":"integer","minimum":0},"right":{"type":"integer","minimum":0}},"additionalProperties":false},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}},"text":{"type":"string"},"paras":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}],"properties":{"text":{"type":"string"},"runs":{"type":"array","items":{"anyOf":[{"type":"object"},{"type":"string"}]}},"format":{"type":"object","properties":{"align":{"type":"string","enum":["left","center","right","justify","both"]},"spaceBefore":{"type":"integer","minimum":0},"spaceAfter":{"type":"integer","minimum":0},"lineSpacing":{"type":"number","exclusiveMinimum":0},"lineRawTwips":{"type":"integer","minimum":1},"lineRule":{"type":"string","enum":["auto","exact","atLeast"]},"indentLeft":{"type":"integer"},"indentRight":{"type":"integer"},"indentFirstLine":{"type":"integer"}},"additionalProperties":false,"if":{"required":["lineRule"],"properties":{"lineRule":{"enum":["exact","atLeast"]}}},"then":{"required":["lineRawTwips"]}}},"if":{"type":"object"},"then":{"oneOf":[{"required":["text"]},{"required":["runs"]}]}}}},"additionalProperties":false,"required":["row","column"],"not":{"required":["text","paras"]}}}},"additionalProperties":false,"not":{"anyOf":[{"required":["style","styleId"]},{"required":["colWidthsTwips","colWidthsPct"]}]}},"chart":{"$source":"CHART_PATCH_SCHEMA"}},"if":{"anyOf":[{"required":["table"]},{"required":["chart"]}]},"then":{"properties":{"op":{"const":"set"}},"required":["op"],"not":{"anyOf":[{"required":["table","chart"]},{"required":["text"]},{"required":["runs"]},{"required":["format"]},{"required":["styleId"]},{"required":["level"]},{"required":["list"]},{"required":["blocks"]}]}}}},"target":{"description":"Block id/index or array; omit for metadata"},"options":{"type":"object","description":"Document options"},"includeRaw":{"type":"boolean","description":"Expensive raw OOXML inspection","default":false},"includeMedia":{"type":"boolean","description":"Expensive media inspection","default":false},"includeMeta":{"type":"boolean","description":"Include metadata"},"overwrite":{"type":"boolean"},"eastAsiaFont":{"type":"string"}},"required":["action","path"],"allOf":[{"if":{"properties":{"action":{"const":"edit"}}},"then":{"required":["ops"]}},{"if":{"required":["jsonPath"]},"then":{"properties":{"action":{"const":"create"},"blocks":false,"options":false,"eastAsiaFont":false,"ops":false}}}]}"###,
    )
});
pub static JSON_RECIPE: LazyLock<Value> = LazyLock::new(|| {
    super::docx_schema::expand(
        r###"{"blocks":{"$source":"_DOCX_BLOCKS_SCHEMA"},"options":{"type":"object","description":"Document options"},"eastAsiaFont":{"type":"string"}}"###,
    )
});
use super::office_json::{
    assess, document_json_schema, effect, export_document_json, failure, file_path, json_path,
    load_document_json, result, write,
};
use crate::{
    core::models::{
        agent::AgentMode,
        permission::PermissionRequest,
        primitives::JsonMap,
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        documents::office_json::package_from_json,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use std::sync::LazyLock;
/// Fallible assessment for callers which propagate sandbox denials.
pub fn try_assess_permission(call: &ToolCall) -> Result<PermissionRequest, String> {
    super::office_json::try_assess(call, NAME)
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    assess(call, NAME)
}
pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    let mut tool = RegisteredTool::new(
        ToolDescriptor {
            name: NAME.into(),
            description: DESCRIPTION.into(),
            model_input_schema: Some(MODEL_SCHEMA.as_object().unwrap().clone()),
            input_schema: INPUT_SCHEMA.as_object().unwrap().clone(),
            policy: ToolPolicy {
                allowed_modes: [AgentMode::Agent, AgentMode::Swarm].into_iter().collect(),
                scheduling: "serial".into(),
                stream_phase: "inline".into(),
                allowed_roles: ["implement".into()].into_iter().collect(),
                streamed_write_capable: true,
                ..Default::default()
            },
            category: "files".into(),
            result_kind: "office".into(),
            nonblank_arguments: NONBLANK.iter().copied().map(String::from).collect(),
            ..Default::default()
        },
        ToolHandler::plain(docx),
        assess_permission,
    );
    // Validate inferred and indirect top-level file paths before requesting
    // permission, giving sandbox rejections the ordinary tool error form.
    tool.prepare = Some(std::sync::Arc::new(|call, cwd| {
        crate::application::workspace_context::use_working_dir(cwd, || {
            super::office_json::try_assess(call, NAME).map_err(|error| error.to_string())?;
            Ok(std::sync::Arc::new(()) as super::super::runtime::catalog::Prepared)
        })
    }));
    tool
});
pub fn docx(call: &ToolCall) -> ToolResult {
    docx_with_serializer(
        call,
        crate::infrastructure::documents::docx::patch::save_docx,
    )
}
/// The writer is injectable so a corrupt generated package can be rejected
/// through the same validation and publication path as a normal edit.
#[doc(hidden)]
pub fn docx_with_serializer(
    call: &ToolCall,
    save: impl FnOnce(&ParsedDoc, &[Value], &Value) -> Result<Vec<u8>, String>,
) -> ToolResult {
    execute(call, save).unwrap_or_else(|e| failure(call, NAME, e))
}
use crate::{
    core::model_mapper::{truthy, value_repr, value_text},
    infrastructure::documents::docx::{
        blank::build_blank_docx,
        models::{ParsedDoc, Run},
        section::read_section_settings,
        serialization::paragraph_format_to_json,
    },
};
use serde_json::json;
const NAME: &str = "docx";
const DESCRIPTION:&str="Create, edit, inspect, or export DOCX to JSON. Load the docx-mastery skill for syntax and examples";
const NONBLANK: &[&str] = &["path", "jsonPath"];
fn camel(key: &str) -> String {
    let mut out = String::new();
    let mut cap = false;
    for c in key.chars() {
        if c == '_' {
            cap = true
        } else {
            out.push(if cap { c.to_ascii_uppercase() } else { c });
            cap = false
        }
    }
    out
}
pub fn run_json(run: &Run, raw: bool) -> Value {
    let mut d = JsonMap::new();
    for (k, v) in json!(run).as_object().unwrap() {
        if v.is_null() || v == false || (!raw && k == "raw_r_pr") {
            continue;
        }
        let mut v = v.clone();
        if k == "ins" || k == "del_" {
            v.as_object_mut().unwrap().retain(|_, x| !x.is_null());
        }
        d.insert(camel(k), v);
    }
    Value::Object(d)
}
pub fn block_json(b: &Block, raw: bool, media: bool) -> Value {
    let mut d = json!({"id":b.id,"type":b.r#type,"docxIndex":b.docx_index});
    for (k, v) in json!(b).as_object().unwrap() {
        if v.is_null()
            || matches!(
                k.as_str(),
                "id" | "type"
                    | "docx_index"
                    | "format"
                    | "runs"
                    | "hidden"
                    | "decorative"
                    | "sdt_shell"
                    | "original_xml"
                    | "raw_p_pr"
                    | "image_data_url"
            )
        {
            continue;
        }
        d[camel(k)] = v.clone()
    }
    if !raw {
        if let Some(chart) = d.get_mut("chartDisplay").and_then(Value::as_object_mut) {
            chart.remove("originalXml");
        }
    }
    if let Some(fmt) = paragraph_format_to_json(b.format.as_ref()) {
        d["format"] = json!(fmt)
    }
    if let Some(runs) = &b.runs {
        d["text"] = json!(runs
            .iter()
            .filter(|r| !r.hidden)
            .map(|r| r.text.as_str())
            .collect::<String>());
        d["runs"] = Value::Array(runs.iter().map(|r| run_json(r, raw)).collect());
    }
    if raw {
        d["rawPPr"] = json!(b.raw_p_pr);
        d["originalXml"] = json!(b.original_xml)
    }
    if media && b.image_data_url.as_ref().is_some_and(|s| !s.is_empty()) {
        d["imageDataUrl"] = json!(b.image_data_url)
    }
    d
}
pub fn doc_meta_json(p: &ParsedDoc) -> Value {
    json!({"sectionReferences":p.extras["sectionReferences"],"headerText":p.header_text,"footerText":p.footer_text,"footerHasPageNumber":p.footer_has_page_number,"watermarkText":p.watermark_text,"titlePg":p.title_pg,"evenAndOddHeaders":p.even_and_odd_headers,"comments":p.comments,"footnotes":p.footnotes,"endnotes":p.endnotes,"sources":p.sources,"protection":p.protection,"themeFonts":p.theme_fonts,"themeColors":p.theme_colors,"section":read_section_settings(p),"inkCount":p.inks.len()})
}
fn target_token(raw: &Value) -> Result<String, String> {
    let input = if raw.is_object() {
        ["id", "sourceId", "docxIndex", "index"]
            .into_iter()
            .map(|k| &raw[k])
            .find(|v| !v.is_null())
            .ok_or_else(|| {
                format!(
                    "DOCX target object must contain id/index, got {}",
                    value_repr(raw)
                )
            })?
    } else {
        raw
    };
    if input.is_boolean() {
        return Err(format!("DOCX target not found: {}", value_repr(input)));
    }
    if let Some(n) = input.as_f64().filter(|n| n.fract() == 0.) {
        return Ok((n as i64).to_string());
    }
    Ok(value_text(input).trim().to_owned())
}
fn matches_target(b: &Block, token: &str) -> bool {
    b.id == token
        || (token.bytes().all(|b| b.is_ascii_digit())
            && b.docx_index.is_some()
            && token.parse::<i64>().ok() == b.docx_index)
}
fn not_found(raw: &Value) -> String {
    format!(
        "DOCX target not found: {}. Re-read the document for current block ids",
        value_repr(raw)
    )
}
fn targets(target: &Value) -> &[Value] {
    target
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_else(|| std::slice::from_ref(target))
}
pub fn inspect(p: &ParsedDoc, args: &Value) -> Result<Value, String> {
    let target = if args["target"].is_null() {
        &args["targets"]
    } else {
        &args["target"]
    };
    let mut payload = json!({});
    if !target.is_null() {
        let mut selected = vec![];
        for raw in targets(target) {
            let token = target_token(raw)?;
            let b = p
                .blocks
                .iter()
                .find(|b| !b.hidden && matches_target(b, &token))
                .ok_or_else(|| not_found(raw))?;
            selected.push(block_json(
                b,
                args["includeRaw"] == true,
                args["includeMedia"] == true,
            ));
        }
        payload["blocks"] = Value::Array(selected);
    }
    if args["includeMeta"].as_bool().unwrap_or(target.is_null()) {
        payload["meta"] = doc_meta_json(p);
    }
    if payload == json!({}) {
        payload["blocks"] = json!([]);
    }
    Ok(payload)
}
fn write_result(
    call: &ToolCall,
    path: &Path,
    bytes: &[u8],
    changed: &str,
    resource: &str,
) -> Result<ToolResult, String> {
    let p = validate_docx(bytes)?;
    let n = p.blocks.iter().filter(|b| !b.hidden).count();
    let mut details = format!(
        "{} bytes · {n} blocks. Re-read only if you need current block ids/content",
        bytes.len()
    );
    if let Some(sections) = p.extras["sectionReferences"]
        .as_array()
        .filter(|s| s.len() > 1)
    {
        for kind in ["header", "footer"] {
            if let Some(id) = sections.last().and_then(|s| s[kind].as_str()) {
                let shared = sections.iter().filter(|s| s[kind] == id).count();
                details += &format!(
                    ". Final default {kind} used by {shared}/{} sections",
                    sections.len()
                );
            }
        }
    }
    write(
        call,
        path,
        bytes,
        format!("DOCX {changed}: {} · {details}", path.display()),
        details,
        resource,
    )
}
fn execute(
    call: &ToolCall,
    save: impl FnOnce(&ParsedDoc, &[Value], &Value) -> Result<Vec<u8>, String>,
) -> Result<ToolResult, String> {
    let mut args = Value::Object(call.args.clone());
    let action = args["action"].as_str().ok_or("missing action")?.to_owned();
    let raw = args["path"].as_str().ok_or("missing path")?.to_owned();
    let path = file_path(&raw, ".docx", true)?;
    let mut source = None;
    let data = if action == "create" {
        if path.exists() && args["overwrite"] != true {
            return Err(format!("file already exists: {}", path.display()));
        }
        if let Some(s) = args["jsonPath"].as_str() {
            source = Some(json_path(s)?);
            args = Value::Object(load_document_json(
                source.as_deref().unwrap(),
                &path,
                &document_json_schema(NAME, JSON_RECIPE.as_object().unwrap()),
            )?);
            if let Some(parts) = args["parts"].as_object() {
                return write_result(call, &path, &package_from_json(parts)?, "created", &raw);
            }
        }
        build_blank_docx(args["eastAsiaFont"].as_str())?
    } else {
        if !path.is_file() {
            return Err(format!("DOCX file not found: {raw}"));
        }
        std::fs::read(&path).map_err(|e| e.to_string())?
    };
    match action.as_str() {
        "export_json" => export_document_json(call, &path, &data),
        "inspect" => {
            let parsed = inspect_docx(
                &data,
                args["includeRaw"] == true,
                args["includeMedia"] == true,
            )?;
            let mut payload = inspect(&parsed, &args)?;
            let mut inspected = result(
                call,
                &path,
                payload.to_string(),
                vec![effect("read", &path.to_string_lossy())],
                None,
            );
            if let Some(blocks) = payload["blocks"].as_array_mut() {
                for (block, target) in blocks.iter_mut().zip(targets(&args["target"])) {
                    block.as_object_mut().unwrap().retain(|key, value| {
                        !matches!(key.as_str(), "id" | "docxIndex") || value != target
                    });
                }
                inspected.model_output = Some(payload.to_string());
            }
            Ok(inspected)
        }
        "create" | "edit" => {
            let parsed = parse_docx(&data)?;
            let mut options = args["options"].clone();
            if options.is_null() {
                options = json!({})
            }
            for key in [
                "header",
                "headerFirst",
                "headerEven",
                "footer",
                "footerFirst",
                "footerEven",
            ] {
                if let Some(paras) = options
                    .get_mut(key)
                    .and_then(|v| v.get_mut("paras"))
                    .and_then(Value::as_array_mut)
                {
                    for p in paras {
                        if p.is_string() {
                            *p = json!({"text":p});
                        }
                        p["runs"] = runs_from_spec(p)?;
                    }
                }
            }
            let blocks = if action == "create" {
                let blocks =
                    blocks_to_final(&parsed, &args["blocks"], source.as_deref(), &mut options)?;
                if blocks.is_empty() {
                    vec![json!({"kind":"original","docxIndex":0})]
                } else {
                    blocks
                }
            } else {
                apply_edit_ops_with_options(
                    &parsed,
                    args["ops"].as_array().ok_or("missing ops")?,
                    &mut options,
                )?
            };
            let bytes = save(&parsed, &blocks, &options)?;
            write_result(
                call,
                &path,
                &bytes,
                if action == "create" {
                    "created"
                } else {
                    "updated"
                },
                &raw,
            )
        }
        _ => Err(format!("unsupported action: {action}")),
    }
}
fn normalize_run(run: &Value) -> Result<Value, String> {
    if run.is_string() {
        return Ok(json!({"text":run}));
    }
    if !run.is_object() {
        return Err("run must be a string or object".into());
    }
    let mut out = run.clone();
    if run.get("size").is_some()
        && run.get("sizeHalfPoints").is_none()
        && run.get("size_half_points").is_none()
    {
        let n = crate::core::json_parser::coerce_json_float(&run["size"])
            .ok_or("run.size must be numeric points")?;
        out.as_object_mut().unwrap().remove("size");
        if !n.is_finite() || n <= 0. {
            return Err("run.size must be a finite positive number".into());
        }
        out["sizeHalfPoints"] = json!(((2. * n).round_ties_even() as i64).max(1));
    }
    for key in ["superscript", "subscript"] {
        if out
            .as_object_mut()
            .unwrap()
            .remove(key)
            .is_some_and(|v| truthy(&v))
        {
            out["vertAlign"] = json!(key)
        }
    }
    if run["link"].is_string() {
        out["link"] = json!({"href":run["link"]})
    }
    if run.get("latex").is_some() {
        let omml = crate::infrastructure::documents::docx::mathml::latex_to_omml(&value_text(
            &run["latex"],
        ))?;
        out["text"] = json!("");
        out.as_object_mut().unwrap().remove("latex");
        out["math"] = json!({"omml":format!("<m:oMath>{omml}</m:oMath>")});
    }
    if out.get("text").is_none() {
        out["text"] = json!("")
    }
    Ok(out)
}
fn runs_from_spec(spec: &Value) -> Result<Value, String> {
    if spec["runs"].is_null() {
        return Ok(json!([{"text":spec.get("text").map(value_text).unwrap_or_default()}]));
    }
    spec["runs"]
        .as_array()
        .ok_or("block.runs must be an array")?
        .iter()
        .map(normalize_run)
        .collect::<Result<Vec<_>, _>>()
        .map(Value::Array)
}
fn num_kind(info: &JsonMap) -> Option<&'static str> {
    let levels = info.get("levels")?.as_object()?;
    if levels.is_empty() {
        None
    } else if levels.values().any(|entry| entry["numFmt"] == "bullet") {
        Some("bullet")
    } else {
        Some("ordered")
    }
}

fn ensure_num_id(
    p: &ParsedDoc,
    kind: &str,
    level: i64,
    options: &mut Value,
) -> Result<String, String> {
    use crate::infrastructure::documents::docx::blank::{
        BLANK_BULLET_NUM_ID, BLANK_ORDERED_NUM_ID,
    };
    let key = level.to_string();
    if let Some((id, _)) = p
        .numbering
        .iter()
        .find(|(_, info)| num_kind(info) == Some(kind) && !info["levels"][&key].is_null())
    {
        return Ok(id.clone());
    }
    let preferred = if kind == "bullet" {
        BLANK_BULLET_NUM_ID
    } else {
        BLANK_ORDERED_NUM_ID
    };
    let defs = options
        .as_object_mut()
        .ok_or("options must be an object")?
        .entry("numbering")
        .or_insert_with(|| json!({}))
        .as_object_mut()
        .ok_or("numbering must be an object")?
        .entry("newDefs")
        .or_insert_with(|| json!([]))
        .as_array_mut()
        .ok_or("numbering.newDefs must be an array")?;
    if let Some(def) = defs
        .iter()
        .find(|d| d["kind"] == kind && d["levels"].is_null())
    {
        return Ok(value_text(&def["numId"]));
    }
    let mut id = preferred.parse::<i64>().map_err(|e| e.to_string())?;
    let used = p
        .numbering
        .keys()
        .filter_map(|s| s.parse::<i64>().ok())
        .chain(
            defs.iter()
                .filter_map(|d| value_text(&d["numId"]).parse::<i64>().ok()),
        );
    if used.clone().any(|n| n == id) {
        id = used
            .max()
            .unwrap_or_default()
            .checked_add(1)
            .ok_or("numbering id overflow")?;
    }
    defs.push(json!({"numId":id, "kind":kind}));
    Ok(id.to_string())
}

fn value_kind(value: &Value) -> &'static str {
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(n) if n.is_f64() => "float",
        Value::Number(_) => "int",
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}

fn block_integer(value: &Value) -> Result<i64, String> {
    use crate::core::json_parser::parse_decimal_integer;
    let number = match value {
        Value::Number(n) => n.clone(),
        Value::Bool(v) => return Ok(i64::from(*v)),
        Value::String(s) => {
            let Some(Value::Number(n)) = parse_decimal_integer(s) else {
                return Err(format!(
                    "invalid literal for int() with base 10: {}",
                    value_repr(value)
                ));
            };
            n
        }
        _ => {
            return Err(format!(
                "int() argument must be a string, a bytes-like object or a real number, not '{}'",
                value_kind(value)
            ))
        }
    };
    Ok(number.as_i64().unwrap_or_else(|| {
        number.as_f64().unwrap_or_else(|| {
            if number.as_str().starts_with('-') {
                f64::NEG_INFINITY
            } else {
                f64::INFINITY
            }
        }) as i64
    }))
}

fn list_level(value: &Value) -> Result<i64, String> {
    if !truthy(value) {
        return Ok(0);
    }
    let level = block_integer(value)?;
    if !(0..=8).contains(&level) {
        return Err("list levels must be between 0 and 8".into());
    }
    Ok(level)
}

fn resolve_list_spec(
    p: &ParsedDoc,
    spec: &Value,
    previous: Option<&JsonMap>,
    options: &mut Value,
) -> Result<Value, String> {
    let list = &spec["list"];
    let fallback_kind = previous
        .and_then(|m| m.get("kind"))
        .unwrap_or(&spec["kind"]);
    let supplied_kind = match list {
        Value::Object(_) => list.get("kind").unwrap_or(fallback_kind),
        Value::Null | Value::String(_) if !truthy(list) => fallback_kind,
        Value::String(_) => list,
        _ => {
            let kind = value_kind(list);
            return Err(format!(
                "list must be a bullet or ordered string or a {{kind, numId, ilvl}} object, got {kind}"
            ));
        }
    };
    let kind = if !truthy(supplied_kind)
        || matches!(supplied_kind.as_str(), Some("bullet" | "unordered"))
    {
        "bullet"
    } else if supplied_kind == "ordered" {
        "ordered"
    } else {
        return Err("list kind must be bullet or ordered".into());
    };
    let level = list
        .get("ilvl")
        .or_else(|| spec.get("level"))
        .or_else(|| previous?.get("ilvl"))
        .unwrap_or(&Value::Null);
    let ilvl = list_level(level)?;
    let id = if truthy(&list["numId"]) {
        value_text(&list["numId"])
    } else if let Some(id) = previous
        .filter(|m| m.get("kind").is_some_and(|v| v == kind))
        .and_then(|m| m.get("numId")?.as_str())
        .filter(|id| {
            p.numbering
                .get(*id)
                .is_some_and(|info| !info["levels"][ilvl.to_string()].is_null())
        })
    {
        id.to_owned()
    } else {
        ensure_num_id(p, kind, ilvl, options)?
    };
    Ok(json!({"kind":kind,"numId":id,"ilvl":ilvl}))
}
fn normalize_cell_para(para: &mut Value) -> Result<(), String> {
    if para.is_string() {
        return Ok(());
    }
    let obj = para.as_object().ok_or_else(|| {
        format!(
        "table cell paragraph must be a string or {{'text': str}} / {{'runs': [runs]}}, got {}: {}",
        value_kind(para), value_repr(para)
    )
    })?;
    if let Some(runs) = obj.get("runs") {
        if !runs.is_array() {
            return Err(format!(
                "table cell paragraph.runs must be an array, got {}: {}",
                value_kind(runs),
                value_repr(runs)
            ));
        }
        para["runs"] = runs_from_spec(para)?;
    } else if !obj.contains_key("text") {
        let mut keys = obj.keys().collect::<Vec<_>>();
        keys.sort();
        return Err(format!(
            r#"table cell paragraph object requires "text" or "runs". Got keys: {}"#,
            value_repr(&json!(keys))
        ));
    }
    Ok(())
}

fn simple_table_model(spec: &Value) -> Result<Value, String> {
    let rows = spec["rows"]
        .as_array()
        .filter(|v| !v.is_empty())
        .ok_or("table.rows must be a non-empty array")?;
    let header = spec["header"]
        .as_bool()
        .unwrap_or(spec["headerRow"] == true);
    let header_count = spec["headerRows"].as_u64().unwrap_or(u64::from(header)) as usize;
    let mut out = vec![];
    for (i, row) in rows.iter().enumerate() {
        let mut cells = vec![];
        for raw in row.as_array().ok_or("each table row must be an array")? {
            let mut cell = if raw.is_object() {
                raw.clone()
            } else {
                json!({"paras":[value_text(raw)]})
            };
            if cell.get("paras").is_none() {
                if let Some(text) = cell.get("text") {
                    cell["paras"] = json!([value_text(text)]);
                    cell.as_object_mut().unwrap().remove("text");
                } else if cell["vMerge"] == "continue" {
                    cell["paras"] = json!([""]);
                } else {
                    let mut keys = cell
                        .as_object()
                        .unwrap()
                        .keys()
                        .cloned()
                        .collect::<Vec<_>>();
                    keys.sort();
                    let description = if keys.is_empty() {
                        "empty object".to_owned()
                    } else {
                        keys.join(", ")
                    };
                    return Err(format!(
                        r#"table cell requires 'text' or 'paras', got keys: ({description}). A bare {{'runs': [...]}} is NOT a valid cell, wrap it as {{"paras": [{{"runs": [...]}}]}} (paras items may also be plain strings)"#
                    ));
                }
            }
            for para in cell["paras"]
                .as_array_mut()
                .ok_or("table cell 'paras' must be an array")?
            {
                normalize_cell_para(para)?;
            }
            if !truthy(&spec["style"]) && !truthy(&spec["styleId"]) && i < header_count {
                if cell.get("bold").is_none() {
                    cell["bold"] = json!(true);
                }
                if cell.get("fill").is_none() {
                    cell["fill"] = json!("D9EAF7");
                }
            }
            cells.push(cell)
        }
        out.push(cells)
    }
    let mut model = json!({"rows":out,"header":header});
    for k in [
        "colWidthsPct",
        "colWidthsTwips",
        "cellMargins",
        "cellSpacing",
        "width",
        "layout",
        "style",
        "styleId",
        "look",
        "align",
        "borders",
        "headerRows",
        "rowProperties",
    ] {
        if !spec[k].is_null() {
            model[k] = spec[k].clone()
        }
    }
    Ok(model)
}
fn blocks_to_final(
    p: &ParsedDoc,
    blocks: &Value,
    source: Option<&Path>,
    options: &mut Value,
) -> Result<Vec<Value>, String> {
    if blocks.is_null() {
        return Ok(vec![]);
    }
    let mut out = vec![];
    for spec in blocks.as_array().ok_or("blocks must be an array")? {
        let b = if spec.is_string() {
            json!({"text":spec})
        } else if spec.is_object() {
            spec.clone()
        } else {
            return Err("block must be a string or object".into());
        };
        let typ = b["type"].as_str().unwrap_or("p").trim().to_owned();
        let low = typ.to_lowercase();
        let h = low
            .strip_prefix('h')
            .and_then(|s| s.parse::<i64>().ok())
            .filter(|n| (1..=9).contains(n));
        let entry = match low.as_str() {
            "pagebreak" | "page_break" => {
                json!({"kind":"xml","xml":r#"<w:p><w:r><w:br w:type="page"/></w:r></w:p>"#})
            }
            "sectionbreak" => {
                let mut settings = read_section_settings(p);
                if let Some(extra) = b["section"].as_object() {
                    settings.extend(extra.clone());
                }
                json!({"kind":"sectionBreak","section":settings})
            }
            "image" => image_block(&b, source)?,
            "chart" => {
                let mut chart = if b["chart"].is_object() {
                    b["chart"].clone()
                } else {
                    b.clone()
                };
                if let Some(map) = chart.as_object_mut() {
                    map.remove("type");
                }
                json!({"kind":"chart","chart":chart})
            }
            "table" => json!({"kind":"table","table":simple_table_model(&b)?}),
            "math" | "equation" => {
                use crate::infrastructure::documents::docx::mathml::{
                    latex_to_omml, math_paragraph_xml,
                };
                let latex = b["latex"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .ok_or("math block requires latex")?;
                let xml = math_paragraph_xml(
                    &latex_to_omml(latex)?,
                    b["align"].as_str().unwrap_or("center"),
                )?;
                json!({"kind":"xml","xml":xml})
            }
            "caption" => {
                let f = normalize_run(&b)?;
                let style = crate::infrastructure::documents::docx::patch::coerce_run(&f)?;
                let number = b
                    .get("number")
                    .map(block_integer)
                    .transpose()?
                    .map(serde_json::Number::from);
                let xml = crate::infrastructure::documents::docx::generate::caption_xml(
                    &b.get("label")
                        .filter(|v| truthy(v))
                        .map(value_text)
                        .unwrap_or_else(|| "Figure".into()),
                    number.as_ref(),
                    &b.get("text")
                        .filter(|v| truthy(v))
                        .map(value_text)
                        .unwrap_or_default(),
                    truthy(&b["keepNext"]),
                    Some(&style),
                )?;
                json!({"kind":"xml","xml":xml})
            }
            "toc" => json!({"kind":"toc","entries":b["entries"]}),

            _ => {
                let mut block = if matches!(low.as_str(), "p" | "paragraph") {
                    json!({"type":"paragraph","runs":runs_from_spec(&b)?})
                } else if matches!(low.as_str(), "heading" | "h") || h.is_some() {
                    let level = if b["level"].is_null() {
                        h.unwrap_or(1)
                    } else {
                        block_integer(&b["level"])?
                    };
                    json!({"type":"heading","level":level,"runs":runs_from_spec(&b)?})
                } else if matches!(low.as_str(), "li" | "list" | "listitem") {
                    // The friendly level is a list-ilvl fallback, not a heading level.
                    // Do not leak it or the unnormalised input fields into the model.
                    let runs = runs_from_spec(&b)?;
                    let list = resolve_list_spec(p, &b, None, options)?;
                    json!({"type":"listItem","runs":runs,"list":list})
                } else {
                    return Err(format!("unsupported DOCX block type: {typ}"));
                };
                if truthy(&b["styleId"]) {
                    block["styleId"] = b["styleId"].clone();
                }
                if !b["format"].is_null() {
                    block["format"] = b["format"].clone();
                }
                json!({"kind":"generated","block":block})
            }
        };
        out.push(entry);
    }
    Ok(out)
}
fn apply_set(b: &Block, op: &Value, p: &ParsedDoc, options: &mut Value) -> Result<Value, String> {
    let has_text = op.get("text").is_some();
    let has_runs = op.get("runs").is_some();
    if has_text && has_runs {
        return Err("set accepts either text or runs, not both".into());
    }
    if op.get("chart").is_some() {
        let chart = b
            .chart_display
            .as_ref()
            .ok_or("set.chart requires a supported chart target")?;
        return Ok(
            json!({"kind":"chartPatch","xml":b.original_xml,"partPath":chart["partPath"],"changes":op["chart"]}),
        );
    }
    if op.get("table").is_some() {
        if b.r#type != "table" {
            return Err("set.table requires a table target".into());
        }
        let mut table = op["table"].clone();
        if let Some(cells) = table.get_mut("cells").and_then(Value::as_array_mut) {
            for cell in cells {
                if let Some(paras) = cell.get_mut("paras").and_then(Value::as_array_mut) {
                    for para in paras {
                        normalize_cell_para(para)?;
                    }
                }
            }
        }
        if let Some(changes) = table.get_mut("structure").and_then(Value::as_array_mut) {
            for change in changes {
                if let Some(cells) = change.get_mut("cells").and_then(Value::as_array_mut) {
                    for cell in cells {
                        if !cell.is_null() {
                            *cell =
                                simple_table_model(&json!({"rows":[[cell]]}))?["rows"][0][0].clone()
                        }
                    }
                }
            }
        }
        return Ok(json!({"kind":"tablePatch","xml":b.original_xml,"table":table}));
    }
    let is_text = matches!(b.r#type.as_str(), "paragraph" | "heading" | "listItem");
    if has_text {
        if !is_text || b.original_xml.is_none() {
            return Err(
                "text-only set requires a text paragraph. Use replace for this block".into(),
            );
        }
        let mut signatures = vec![];
        for r in b.runs.iter().flatten() {
            if r.hidden
                || r.math.is_some()
                || r.note_ref.is_some()
                || r.link.is_some()
                || r.ruby.is_some()
                || r.ref_field.is_some()
                || r.instr_field.is_some()
                || r.xe_term.is_some()
                || r.ins.is_some()
                || r.del_.is_some()
                || r.text.contains('\u{c}')
            {
                return Err(
                    "set(text) is ambiguous for structured or revised runs. Use runs or replace"
                        .into(),
                );
            }
            let mut v = run_json(r, true);
            v.as_object_mut().unwrap().remove("text");
            signatures.push(v)
        }
        if signatures.windows(2).any(|s| s[0] != s[1]) {
            return Err("set(text) is ambiguous for mixed-format runs. Use runs or replace".into());
        }
    }
    if !is_text {
        return Err(format!(
            "set is supported only for text blocks, got {}. Use replace instead",
            b.r#type
        ));
    }
    let raw = b.original_xml.as_deref().ok_or("missing paragraph XML")?;
    let source = if has_text {
        crate::infrastructure::documents::docx::text_patch::patch_paragraph_texts(
            raw,
            &value_text(&op["text"]),
            false,
        )
        .ok_or("cannot preserve this paragraph with a surgical text patch. Use replace with runs")?
    } else {
        raw.to_owned()
    };
    let mut m = json!({"type":"paragraph", "sourceXml":source});
    if has_runs {
        m["runs"] = runs_from_spec(op)?;
    }
    for key in ["format", "styleId"] {
        if let Some(v) = op.get(key) {
            m[key] = v.clone();
        }
    }
    if op.get("list").is_some() || (b.list.is_some() && op.get("level").is_some()) {
        m["list"] = resolve_list_spec(p, op, b.list.as_ref(), options)?;
        if b.r#type == "heading" {
            m["type"] = json!("listItem");
        }
    } else if let Some(level) = op.get("level") {
        if level.as_i64() == Some(0) {
            return Err("heading levels start at 1".into());
        }
        m["type"] = json!("heading");
        m["level"] = level.clone();
    }
    Ok(json!({"kind":"generated","block":m}))
}
pub fn apply_edit_ops(p: &ParsedDoc, ops: &[Value]) -> Result<Vec<Value>, String> {
    apply_edit_ops_with_options(p, ops, &mut json!({}))
}
fn apply_edit_ops_with_options(
    p: &ParsedDoc,
    ops: &[Value],
    options: &mut Value,
) -> Result<Vec<Value>, String> {
    let mut items = p
        .blocks
        .iter()
        .filter(|b| !b.hidden && b.docx_index.is_some())
        .map(|b| (Some(b), json!({"kind":"original","docxIndex":b.docx_index})))
        .collect::<Vec<_>>();
    for op in ops {
        let kind = op["op"].as_str().unwrap_or("").to_lowercase();
        let where_ = op["where"].as_str().unwrap_or("after").to_lowercase();
        if !matches!(kind.as_str(), "insert" | "delete" | "replace" | "set") {
            return Err("edit op must be insert, replace, delete, or set".into());
        }
        let mut indexes = vec![];
        if kind != "insert" || matches!(where_.as_str(), "before" | "after") {
            for raw in targets(&op["target"]) {
                let token = target_token(raw)?;
                let i = items
                    .iter()
                    .position(|(b, _)| b.is_some_and(|b| matches_target(b, &token)))
                    .ok_or_else(|| not_found(raw))?;
                if !indexes.contains(&i) {
                    indexes.push(i)
                }
            }
            if kind != "delete" && indexes.len() != 1 {
                return Err(format!(
                    "{} targets exactly one block",
                    if kind == "insert" {
                        "insert before or after"
                    } else {
                        &kind
                    }
                ));
            }
        }
        if matches!(kind.as_str(), "delete" | "replace")
            && indexes
                .iter()
                .any(|i| items[*i].0.is_some_and(|b| b.drawing_count.is_some()))
            && op["wholeParagraph"] != true
        {
            return Err("mixed drawing paragraph: set wholeParagraph:true to remove all text and drawings together".into());
        }
        match kind.as_str() {
            "delete" => {
                indexes.sort_unstable();
                for i in indexes.iter().rev() {
                    items.remove(*i);
                }
            }
            "set" => {
                let i = indexes[0];
                let (Some(b), f) = &mut items[i] else {
                    unreachable!()
                };
                if f["kind"] != "original" {
                    return Err("a block may be set only once per docx call. Combine desired changes in one set op".into());
                }
                *f = apply_set(b, op, p, options)?;
                f["sourceIndex"] = json!(b.docx_index);
            }
            _ => {
                let replace = kind == "replace";
                let pos = if replace {
                    indexes[0]
                } else {
                    match where_.as_str() {
                        "start" | "begin" => 0,
                        "end" | "append" => items.len(),
                        "before" => indexes[0],
                        "after" => indexes[0] + 1,
                        _ => return Err("insert.where must be start, end, before, or after".into()),
                    }
                };
                let mut new = blocks_to_final(p, &op["blocks"], None, options)?;
                if new.is_empty() {
                    return Err(format!(
                        "{kind} requires non-empty blocks. Use delete to remove a block"
                    ));
                }
                if let Some(b) = indexes.first().and_then(|i| items[*i].0) {
                    if b.sdt_shell
                        .as_ref()
                        .is_some_and(|s| s.contains_key("group"))
                    {
                        for item in &mut new {
                            item["sdtAnchor"] = json!(b.docx_index);
                        }
                    }
                    if replace && !new.is_empty() {
                        new[0]["sourceIndex"] = json!(b.docx_index);
                    }
                }
                items.splice(
                    pos..pos + usize::from(replace),
                    new.into_iter().map(|f| (None, f)),
                );
            }
        }
    }
    Ok(items.into_iter().map(|(_, f)| f).collect())
}
fn image_block(spec: &Value, source: Option<&Path>) -> Result<Value, String> {
    use base64::{engine::general_purpose::STANDARD, Engine};
    let raw = spec["path"]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("image block requires path")?;
    let path = if let Some(source) = source {
        super::office_json::resolve_json_asset(raw, source)?
    } else {
        crate::application::workspace_context::resolve_path(raw, None).map_err(|e| e.to_string())?
    };
    if !path.is_file() {
        return Err(format!("image file not found: {raw}"));
    }
    let data = std::fs::read(&path).map_err(|e| e.to_string())?;
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    let mime = spec["mime"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or(match ext.as_str() {
            "png" => "image/png",
            "jpeg" | "jpg" | "jpe" => "image/jpeg",
            "gif" => "image/gif",
            "bmp" => "image/bmp",
            "webp" => "image/webp",
            "svg" => "image/svg+xml",
            "tif" | "tiff" => "image/tiff",
            "emf" => "image/emf",
            "wmf" => "image/wmf",
            _ => "",
        })
        .to_lowercase();
    let mime = if mime == "image/svg" {
        "image/svg+xml"
    } else {
        &mime
    };
    if !mime.starts_with("image/") {
        return Err(format!(
            "cannot determine image MIME type: {}",
            path.file_name().unwrap_or_default().to_string_lossy()
        ));
    }
    let actual = crate::infrastructure::documents::docx::patch::image_mime(&data)?;
    if mime != actual && !(mime == "image/jpg" && actual == "image/jpeg") {
        return Err(format!(
            "image MIME mismatch: expected {mime}, detected {actual}"
        ));
    }
    let dim = |key: &str| -> Result<Option<f64>, String> {
        let v = &spec[key];
        if v.is_null() {
            return Ok(None);
        }
        v.as_f64()
            .or_else(|| v.as_str()?.parse().ok())
            .map(Some)
            .ok_or_else(|| "image widthPx/heightPx must be numeric".to_owned())
    };
    let (w, h) = (dim("widthPx")?, dim("heightPx")?);
    let auto_size = w.is_none() && h.is_none();
    let (w, h) = if let (Some(w), Some(h)) = (w, h) {
        (w, h)
    } else {
        let size = imagesize::blob_size(&data).map_err(|e| e.to_string())?;
        let (iw, ih) = (size.width as f64, size.height as f64);
        let scale = if let Some(w) = w {
            w / iw.max(1.)
        } else if let Some(h) = h {
            h / ih.max(1.)
        } else {
            1.
        };
        (iw * scale, ih * scale)
    };
    let mut image = json!({"mime":mime,"base64":STANDARD.encode(data),"widthPx":w,"heightPx":h,"autoSize":auto_size});
    for key in ["align", "wrap"] {
        if !spec[key].is_null() {
            image[key] = spec[key].clone()
        }
    }
    Ok(json!({"kind":"image","image":image}))
}


