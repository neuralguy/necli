use super::xml_utils::{escape_xml_attr, root};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
pub const THEME_PART_PATH: &str = "word/theme/theme1.xml";
pub const THEME_REL_TYPE: &str =
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme";
pub const THEME_CONTENT_TYPE: &str = "application/vnd.openxmlformats-officedocument.theme+xml";
pub const COLOR_TAGS: [&str; 8] = [
    "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
];
pub const READ_TAGS: [&str; 12] = [
    "dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
    "hlink", "folHlink",
];
const DEFAULT_COLORS: [&str; 12] = [
    "000000", "FFFFFF", "44546A", "E7E6E6", "4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5",
    "70AD47", "0563C1", "954F72",
];
fn rgb(v: &str, key: &str) -> Result<String, String> {
    let s = v.trim();
    if s.len() != 6 || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(format!("{key} must be a 6-digit RGB hex color"));
    }
    Ok(s.to_ascii_uppercase())
}
pub fn read_theme_fonts(xml: &str) -> Option<JsonMap> {
    let root = root(xml).ok()?;
    let mut m = JsonMap::new();
    let mut has = false;
    for name in ["major", "minor"] {
        if let Some(n) = root.deep(&format!("a:{name}Font")) {
            for (tag, suffix) in [
                ("a:latin", ""),
                ("a:ea", "EastAsia"),
                ("a:cs", "ComplexScript"),
            ] {
                if let Some(v) = n.child(tag).and_then(|c| c.attr("typeface")) {
                    has |= suffix.is_empty();
                    m.insert(format!("{name}{suffix}"), json!(v));
                    if name == "minor" && suffix == "EastAsia" && !v.is_empty() {
                        m.insert("eastAsia".into(), json!(v));
                    }
                }
            }
        }
        m.entry(name).or_insert(json!(""));
    }
    has.then_some(m)
}
pub fn read_theme_colors(xml: &str) -> Option<JsonMap> {
    let root = root(xml).ok()?;
    let n = root.deep("a:clrScheme")?;
    let mut m = JsonMap::new();
    if let Some(name) = n.attr("name") {
        m.insert("name".into(), json!(name));
    }
    for key in READ_TAGS {
        let Some(c) = n.child(&format!("a:{key}")) else {
            continue;
        };
        if let Some(v) = c
            .child("a:srgbClr")
            .and_then(|u| u.attr("val"))
            .or_else(|| c.child("a:sysClr").and_then(|u| u.attr("lastClr")))
            .and_then(|v| rgb(v, key).ok())
        {
            m.insert(key.into(), json!(v));
        }
    }
    (!m.is_empty()).then_some(m)
}
pub fn resolve_theme_color(
    color: &str,
    colors: &JsonMap,
    tint: Option<&str>,
    shade: Option<&str>,
) -> Option<String> {
    let slot = match color {
        "dark1" | "text1" => "dk1",
        "light1" | "background1" => "lt1",
        "dark2" | "text2" => "dk2",
        "light2" | "background2" => "lt2",
        "hyperlink" => "hlink",
        "followedHyperlink" => "folHlink",
        "accent1" | "accent2" | "accent3" | "accent4" | "accent5" | "accent6" => color,
        _ => return None,
    };
    let base = colors
        .get(slot)
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .or(match slot {
            "dk1" => Some("000000"),
            "lt1" => Some("FFFFFF"),
            _ => None,
        })?;
    let base = rgb(base, slot).ok()?;
    let factor = |s: Option<&str>| {
        s.filter(|s| s.len() <= 2 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            .and_then(|s| u8::from_str_radix(s, 16).ok())
            .map(|v| v as f64 / 255.)
    };
    let shade = factor(shade).unwrap_or(1.);
    let tint = factor(tint).unwrap_or(1.);
    Some(
        [0, 2, 4]
            .into_iter()
            .map(|i| {
                let v = u8::from_str_radix(&base[i..i + 2], 16).unwrap() as f64;
                format!(
                    "{:02X}",
                    (v * shade * tint + 255. * (1. - tint)).round_ties_even() as u8
                )
            })
            .collect(),
    )
}
fn replace_attr(
    xml: &mut String,
    n: &super::xml_utils::XNode,
    key: &str,
    value: &str,
) -> Result<(), String> {
    let original = &xml[n.start..n.open_end];
    let marker = format!("{key}=\"");
    if let Some(at) = original.find(&marker) {
        let start = n.start + at + marker.len();
        if let Some(len) = xml[start..].find('"') {
            xml.replace_range(start..start + len, &escape_xml_attr(value)?)
        }
    }
    Ok(())
}
pub fn apply_theme_fonts(xml: &str, fonts: &JsonMap) -> Result<String, String> {
    let root = root(xml)?;
    let mut out = xml.to_owned();
    let mut edits = vec![];
    for name in ["major", "minor"] {
        let Some(parent) = root.deep(&format!("a:{name}Font")) else {
            continue;
        };
        for (tag, suffix) in [
            ("a:latin", ""),
            ("a:ea", "EastAsia"),
            ("a:cs", "ComplexScript"),
        ] {
            let value = fonts
                .get(&format!("{name}{suffix}"))
                .and_then(Value::as_str)
                .or_else(|| {
                    if suffix == "EastAsia" {
                        fonts.get("eastAsia").and_then(Value::as_str)
                    } else {
                        None
                    }
                });
            if let (Some(n), Some(v)) = (parent.child(tag), value) {
                edits.push((n, v))
            }
        }
    }
    edits.sort_by_key(|(n, _)| std::cmp::Reverse(n.start));
    for (n, v) in edits {
        replace_attr(&mut out, n, "typeface", v)?
    }
    Ok(out)
}
pub fn apply_theme_colors(xml: &str, colors: &JsonMap) -> Result<String, String> {
    let root = root(xml)?;
    let mut out = xml.to_owned();
    let Some(s) = root.deep("a:clrScheme") else {
        return Ok(out);
    };
    for c in s.tags().collect::<Vec<_>>().into_iter().rev() {
        let key = c.name.trim_start_matches("a:");
        if !READ_TAGS.contains(&key) {
            continue;
        }
        if let Some(v) = colors
            .get(key)
            .and_then(Value::as_str)
            .filter(|v| !v.is_empty())
        {
            let v = rgb(v, key)?;
            for (tag, attr) in [("a:srgbClr", "val"), ("a:sysClr", "lastClr")] {
                if let Some(n) = c.child(tag) {
                    replace_attr(&mut out, n, attr, &v)?
                }
            }
        }
    }
    if let Some(name) = colors.get("name").and_then(Value::as_str) {
        replace_attr(&mut out, s, "name", name)?
    }
    Ok(out)
}
pub fn build_theme_xml(fonts: &JsonMap, colors: &JsonMap) -> Result<String, String> {
    let mut out = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n".to_owned();
    out.push_str(&format!(r#"<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office"><a:themeElements><a:clrScheme name="{}">"#,escape_xml_attr(colors.get("name").and_then(Value::as_str).filter(|s|!s.is_empty()).unwrap_or("Office"))?));
    for (k, default) in READ_TAGS.into_iter().zip(DEFAULT_COLORS) {
        let s = rgb(
            colors
                .get(k)
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or(default),
            k,
        )?;
        out.push_str(&format!(r#"<a:{k}><a:srgbClr val="{s}"/></a:{k}>"#))
    }
    out.push_str(r#"</a:clrScheme><a:fontScheme name="Office">"#);
    let get = |k: &str, default: &str| {
        escape_xml_attr(fonts.get(k).and_then(Value::as_str).unwrap_or(default))
    };
    for k in ["major", "minor"] {
        let name = get(k, "Times New Roman")?;
        let ea = get(
            &format!("{k}EastAsia"),
            fonts.get("eastAsia").and_then(Value::as_str).unwrap_or(""),
        )?;
        let cs = get(&format!("{k}ComplexScript"), "")?;
        out.push_str(&format!(r#"<a:{k}Font><a:latin typeface="{name}"/><a:ea typeface="{ea}"/><a:cs typeface="{cs}"/></a:{k}Font>"#))
    }
    out.push_str(r###"</a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="12700"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"###);
    Ok(out)
}
