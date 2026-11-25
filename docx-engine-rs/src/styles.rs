use crate::archive::{W_NS, XML_DECL};
use crate::edit::Editor;
use crate::xml::{self, escape_attr};
use serde_json::Value;

fn style_xml(style: &Value) -> Result<String, String> {
    let id = style["styleId"]
        .as_str()
        .ok_or("styleUpserts[].styleId required")?;
    let name = style["name"]
        .as_str()
        .ok_or("styleUpserts[].name required")?;
    let kind = style["type"]
        .as_str()
        .ok_or("styleUpserts[].type required")?;

    if !matches!(kind, "paragraph" | "character" | "table" | "numbering") {
        return Err("style type must be paragraph, character, table or numbering".into());
    }

    let mut props = String::new();
    let ppr = &style["pPr"];
    let mut spacing = String::new();

    for (key, attribute) in [("spaceBeforeTwips", "before"), ("spaceAfterTwips", "after")] {
        if let Some(value) = ppr[key].as_i64() {
            spacing.push_str(&format!(" w:{attribute}=\"{value}\""));
        }
    }

    if let Some(line_spacing) = ppr["lineSpacing"].as_f64() {
        if !line_spacing.is_finite() || line_spacing <= 0.0 {
            return Err("style lineSpacing must be positive".into());
        }

        spacing.push_str(&format!(
            " w:line=\"{}\" w:lineRule=\"auto\"",
            (line_spacing * 240.0).round() as i64
        ));
    }

    if !spacing.is_empty() {
        props.push_str(&format!("<w:spacing{spacing}/>"));
    }

    if let Some(align) = ppr["align"].as_str() {
        let value = if align == "justify" { "both" } else { align };
        props.push_str(&format!("<w:jc w:val=\"{}\"/>", escape_attr(value)));
    }

    let paragraph_props = if props.is_empty() {
        String::new()
    } else {
        format!("<w:pPr>{props}</w:pPr>")
    };
    let mut chars = String::new();
    let rpr = &style["rPr"];

    if let Some(font) = rpr["font"].as_str() {
        let font = escape_attr(font);
        chars.push_str(&format!(
            "<w:rFonts w:ascii=\"{font}\" w:hAnsi=\"{font}\" w:eastAsia=\"{font}\"/>"
        ));
    }

    for (key, tag) in [
        ("bold", "b"),
        ("italic", "i"),
        ("strike", "strike"),
        ("underline", "u"),
    ] {
        if rpr[key] == true {
            chars.push_str(&format!("<w:{tag}/>"));
        }
    }

    if let Some(color) = rpr["color"].as_str() {
        chars.push_str(&format!("<w:color w:val=\"{}\"/>", escape_attr(color)));
    }

    if let Some(size) = rpr["sizeHalfPoints"].as_i64() {
        if size <= 0 {
            return Err("style sizeHalfPoints must be positive".into());
        }

        chars.push_str(&format!(
            "<w:sz w:val=\"{size}\"/><w:szCs w:val=\"{size}\"/>"
        ));
    }

    let character_props = if chars.is_empty() {
        String::new()
    } else {
        format!("<w:rPr>{chars}</w:rPr>")
    };
    let based_on = style["basedOn"]
        .as_str()
        .map(|parent| format!("<w:basedOn w:val=\"{}\"/>", escape_attr(parent)))
        .unwrap_or_default();

    Ok(format!("<w:style w:type=\"{}\" w:styleId=\"{}\" w:customStyle=\"1\"><w:name w:val=\"{}\"/>{based_on}<w:qFormat/>{paragraph_props}{character_props}</w:style>",
        escape_attr(kind), escape_attr(id), escape_attr(name)))
}

pub fn update_styles(editor: &mut Editor, upserts: &[Value]) -> Result<(), String> {
    if upserts.is_empty() {
        return Ok(());
    }

    let exists = editor.archive.entries.contains_key("word/styles.xml");
    let mut xml = editor
        .archive
        .optional_xml("word/styles.xml")
        .unwrap_or_else(|| format!("{XML_DECL}<w:styles xmlns:w=\"{W_NS}\"></w:styles>"));

    for update in upserts {
        let id = update["styleId"]
            .as_str()
            .ok_or("styleUpserts[].styleId required")?;
        let replacement = style_xml(update)?;
        let existing = {
            let doc = xml::parse(&xml)?;
            doc.root_element()
                .children()
                .find(|node| {
                    node.is_element()
                        && node.tag_name().name() == "style"
                        && node.tag_name().namespace() == Some(W_NS)
                        && node.attribute((W_NS, "styleId")) == Some(id)
                })
                .map(|node| node.range())
        };

        if let Some(range) = existing {
            xml.replace_range(range, &replacement);
        } else {
            xml = xml::insert_into_root(&xml, "</w:styles>", &replacement)?;
        }
    }

    if !exists {
        editor.alloc_rel("styles", "styles.xml", false);
        editor.ensure_part(
            "word/styles.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml",
        );
    }

    editor.archive.set_xml("word/styles.xml", xml);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn style_xml_contains_formatted_font() {
        let style = serde_json::json!({
            "type":"paragraph",
            "styleId":"Warning",
            "name":"Warning",
            "rPr":{"font":"Inter","bold":true,"sizeHalfPoints":24},
            "pPr":{"spaceAfterTwips":120}
        });
        let xml = style_xml(&style).unwrap();
        assert!(xml.contains("<w:b/>"));
        assert!(xml.contains("Inter"));
        assert!(xml.contains("Warning"));
    }
}
