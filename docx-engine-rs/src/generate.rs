use crate::xml::{escape_attr, escape_text, get_number, merge_property_xml};
use serde_json::{json, Value};
use std::collections::HashMap;

pub fn run_xml(run: &Value, link: &mut dyn FnMut(&str) -> String) -> Result<String, String> {
    // Word note references are separate superscript runs; their display
    // number is not the arbitrary text carried by the editing model.
    if let Some(note) = run.get("noteRef").filter(|value| !value.is_null()) {
        let kind = note["kind"].as_str().ok_or("run.noteRef.kind required")?;
        let id = note["id"]
            .as_str()
            .map(ToOwned::to_owned)
            .or_else(|| note["id"].as_i64().map(|v| v.to_string()))
            .ok_or("run.noteRef.id required")?;
        let tag = match kind {
            "footnote" => "footnoteReference",
            "endnote" => "endnoteReference",
            _ => return Err("run.noteRef.kind must be footnote or endnote".into()),
        };
        return Ok(format!(
            "<w:r><w:rPr><w:vertAlign w:val=\"superscript\"/></w:rPr><w:{tag} w:id=\"{}\"/></w:r>",
            escape_attr(&id)
        ));
    }
    let text = if let Some(text) = run.as_str() {
        text.to_owned()
    } else {
        run.get("text")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned()
    };
    let mut props = String::new();

    if run["link"].is_string() || run["link"]["href"].is_string() {
        props.push_str("<w:rStyle w:val=\"Hyperlink\"/>");
    } else if let Some(style) = run["styleId"].as_str() {
        props.push_str(&format!("<w:rStyle w:val=\"{}\"/>", escape_attr(style)));
    }

    if let Some(font) = run["font"].as_str() {
        let font = escape_attr(font);
        props.push_str(&format!(
            "<w:rFonts w:ascii=\"{font}\" w:eastAsia=\"{font}\" w:hAnsi=\"{font}\" w:cs=\"{font}\"/>"
        ));
    }

    for (key, tag) in [("bold", "b"), ("italic", "i"), ("strike", "strike")] {
        if run[key] == true {
            props.push_str(&format!("<w:{tag}/>"));
        }
    }

    if let Some(color) = run["color"].as_str() {
        props.push_str(&format!("<w:color w:val=\"{}\"/>", escape_attr(color)));
    }

    if let Some(spacing) = run["charSpacingTwips"].as_i64() {
        props.push_str(&format!("<w:spacing w:val=\"{spacing}\"/>"));
    }

    if let Some(scale) = run["charScalePct"].as_i64() {
        props.push_str(&format!("<w:w w:val=\"{}\"/>", scale.clamp(1, 600)));
    }

    if let Some(size) = run["sizeHalfPoints"].as_i64() {
        if size <= 0 {
            return Err("run.sizeHalfPoints must be a positive integer".into());
        }
        props.push_str(&format!(
            "<w:sz w:val=\"{size}\"/><w:szCs w:val=\"{size}\"/>"
        ));
    }

    if let Some(highlight) = run["highlight"].as_str() {
        props.push_str(&format!(
            "<w:highlight w:val=\"{}\"/>",
            escape_attr(highlight)
        ));
    }

    if run["underline"] == true {
        props.push_str("<w:u w:val=\"single\"/>");
    }

    if let Some(align) = run["vertAlign"]
        .as_str()
        .filter(|v| matches!(*v, "superscript" | "subscript"))
    {
        props.push_str(&format!("<w:vertAlign w:val=\"{}\"/>", escape_attr(align)));
    }

    if let Some(emphasis) = run["em"].as_str() {
        props.push_str(&format!("<w:em w:val=\"{}\"/>", escape_attr(emphasis)));
    }

    let generated = format!("<w:rPr>{props}</w:rPr>");
    let pr = if props.is_empty() {
        run["rawRPr"].as_str().unwrap_or("").to_owned()
    } else if let Some(raw) = run["rawRPr"].as_str() {
        merge_property_xml(raw, &generated, "rPr")?
    } else {
        generated
    };

    if let Some(math) = run["math"]["omml"].as_str() {
        return Ok(math.to_owned());
    }

    if let Some(ruby) = run["ruby"]["xml"].as_str() {
        return Ok(format!("<w:r>{ruby}</w:r>"));
    }

    let mut content = String::new();
    let mut text_buffer = String::new();
    let text_tag = if !run["del"].is_null() {
        "w:delText"
    } else {
        "w:t"
    };

    let flush_text = |content: &mut String, buffer: &mut String| {
        if !buffer.is_empty() {
            content.push_str(&format!(
                "<{text_tag} xml:space=\"preserve\">{}</{text_tag}>",
                escape_text(buffer)
            ));
            buffer.clear();
        }
    };

    for character in text.chars() {
        match character {
            '\t' => {
                flush_text(&mut content, &mut text_buffer);
                content.push_str("<w:tab/>");
            }
            '\n' => {
                flush_text(&mut content, &mut text_buffer);
                content.push_str("<w:br/>");
            }
            '\u{000C}' => {
                flush_text(&mut content, &mut text_buffer);
                content.push_str("<w:br w:type=\"page\"/>");
            }
            _ => text_buffer.push(character),
        }
    }

    flush_text(&mut content, &mut text_buffer);

    let mut result = format!("<w:r>{pr}{content}</w:r>");

    if let Some(reference) = run["refField"].as_str() {
        let target = reference.replace('"', "");
        result = format!("<w:r><w:fldChar w:fldCharType=\"begin\"/></w:r><w:r><w:instrText xml:space=\"preserve\"> REF {} \\h </w:instrText></w:r><w:r><w:fldChar w:fldCharType=\"separate\"/></w:r>{result}<w:r><w:fldChar w:fldCharType=\"end\"/></w:r>", escape_text(&target));
    } else if let Some(field) = run["instrField"].as_str() {
        result = format!("<w:r><w:fldChar w:fldCharType=\"begin\"/></w:r><w:r><w:instrText xml:space=\"preserve\"> {} </w:instrText></w:r><w:r><w:fldChar w:fldCharType=\"separate\"/></w:r>{result}<w:r><w:fldChar w:fldCharType=\"end\"/></w:r>", escape_text(field));
    }

    if let Some(term) = run["xeTerm"].as_str() {
        let term = term.replace('"', "");
        result.push_str(&format!("<w:r><w:fldChar w:fldCharType=\"begin\"/></w:r><w:r><w:instrText xml:space=\"preserve\"> XE \"{}\" </w:instrText></w:r><w:r><w:fldChar w:fldCharType=\"end\"/></w:r>", escape_text(&term)));
    }

    if let Some(href) = run["link"]
        .as_str()
        .or_else(|| run["link"]["href"].as_str())
    {
        if let Some(bookmark) = href.strip_prefix('#') {
            result = format!(
                "<w:hyperlink w:anchor=\"{}\">{result}</w:hyperlink>",
                escape_attr(bookmark)
            );
        } else {
            let id = link(href);
            result = format!(
                "<w:hyperlink r:id=\"{}\">{result}</w:hyperlink>",
                escape_attr(&id)
            );
        }
    }

    for kind in ["ins", "del"] {
        if let Some(revision) = run.get(kind) {
            let author = escape_attr(revision["author"].as_str().unwrap_or(""));
            let id = escape_attr(revision["id"].as_str().unwrap_or("1"));
            let date = revision["date"]
                .as_str()
                .map(|s| format!(" w:date=\"{}\"", escape_attr(s)))
                .unwrap_or_default();
            result =
                format!("<w:{kind} w:id=\"{id}\" w:author=\"{author}\"{date}>{result}</w:{kind}>");
        }
    }

    Ok(result)
}

