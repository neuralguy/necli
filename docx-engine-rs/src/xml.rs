use roxmltree::{Document, Node};
use serde_json::Value;

use crate::archive::{REL_NS, W_NS};

pub type R<'a, 'input> = Node<'a, 'input>;

pub fn parse(xml: &str) -> Result<Document<'_>, String> {
    Document::parse(xml).map_err(|e| format!("invalid XML: {e}"))
}

pub fn is_w(node: R<'_, '_>, name: &str) -> bool {
    node.is_element() && node.tag_name().namespace() == Some(W_NS) && node.tag_name().name() == name
}

pub fn child<'a, 'input>(node: R<'a, 'input>, name: &str) -> Option<R<'a, 'input>> {
    node.children().find(|n| is_w(*n, name))
}

pub fn descendants<'a, 'input>(
    node: R<'a, 'input>,
    name: &str,
) -> impl Iterator<Item = R<'a, 'input>> {
    let name = name.to_owned();
    node.descendants().filter(move |n| is_w(*n, &name))
}

pub fn attr<'a, 'input>(node: R<'a, 'input>, name: &str) -> Option<&'a str> {
    node.attribute((W_NS, name))
        .or_else(|| node.attribute(name))
}

pub fn rel_attr<'a, 'input>(node: R<'a, 'input>, name: &str) -> Option<&'a str> {
    node.attribute((REL_NS, name))
}

pub fn child_val<'a, 'input>(node: R<'a, 'input>, name: &str) -> Option<&'a str> {
    child(node, name).and_then(|n| attr(n, "val"))
}

pub fn boolean(node: R<'_, '_>, name: &str) -> bool {
    child(node, name)
        .map(|n| !matches!(attr(n, "val"), Some("0" | "false" | "off" | "none")))
        .unwrap_or(false)
}

pub fn escape_text(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

pub fn escape_attr(value: &str) -> String {
    escape_text(value)
        .replace('"', "&quot;")
        .replace('\t', "&#9;")
        .replace('\r', "&#13;")
        .replace('\n', "&#10;")
}

pub fn text(node: R<'_, '_>) -> String {
    let mut result = String::new();

    for part in node.descendants() {
        if !part.is_element() {
            continue;
        }

        if is_w(part, "t") || is_w(part, "delText") {
            if let Some(value) = part.text() {
                result.push_str(value);
            }
        } else if is_w(part, "tab") {
            result.push('\t');
        } else if is_w(part, "br") || is_w(part, "cr") {
            result.push('\n');
        }
    }

    result
}

pub fn all_text(node: R<'_, '_>) -> String {
    node.descendants()
        .filter_map(|n| if n.is_text() { n.text() } else { None })
        .collect::<Vec<_>>()
        .join("")
}

pub fn raw<'a>(xml: &'a str, node: R<'_, '_>) -> &'a str {
    &xml[node.range()]
}

pub fn get_number(v: &Value, key: &str, default: i64) -> Result<i64, String> {
    match v.get(key) {
        Some(Value::Number(n)) => n
            .as_i64()
            .ok_or_else(|| format!("{key} must be an integer")),
        Some(Value::String(s)) => s
            .parse::<i64>()
            .map_err(|_| format!("{key} must be an integer")),
        Some(Value::Bool(_)) => Err(format!("{key} must be an integer")),
        Some(Value::Null) | None => Ok(default),
        _ => Err(format!("{key} must be an integer")),
    }
}

pub fn get_str<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}

pub fn replace_in_document(xml: &str, replacements: &[(std::ops::Range<usize>, String)]) -> String {
    let mut result = xml.to_string();
    let mut changes = replacements.to_vec();
    changes.sort_by(|a, b| b.0.start.cmp(&a.0.start));

    for (range, replacement) in changes {
        result.replace_range(range, &replacement);
    }

    result
}

pub fn insert_into_root(xml: &str, root_close: &str, value: &str) -> Result<String, String> {
    let offset = xml
        .rfind(root_close)
        .ok_or_else(|| format!("XML missing {root_close}"))?;
    let mut result = xml.to_owned();
    result.insert_str(offset, value);
    Ok(result)
}

fn property_rank(parent: &str, child: &str) -> usize {
    const RUN: &[&str] = &[
        "rStyle",
        "rFonts",
        "b",
        "bCs",
        "i",
        "iCs",
        "caps",
        "smallCaps",
        "strike",
        "dstrike",
        "outline",
        "shadow",
        "emboss",
        "imprint",
        "noProof",
        "snapToGrid",
        "vanish",
        "webHidden",
        "color",
        "spacing",
        "w",
        "kern",
        "position",
        "sz",
        "szCs",
        "highlight",
        "u",
        "effect",
        "bdr",
        "shd",
        "fitText",
        "vertAlign",
        "rtl",
        "cs",
        "em",
        "lang",
        "eastAsianLayout",
        "specVanish",
        "oMath",
        "rPrChange",
    ];
    const PARA: &[&str] = &[
        "pStyle",
        "keepNext",
        "keepLines",
        "pageBreakBefore",
        "framePr",
        "widowControl",
        "numPr",
        "suppressLineNumbers",
        "pBdr",
        "shd",
        "tabs",
        "suppressAutoHyphens",
        "kinsoku",
        "wordWrap",
        "overflowPunct",
        "topLinePunct",
        "autoSpaceDE",
        "autoSpaceDN",
        "bidi",
        "adjustRightInd",
        "snapToGrid",
        "spacing",
        "ind",
        "contextualSpacing",
        "mirrorIndents",
        "suppressOverlap",
        "jc",
        "textDirection",
        "textAlignment",
        "textboxTightWrap",
        "outlineLvl",
        "divId",
        "cnfStyle",
        "rPr",
        "sectPr",
        "pPrChange",
    ];
    let order = if parent == "rPr" { RUN } else { PARA };
    if let Some(position) = order.iter().position(|name| *name == child) {
        position + 1
    } else if parent == "rPr" {
        0
    } else {
        1000
    }
}

