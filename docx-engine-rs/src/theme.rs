use serde_json::Value;
use std::ops::Range;

use crate::archive::XML_DECL;
use crate::edit::Editor;
use crate::xml::{self, escape_attr};

const DRAW_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/main";

fn set_attr(xml: &str, name: &str, value: &str) -> String {
    let key = format!("{name}=\"");
    let Some(start) = xml.find(&key) else {
        return xml.to_owned();
    };
    let start = start + key.len();
    let Some(end) = xml[start..].find('"') else {
        return xml.to_owned();
    };
    let mut result = xml.to_owned();
    result.replace_range(start..start + end, &escape_attr(value));
    result
}

fn valid_color(value: &str) -> Result<String, String> {
    if value.len() != 6 || !value.chars().all(|ch| ch.is_ascii_hexdigit()) {
        return Err("theme color must be a six-digit hexadecimal RGB value".into());
    }

    Ok(value.to_ascii_uppercase())
}

fn default_theme(fonts: &Value, colors: &Value) -> Result<String, String> {
    let major = fonts["major"].as_str().unwrap_or("Times New Roman");
    let minor = fonts["minor"].as_str().unwrap_or("Times New Roman");
    let east_asia = fonts["eastAsia"].as_str().unwrap_or("");
    let scheme_name = colors["name"].as_str().unwrap_or("Office");
    let mut color_parts = String::from("<a:dk1><a:sysClr val=\"windowText\" lastClr=\"000000\"/></a:dk1><a:lt1><a:sysClr val=\"window\" lastClr=\"FFFFFF\"/></a:lt1>");

    for (key, fallback) in [
        ("dk2", "44546A"),
        ("lt2", "E7E6E6"),
        ("accent1", "4472C4"),
        ("accent2", "ED7D31"),
        ("accent3", "A5A5A5"),
        ("accent4", "FFC000"),
        ("accent5", "5B9BD5"),
        ("accent6", "70AD47"),
    ] {
        let color = valid_color(colors[key].as_str().unwrap_or(fallback))?;
        color_parts.push_str(&format!("<a:{key}><a:srgbClr val=\"{color}\"/></a:{key}>"));
    }

    color_parts.push_str("<a:hlink><a:srgbClr val=\"0563C1\"/></a:hlink><a:folHlink><a:srgbClr val=\"954F72\"/></a:folHlink>");

    let fonts = format!(
        "<a:fontScheme name=\"Office\"><a:majorFont><a:latin typeface=\"{}\"/><a:ea typeface=\"{}\"/><a:cs typeface=\"\"/></a:majorFont><a:minorFont><a:latin typeface=\"{}\"/><a:ea typeface=\"{}\"/><a:cs typeface=\"\"/></a:minorFont></a:fontScheme>",
        escape_attr(major), escape_attr(east_asia), escape_attr(minor), escape_attr(east_asia)
    );

    let formatting = "<a:fmtScheme name=\"Office\"><a:fillStyleLst><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w=\"6350\"><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:ln><a:ln w=\"12700\"><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:ln><a:ln w=\"19050\"><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>";

    Ok(format!("{XML_DECL}<a:theme xmlns:a=\"{DRAW_NS}\" name=\"Office\"><a:themeElements><a:clrScheme name=\"{}\">{color_parts}</a:clrScheme>{fonts}{formatting}</a:themeElements></a:theme>", escape_attr(scheme_name)))
}

fn find_edits(
    original: &str,
    fonts: &Value,
    colors: &Value,
) -> Result<Vec<(Range<usize>, String)>, String> {
    let document = xml::parse(original)?;
    let root = document.root_element();
    let mut edits = Vec::new();

    if let Some(color_scheme) = root.descendants().find(|n| {
        n.is_element()
            && n.tag_name().name() == "clrScheme"
            && n.tag_name().namespace() == Some(DRAW_NS)
    }) {
        if let Some(name) = colors["name"].as_str() {
            let raw = xml::raw(original, color_scheme);
            let end = raw.find('>').ok_or("invalid color scheme XML")? + 1;
            edits.push((
                color_scheme.range().start..color_scheme.range().start + end,
                set_attr(&raw[..end], "name", name),
            ));
        }

        for key in [
            "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
        ] {
            let Some(color) = colors[key].as_str() else {
                continue;
            };
            let color = valid_color(color)?;
            let Some(slot) = color_scheme
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == key)
            else {
                continue;
            };
            let Some(child) = slot
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "srgbClr")
            else {
                continue;
            };
            let raw = xml::raw(original, child);
            edits.push((child.range(), set_attr(raw, "val", &color)));
        }
    }

    for (font_key, font_tag) in [("major", "majorFont"), ("minor", "minorFont")] {
        let Some(font_node) = root
            .descendants()
            .find(|n| n.is_element() && n.tag_name().name() == font_tag)
        else {
            continue;
        };

        if let Some(font) = fonts[font_key].as_str() {
            if let Some(latin) = font_node
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "latin")
            {
                edits.push((
                    latin.range(),
                    set_attr(xml::raw(original, latin), "typeface", font),
                ));
            }
        }

        if let Some(east_asia) = fonts["eastAsia"].as_str() {
            if let Some(ea) = font_node
                .children()
                .find(|n| n.is_element() && n.tag_name().name() == "ea")
            {
                edits.push((
                    ea.range(),
                    set_attr(xml::raw(original, ea), "typeface", east_asia),
                ));
            }
        }
    }

    Ok(edits)
}

pub fn update_theme(editor: &mut Editor, fonts: &Value, colors: &Value) -> Result<(), String> {
    let path = "word/theme/theme1.xml";
    let existed = editor.archive.entries.contains_key(path);
    let xml = if let Some(original) = editor.archive.optional_xml(path) {
        let changes = find_edits(&original, fonts, colors)?;
        xml::replace_in_document(&original, &changes)
    } else {
        default_theme(fonts, colors)?
    };

    if !existed {
        editor.alloc_rel("theme", "theme/theme1.xml", false);
        editor.ensure_part(
            path,
            "application/vnd.openxmlformats-officedocument.theme+xml",
        );
    }

    editor.archive.set_xml(path, xml);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn theme_updates_preserve_unknown_elements() {
        let source = default_theme(&serde_json::json!({}), &serde_json::json!({})).unwrap();
        let edits = find_edits(
            &source,
            &serde_json::json!({"major":"Arial"}),
            &serde_json::json!({"accent1":"010203"}),
        )
        .unwrap();
        let result = xml::replace_in_document(&source, &edits);
        assert!(result.contains("010203"));
        assert!(result.contains("Arial"));
        assert!(result.contains("<a:fmtScheme"));
    }
}