fn paragraph_props(block: &Value) -> Result<String, String> {
    let mut props = String::new();
    let typ = block["type"].as_str().unwrap_or("paragraph");
    let style = block["styleId"]
        .as_str()
        .map(ToOwned::to_owned)
        .or_else(|| {
            if typ == "heading" {
                Some(format!(
                    "Heading{}",
                    get_number(block, "level", 1).unwrap_or(1).clamp(1, 9)
                ))
            } else if typ == "listItem" {
                Some("ListParagraph".to_string())
            } else {
                None
            }
        });

    if let Some(style) = style {
        props.push_str(&format!("<w:pStyle w:val=\"{}\"/>", escape_attr(&style)));
    }

    if typ == "listItem" && block["list"].is_object() {
        let level = get_number(&block["list"], "ilvl", 0)?.clamp(0, 8);
        let num = block["list"]["numId"]
            .as_str()
            .map(ToOwned::to_owned)
            .or_else(|| block["list"]["numId"].as_i64().map(|x| x.to_string()))
            .unwrap_or_else(|| "1".into());
        props.push_str(&format!(
            "<w:numPr><w:ilvl w:val=\"{level}\"/><w:numId w:val=\"{}\"/></w:numPr>",
            escape_attr(&num)
        ));
    }

    let fmt = &block["format"];

    let mut spacing = String::new();

    for (key, name) in [("spaceBefore", "before"), ("spaceAfter", "after")] {
        if let Some(value) = fmt[key].as_i64().filter(|value| *value >= 0) {
            spacing.push_str(&format!(" w:{name}=\"{value}\""));
        }
    }

    let raw_line = fmt["lineRawTwips"].as_i64().filter(|value| *value != 0);
    let rule = fmt["lineRule"].as_str();
    let line = match (rule, raw_line) {
        (Some(rule @ ("exact" | "atLeast" | "auto")), Some(line)) => Some((line, rule)),
        _ => fmt["lineSpacing"]
            .as_f64()
            .filter(|value| value.is_finite() && *value > 0.0)
            .map(|value| ((value * 240.0).round() as i64, "auto")),
    };

    if let Some((twips, rule)) = line {
        spacing.push_str(&format!(" w:line=\"{twips}\" w:lineRule=\"{rule}\""));
    }

    if !spacing.is_empty() {
        props.push_str(&format!("<w:spacing{spacing}/>"));
    }

    let mut indent = String::new();

    for (key, name) in [("indentLeft", "left"), ("indentRight", "right")] {
        if let Some(value) = fmt[key].as_i64() {
            indent.push_str(&format!(" w:{name}=\"{value}\""));
        }
    }

    if let Some(first) = fmt["indentFirstLine"].as_i64() {
        let key = if first < 0 { "hanging" } else { "firstLine" };
        indent.push_str(&format!(" w:{key}=\"{}\"", first.abs()));
    }

    if !indent.is_empty() {
        props.push_str(&format!("<w:ind{indent}/>"));
    }

    if let Some(align) = fmt["align"].as_str() {
        let word = if align == "justify" { "both" } else { align };
        props.push_str(&format!("<w:jc w:val=\"{}\"/>", escape_attr(word)));
    }

    for (key, tag) in [
        ("pageBreakBefore", "pageBreakBefore"),
        ("keepNext", "keepNext"),
        ("keepLines", "keepLines"),
        ("contextualSpacing", "contextualSpacing"),
        ("bidi", "bidi"),
    ] {
        if fmt[key] == true {
            props.push_str(&format!("<w:{tag}/>"));
        }
    }

    if let Some(widow) = fmt["widowControl"].as_bool() {
        props.push_str(if widow {
            "<w:widowControl/>"
        } else {
            "<w:widowControl w:val=\"0\"/>"
        });
    }

    if let Some(fill) = fmt["shadingFill"].as_str() {
        props.push_str(&format!("<w:shd w:fill=\"{}\"/>", escape_attr(fill)));
    }

    if let Some(tabs) = fmt["tabStops"].as_array() {
        props.push_str("<w:tabs>");

        for tab in tabs {
            let pos = get_number(tab, "pos", 0)?;
            let val = escape_attr(tab["val"].as_str().unwrap_or("left"));
            props.push_str(&format!("<w:tab w:pos=\"{pos}\" w:val=\"{val}\"/>"));
        }

        props.push_str("</w:tabs>");
    }

    if props.is_empty() {
        return Ok(block["rawPPr"].as_str().unwrap_or("").to_string());
    }

    let modeled = format!("<w:pPr>{props}</w:pPr>");

    if let Some(raw) = block["rawPPr"].as_str() {
        return merge_property_xml(raw, &modeled, "pPr");
    }

    Ok(modeled)
}