/// Merge modeled property children into an existing OOXML property element.
///
/// Unknown children in the original XML remain intact. Model-supplied child
/// elements override only children with the same expanded XML name.
pub fn merge_property_xml(
    raw: &str,
    generated: &str,
    expected_tag: &str,
) -> Result<String, String> {
    if raw.trim().is_empty() {
        return Ok(generated.to_string());
    }

    if generated.trim().is_empty() {
        return Ok(raw.to_string());
    }

    let wrap = |fragment: &str| {
        format!(
        "<root xmlns:w=\"{}\" xmlns:w14=\"http://schemas.microsoft.com/office/word/2010/wordml\" xmlns:w15=\"http://schemas.microsoft.com/office/word/2012/wordml\" xmlns:mc=\"http://schemas.openxmlformats.org/markup-compatibility/2006\" xmlns:r=\"{}\" xmlns:m=\"http://schemas.openxmlformats.org/officeDocument/2006/math\" xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" xmlns:wp=\"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing\" xmlns:v=\"urn:schemas-microsoft-com:vml\" xmlns:o=\"urn:schemas-microsoft-com:office:office\">{fragment}</root>",
        W_NS, REL_NS
    )
    };
    let original_wrapper = wrap(raw);
    let generated_wrapper = wrap(generated);
    let original_document = parse(&original_wrapper)?;
    let generated_document = parse(&generated_wrapper)?;

    let original = original_document
        .root_element()
        .children()
        .find(|node| is_w(*node, expected_tag))
        .ok_or_else(|| format!("raw properties missing w:{expected_tag}"))?;
    let modeled = generated_document
        .root_element()
        .children()
        .find(|node| is_w(*node, expected_tag))
        .ok_or_else(|| format!("generated properties missing w:{expected_tag}"))?;

    let new_children: Vec<_> = modeled
        .children()
        .filter(|n| n.is_element())
        .map(|n| {
            (
                n.tag_name().namespace().unwrap_or("").to_string(),
                n.tag_name().name().to_string(),
                raw_xml_fragment(&generated_wrapper, n).to_string(),
            )
        })
        .collect();
    let mut consumed = vec![false; new_children.len()];
    let root_xml = raw_xml_fragment(&original_wrapper, original);
    let start = root_xml.find('>').ok_or("invalid property root")?;

    if root_xml[..=start].ends_with("/>") {
        return Ok(generated.to_string());
    }

    let mut merged_children: Vec<(usize, String)> = Vec::new();
    for node in original.children().filter(|n| n.is_element()) {
        let ns = node.tag_name().namespace().unwrap_or("");
        let name = node.tag_name().name();
        let replacement = new_children
            .iter()
            .enumerate()
            .find(|(index, (uri, tag, _))| !consumed[*index] && uri == ns && tag == name);

        if let Some((index, (_, _, child_xml))) = replacement {
            merged_children.push((property_rank(expected_tag, name), child_xml.clone()));
            consumed[index] = true;
        } else if !new_children
            .iter()
            .any(|(uri, tag, _)| uri == ns && tag == name)
        {
            merged_children.push((
                property_rank(expected_tag, name),
                raw_xml_fragment(&original_wrapper, node).to_string(),
            ));
        }
    }

    for (index, (_, name, child_xml)) in new_children.iter().enumerate() {
        if !consumed[index] {
            merged_children.push((property_rank(expected_tag, name), child_xml.clone()));
        }
    }

    // OOXML requires a fixed ordering inside w:pPr and w:rPr. An arbitrary
    // append of modeled properties after unknown properties can make a Word
    // document structurally invalid, even if XML parsers accept the markup.
    merged_children.sort_by_key(|(rank, _)| *rank);
    let mut result = root_xml[..=start].to_owned();
    for (_, content) in merged_children {
        result.push_str(&content);
    }
    result.push_str(&format!("</w:{expected_tag}>"));
    Ok(result)
}

fn raw_xml_fragment<'a>(xml: &'a str, node: R<'_, '_>) -> &'a str {
    &xml[node.range()]
}

#[cfg(test)]
mod merge_tests {
    use super::*;

    #[test]
    fn unknown_properties_survive_targeted_update() {
        let source = "<w:rPr><w:color w:val=\"123456\"/><w:customFlag w:val=\"1\"/><w:b/></w:rPr>";
        let generated = "<w:rPr><w:color w:val=\"ABCDEF\"/><w:i/></w:rPr>";
        let merged = merge_property_xml(source, generated, "rPr").unwrap();
        assert!(merged.contains("ABCDEF"));
        assert!(!merged.contains("123456"));
        assert!(merged.contains("customFlag"));
        assert!(merged.contains("<w:b/>"));
        assert!(merged.contains("<w:i/>"));
        assert!(parse(&format!("<root xmlns:w=\"{W_NS}\">{merged}</root>")).is_ok());
    }
}

pub fn set_root_namespace(xml: &str, prefix: &str, uri: &str) -> Result<String, String> {
    let root_start = xml.find("<w:document").ok_or("missing w:document root")?;
    let root_end = xml[root_start..].find('>').ok_or("invalid document root")? + root_start;

    if xml[root_start..root_end].contains(&format!("xmlns:{prefix}=")) {
        return Ok(xml.to_string());
    }

    let mut result = xml.to_string();
    result.insert_str(root_end, &format!(" xmlns:{prefix}=\"{uri}\""));
    Ok(result)
}