pub fn paragraph_xml(
    block: &Value,
    link: &mut dyn FnMut(&str) -> String,
) -> Result<String, String> {
    let typ = block["type"].as_str().unwrap_or("paragraph");

    if !matches!(typ, "paragraph" | "heading" | "listItem") {
        return Err(format!("unsupported paragraph block type: {typ}"));
    }

    let mut body = paragraph_props(block)?;

    for key in ["hiddenBookmarks", "bookmarks"] {
        if let Some(bookmarks) = block[key].as_array() {
            for name in bookmarks.iter().filter_map(Value::as_str) {
                let mut hash: i32 = 0;

                for character in name.chars() {
                    hash = hash.wrapping_mul(31).wrapping_add(character as i32);
                }

                let id = (i64::from(hash).abs() % 0x7FFFFFFF) as u64;
                body.push_str(&format!(
                    "<w:bookmarkStart w:id=\"{id}\" w:name=\"{}\"/><w:bookmarkEnd w:id=\"{id}\"/>",
                    escape_attr(name)
                ));
            }
        }
    }

    if let Some(starts) = block["commentStarts"].as_array() {
        for id in starts {
            if let Some(id) = id.as_str() {
                body.push_str(&format!(
                    "<w:commentRangeStart w:id=\"{}\"/>",
                    escape_attr(id)
                ));
            }
        }
    }

    if let Some(runs) = block["runs"].as_array() {
        let mut first: HashMap<String, usize> = HashMap::new();
        let mut last: HashMap<String, usize> = HashMap::new();

        for (index, run) in runs.iter().enumerate() {
            for id in run["commentIds"].as_array().into_iter().flatten() {
                let id = id
                    .as_str()
                    .map(ToOwned::to_owned)
                    .or_else(|| id.as_i64().map(|number| number.to_string()))
                    .ok_or("run.commentIds must contain strings or integers")?;
                first.entry(id.clone()).or_insert(index);
                last.insert(id, index);
            }
        }

        for (index, run) in runs.iter().enumerate() {
            for (id, start) in &first {
                if *start == index {
                    body.push_str(&format!(
                        "<w:commentRangeStart w:id=\"{}\"/>",
                        escape_attr(id)
                    ));
                }
            }

            body.push_str(&run_xml(run, link)?);

            for (id, end) in &last {
                if *end == index {
                    body.push_str(&format!("<w:commentRangeEnd w:id=\"{}\"/><w:r><w:commentReference w:id=\"{}\"/></w:r>", escape_attr(id), escape_attr(id)));
                }
            }
        }
    } else {
        body.push_str(&run_xml(
            &json!({"text": block["text"].as_str().unwrap_or("")}),
            link,
        )?);
    }

    if let Some(ends) = block["commentEnds"].as_array() {
        for id in ends {
            if let Some(id) = id.as_str() {
                body.push_str(&format!(
                    "<w:commentRangeEnd w:id=\"{}\"/><w:r><w:commentReference w:id=\"{}\"/></w:r>",
                    escape_attr(id),
                    escape_attr(id)
                ));
            }
        }
    }

    let result = format!("<w:p>{body}</w:p>");

    if let Some(shell) = block.get("sdtShell") {
        if let (Some(open), Some(close)) = (shell["openXml"].as_str(), shell["closeXml"].as_str()) {
            return Ok(format!("{open}{result}{close}"));
        }
    }

    Ok(result)
}

fn borders() -> String {
    let mut xml = String::from("<w:tblBorders>");

    for edge in ["top", "left", "bottom", "right", "insideH", "insideV"] {
        xml.push_str(&format!(
            "<w:{edge} w:val=\"single\" w:sz=\"4\" w:space=\"0\" w:color=\"auto\"/>"
        ));
    }

    xml.push_str("</w:tblBorders>");
    xml
}

pub fn table_xml(rows: i64, cols: i64, header: bool) -> String {
    let rows = rows.clamp(1, 50) as usize;
    let cols = cols.clamp(1, 20) as usize;
    let width = 9360 / cols;
    let mut xml = format!("<w:tbl><w:tblPr><w:tblW w:w=\"9360\" w:type=\"dxa\"/>{}<w:tblLayout w:type=\"fixed\"/></w:tblPr><w:tblGrid>", borders());

    for _ in 0..cols {
        xml.push_str(&format!("<w:gridCol w:w=\"{width}\"/>"));
    }

    xml.push_str("</w:tblGrid>");

    for row in 0..rows {
        xml.push_str("<w:tr>");

        for _ in 0..cols {
            let header_fill = if header && row == 0 {
                "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"F2F2F2\"/>"
            } else {
                ""
            };
            let body = if header && row == 0 {
                "<w:p><w:r><w:rPr><w:b/></w:rPr></w:r></w:p>"
            } else {
                "<w:p/>"
            };
            xml.push_str(&format!("<w:tc><w:tcPr><w:tcW w:w=\"{width}\" w:type=\"dxa\"/>{header_fill}</w:tcPr>{body}</w:tc>"));
        }

        xml.push_str("</w:tr>");
    }

    xml.push_str("</w:tbl><w:p/>");
    xml
}

fn table_cell_paragraph(
    entry: &Value,
    cell: &Value,
    link: &mut dyn FnMut(&str) -> String,
) -> Result<String, String> {
    let mut paragraph = json!({"type":"paragraph"});
    let mut format = serde_json::Map::new();

    if let Some(align) = cell["align"].as_str() {
        format.insert("align".into(), json!(align));
    }

    if !format.is_empty() {
        paragraph["format"] = Value::Object(format);
    }

    let runs = if let Some(content) = entry.as_str() {
        if content.is_empty() {
            vec![]
        } else {
            vec![json!({
                "text":content,
                "bold":cell["bold"] == true,
                "color":cell["color"]
            })]
        }
    } else if let Some(object) = entry.as_object() {
        if let Some(runs) = object.get("runs") {
            let runs = runs
                .as_array()
                .ok_or("table cell paragraph.runs must be an array")?;

            const KEYS: &[&str] = &[
                "text",
                "bold",
                "italic",
                "underline",
                "strike",
                "color",
                "sizeHalfPoints",
                "size_half_points",
                "font",
                "vertAlign",
                "vert_align",
                "math",
            ];

            for run in runs {
                let values = run.as_object().ok_or("table cell runs must be objects")?;
                for key in values.keys() {
                    if !KEYS.contains(&key.as_str()) {
                        return Err(format!("unsupported table cell run property: {key}"));
                    }
                }
            }

            runs.iter()
                .map(|run| {
                    let mut normalized = run.clone();
                    if normalized["sizeHalfPoints"].is_null()
                        && !normalized["size_half_points"].is_null()
                    {
                        normalized["sizeHalfPoints"] = normalized["size_half_points"].clone();
                    }
                    if normalized["vertAlign"].is_null() && !normalized["vert_align"].is_null() {
                        normalized["vertAlign"] = normalized["vert_align"].clone();
                    }
                    normalized
                })
                .collect()
        } else if object.contains_key("text") {
            let text = object["text"]
                .as_str()
                .ok_or("table cell paragraph.text must be a string")?;
            vec![json!({
                "text":text,
                "bold":object.get("bold").and_then(Value::as_bool).unwrap_or(cell["bold"] == true),
                "color":object.get("color").unwrap_or(&cell["color"])
            })]
        } else {
            return Err("table cell paragraph requires text or runs".into());
        }
    } else {
        return Err("table cell paragraphs must be strings or objects".into());
    };

    paragraph["runs"] = json!(runs);
    paragraph_xml(&paragraph, link)
}

pub fn table_model_xml(
    model: &Value,
    link: &mut dyn FnMut(&str) -> String,
) -> Result<String, String> {
    let rows = model["rows"]
        .as_array()
        .ok_or("table.rows must be an array")?;
    if rows.is_empty() {
        return Err("table.rows must not be empty".into());
    }

    let mut columns = model["colWidthsPct"]
        .as_array()
        .map(Vec::len)
        .unwrap_or(1)
        .max(1);
    let mut valid_rows = Vec::new();

    for row in rows {
        let cells = row.as_array().ok_or("table row must be an array")?;
        let mut size = 0usize;

        for cell in cells {
            if !cell.is_object() {
                return Err("table cells must be objects".into());
            }
            let span = get_number(cell, "colSpan", 1)?;
            if span < 1 || span > 1000 {
                return Err("table cell colSpan must be between 1 and 1000".into());
            }
            size = size
                .checked_add(span as usize)
                .ok_or("table columns overflow")?;
        }

        columns = columns.max(size);
        valid_rows.push(cells);
    }

    if columns > 1000 {
        return Err("table has too many columns".into());
    }

    let pct = if let Some(pcts) = model["colWidthsPct"]
        .as_array()
        .filter(|value| value.len() == columns)
    {
        let mut values = Vec::new();
        for value in pcts {
            let width = value
                .as_f64()
                .ok_or("table column percentages must be numeric")?;
            if !width.is_finite() || width < 0.0 {
                return Err("table column percentages must be finite non-negative numbers".into());
            }
            values.push(width);
        }
        values
    } else {
        vec![100.0 / columns as f64; columns]
    };

    let pct_total: f64 = pct.iter().sum();
    if !pct_total.is_finite() || pct_total <= 0.0 {
        return Err("table column percentages must have a positive total".into());
    }

    let mut widths = Vec::new();
    if let Some(input) = model["colWidthsTwips"]
        .as_array()
        .filter(|values| values.len() == columns)
    {
        for width in input {
            let value = width
                .as_f64()
                .ok_or("table column widths must be numeric")?;
            if !value.is_finite() || value <= 0.0 {
                return Err("table column widths must be finite positive numbers".into());
            }
            widths.push(value.round().max(1.0) as u64);
        }
    } else {
        for width in pct {
            widths.push(((width / pct_total) * 9360.0).round().max(1.0) as u64);
        }
    }

    let total_width: u64 = widths.iter().sum();
    let mut xml = format!(
        "<w:tbl><w:tblPr><w:tblW w:w=\"{total_width}\" w:type=\"dxa\"/>{}<w:tblLayout w:type=\"fixed\"/></w:tblPr><w:tblGrid>",
        borders()
    );

    for width in &widths {
        xml.push_str(&format!("<w:gridCol w:w=\"{width}\"/>"));
    }
    xml.push_str("</w:tblGrid>");

    for row in valid_rows {
        xml.push_str("<w:tr>");
        let mut grid = 0usize;

        for cell in row {
            let span = get_number(cell, "colSpan", 1)? as usize;
            let to = grid.checked_add(span).ok_or("table cell span overflow")?;
            if to > columns {
                return Err("table cell spans exceed available columns".into());
            }
            let width: u64 = widths[grid..to].iter().sum();
            grid = to;
            let mut props = format!("<w:tcW w:w=\"{width}\" w:type=\"dxa\"/>");

            if span > 1 {
                props.push_str(&format!("<w:gridSpan w:val=\"{span}\"/>"));
            }

            if let Some(merge) = cell["vMerge"].as_str() {
                match merge {
                    "restart" => props.push_str("<w:vMerge w:val=\"restart\"/>"),
                    "continue" => props.push_str("<w:vMerge/>"),
                    _ => return Err("table cell vMerge must be restart or continue".into()),
                }
            }

            if let Some(fill) = cell["fill"].as_str() {
                props.push_str(&format!(
                    "<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"{}\"/>",
                    escape_attr(fill)
                ));
            }

            if let Some(align) = cell["vAlign"].as_str().filter(|value| *value != "top") {
                props.push_str(&format!("<w:vAlign w:val=\"{}\"/>", escape_attr(align)));
            }

            let paragraphs = if let Some(paras) = cell.get("paras") {
                paras
                    .as_array()
                    .ok_or("table cell paras must be an array")?
                    .clone()
            } else if let Some(text) = cell["text"].as_str() {
                vec![json!(text)]
            } else if cell["vMerge"] == "continue" {
                vec![json!("")]
            } else {
                return Err("table cell requires paras or text".into());
            };

            xml.push_str(&format!("<w:tc><w:tcPr>{props}</w:tcPr>"));
            for paragraph in &paragraphs {
                xml.push_str(&table_cell_paragraph(paragraph, cell, link)?);
            }
            if paragraphs.is_empty() {
                xml.push_str("<w:p/>");
            }
            xml.push_str("</w:tc>");
        }
        xml.push_str("</w:tr>");
    }

    xml.push_str("</w:tbl>");
    Ok(xml)
}

pub fn toc_xml(entries: &[Value]) -> Result<Vec<String>, String> {
    if entries.is_empty() {
        return Ok(Vec::new());
    }

    let highest = entries
        .iter()
        .map(|v| get_number(v, "level", 1).unwrap_or(1).clamp(1, 9))
        .max()
        .unwrap_or(1);
    let begin = format!("<w:r><w:fldChar w:fldCharType=\"begin\" w:dirty=\"true\"/></w:r><w:r><w:instrText xml:space=\"preserve\"> TOC \\o \"1-{highest}\" \\h \\z \\u </w:instrText></w:r><w:r><w:fldChar w:fldCharType=\"separate\"/></w:r>");
    let end = "<w:r><w:fldChar w:fldCharType=\"end\"/></w:r>";
    let mut result = Vec::new();

    for (i, entry) in entries.iter().enumerate() {
        let level = get_number(entry, "level", 1)?.clamp(1, 9);
        let mut body = format!("<w:p><w:pPr><w:pStyle w:val=\"TOC{level}\"/><w:tabs><w:tab w:val=\"right\" w:leader=\"dot\" w:pos=\"9350\"/></w:tabs><w:rPr><w:noProof/></w:rPr></w:pPr>");

        if i == 0 {
            body.push_str(&begin);
        }

        let content = escape_text(entry["text"].as_str().unwrap_or(""));
        body.push_str(&format!("<w:r><w:rPr><w:noProof/></w:rPr><w:t xml:space=\"preserve\">{content}</w:t></w:r><w:r><w:rPr><w:noProof/></w:rPr><w:tab/></w:r>"));

        if !entry["pageNo"].is_null() {
            let page = entry["pageNo"]
                .as_str()
                .map(ToOwned::to_owned)
                .or_else(|| entry["pageNo"].as_i64().map(|n| n.to_string()))
                .unwrap_or_default();
            body.push_str(&format!(
                "<w:r><w:rPr><w:noProof/></w:rPr><w:t>{}</w:t></w:r>",
                escape_text(&page)
            ));
        }

        if i + 1 == entries.len() {
            body.push_str(end);
        }

        body.push_str("</w:p>");
        result.push(body);
    }

    Ok(result)
}

pub fn caption_xml(label: &str, number: i64, text: &str) -> String {
    let rpr =
        "<w:rPr><w:color w:val=\"44546A\"/><w:sz w:val=\"18\"/><w:szCs w:val=\"18\"/></w:rPr>";
    let run = |inner: String| format!("<w:r>{rpr}{inner}</w:r>");
    let mut result = String::from(
        "<w:p><w:pPr><w:jc w:val=\"center\"/><w:spacing w:before=\"80\" w:after=\"200\"/></w:pPr>",
    );
    result.push_str(&run(format!(
        "<w:t xml:space=\"preserve\">{} </w:t>",
        escape_text(label)
    )));
    result.push_str(&run(
        "<w:fldChar w:fldCharType=\"begin\" w:dirty=\"true\"/>".into(),
    ));
    result.push_str(&run(format!(
        "<w:instrText xml:space=\"preserve\"> SEQ {} \\* ARABIC </w:instrText>",
        escape_text(label)
    )));
    result.push_str(&run("<w:fldChar w:fldCharType=\"separate\"/>".into()));
    result.push_str(&run(format!("<w:t>{number}</w:t>")));
    result.push_str(&run("<w:fldChar w:fldCharType=\"end\"/>".into()));

    if !text.is_empty() {
        result.push_str(&run(format!(
            "<w:t xml:space=\"preserve\"> {}</w:t>",
            escape_text(text)
        )));
    }

    result.push_str("</w:p>");
    result
}
