use super::{
    models::ParsedDoc,
    xml_utils::{escape_xml_attr, root},
};
use crate::core::models::primitives::JsonMap;
use regex::Regex;
use serde_json::{json, Value};
pub fn default_section() -> JsonMap {
    json!({"pageWidth":11906,"pageHeight":16838,"orientation":"portrait","marginTop":1440,"marginRight":1440,"marginBottom":1440,"marginLeft":1440,"pageBorder":false,"columns":1,"colSpace":720,"headerDist":720,"footerDist":720}).as_object().unwrap().clone()
}
pub fn section_settings_from_xml(xml: &str) -> JsonMap {
    let mut m = default_section();
    m.insert("gutter".into(), json!(0));
    let Ok(s) = root(xml) else { return m };
    for (tag, key, attr) in [
        ("w:pgSz", "pageWidth", "w:w"),
        ("w:pgSz", "pageHeight", "w:h"),
        ("w:pgMar", "marginTop", "w:top"),
        ("w:pgMar", "marginRight", "w:right"),
        ("w:pgMar", "marginBottom", "w:bottom"),
        ("w:pgMar", "marginLeft", "w:left"),
        ("w:pgMar", "headerDist", "w:header"),
        ("w:pgMar", "footerDist", "w:footer"),
        ("w:pgMar", "gutter", "w:gutter"),
        ("w:cols", "columns", "w:num"),
        ("w:cols", "colSpace", "w:space"),
    ] {
        if let Some(v) = s.deep(tag).and_then(|n| n.num(attr)) {
            m.insert(key.into(), json!(v));
        }
    }
    if s.deep("w:pgSz")
        .is_some_and(|p| p.attr("w:orient") == Some("landscape"))
    {
        m.insert("orientation".into(), json!("landscape"));
    }
    if s.deep("w:pgBorders").is_some_and(|p| {
        p.tags().any(|side| {
            matches!(
                side.name.as_str(),
                "w:top" | "w:left" | "w:bottom" | "w:right"
            ) && side
                .attr("w:val")
                .is_some_and(|s| !matches!(s, "none" | "nil"))
        })
    }) {
        m.insert("pageBorder".into(), json!(true));
    }
    if let Some(v @ ("center" | "both" | "bottom")) =
        s.deep("w:vAlign").and_then(|n| n.attr("w:val"))
    {
        m.insert("vAlign".into(), json!(v));
    }
    if let Some(v) = s
        .deep("w:textDirection")
        .and_then(|n| n.attr("w:val"))
        .filter(|v| *v != "lrTb")
    {
        m.insert("textDirection".into(), json!(v));
    }
    if let Some(g) = s.deep("w:docGrid") {
        let mut grid = json!({"type":g.attr("w:type").filter(|s|matches!(*s,"default"|"lines"|"linesAndChars"|"snapToChars")).unwrap_or("default")});
        if let Some(v) = g.num("w:linePitch").filter(|v| *v >= 0) {
            grid["linePitch"] = json!(v)
        }
        if let Some(v) = g.num("w:charSpace") {
            grid["charSpace"] = json!(v)
        }
        m.insert("docGrid".into(), grid);
    }
    m
}
pub fn read_section_settings(parsed: &ParsedDoc) -> JsonMap {
    section_settings_from_xml(
        parsed
            .blocks
            .iter()
            .filter(|b| b.hidden)
            .filter_map(|b| b.original_xml.as_deref())
            .find(|s| s.contains("<w:sectPr"))
            .unwrap_or(""),
    )
}
pub fn section_text_width(xml: &str) -> i64 {
    section_text_area(xml).0
}
pub(super) fn section_text_area(xml: &str) -> (i64, i64) {
    let s = section_settings_from_xml(xml);
    let num = |key: &str| s[key].as_i64().unwrap_or(0) as i128;
    let columns = num("columns").max(1);
    let width = num("pageWidth") - num("marginLeft") - num("marginRight") - num("gutter");
    let width = (width - (columns - 1) * num("colSpace")).div_euclid(columns);
    let height = num("pageHeight") - num("marginTop").abs() - num("marginBottom").abs();
    let bounded = |v: i128| v.clamp(i64::MIN as i128, i64::MAX as i128) as i64;
    (bounded(width), bounded(height))
}
fn tag_re(name: &str) -> Regex {
    Regex::new(&format!(r"(?s)<w:{name}\b[^>]*?(/>|>.*?</w:{name}>)")).unwrap()
}
fn insert_before(xml: &mut String, tag: &str, anchors: &[&str], priority: bool) {
    let pos = if priority {
        anchors.iter().find_map(|s| xml.find(&format!("<w:{s}")))
    } else {
        anchors
            .iter()
            .filter_map(|s| xml.find(&format!("<w:{s}")))
            .min()
    };
    if let Some(at) = pos.or_else(|| xml.find("</w:sectPr>")) {
        xml.insert_str(at, tag)
    }
}
fn set_attr(xml: &str, key: &str, v: &str) -> Result<String, String> {
    super::patch::edit_attr(xml, key, Some(v))
}
pub fn apply_page_num_type(
    original: &str,
    fmt: Option<&str>,
    start: Option<i64>,
) -> Result<String, String> {
    let re = tag_re("pgNumType");
    if fmt.is_none() && start.is_none() {
        return Ok(re.replace_all(original, "").into_owned());
    }
    let mut s = original.to_owned();
    let existing = re.find(original);
    let mut tag = existing.map_or("<w:pgNumType/>", |m| m.as_str()).to_owned();
    if let Some(fmt) = fmt {
        tag = set_attr(&tag, "w:fmt", fmt)?
    }
    if let Some(i) = start {
        if i < 0 {
            return Err("page number start must be non-negative".into());
        }
        tag = set_attr(&tag, "w:start", &i.to_string())?
    }
    if let Some(m) = existing {
        s.replace_range(m.range(), &tag)
    } else {
        insert_before(&mut s, &tag, &["cols", "docGrid"], true)
    }
    Ok(s)
}
fn number(v: &Value) -> Option<i64> {
    v.as_i64()
        .or_else(|| v.as_str()?.parse().ok())
        .or_else(|| v.as_f64().map(|f| f as i64))
}
pub fn apply_section_settings(original: &str, settings: &JsonMap) -> Result<String, String> {
    let mut xml = if original.is_empty() {
        r#"<w:sectPr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"></w:sectPr>"#.to_owned()
    } else {
        Regex::new(r"(<w:sectPr\b[^>]*?)/>")
            .unwrap()
            .replace(original, "$1></w:sectPr>")
            .into_owned()
    };
    let mut cfg = section_settings_from_xml(&xml);
    for (k, v) in settings.iter().filter(|(_, v)| !v.is_null()) {
        cfg.insert(k.clone(), v.clone());
    }
    let int = |k: &str, min: Option<i64>| -> Result<i64, String> {
        let v = cfg
            .get(k)
            .and_then(number)
            .ok_or_else(|| format!("invalid section setting {k}"))?;
        if let Some(m) = min.filter(|m| v < *m) {
            return Err(format!("section setting {k} must be >= {m}"));
        }
        Ok(v)
    };
    let (mut w, mut h) = (int("pageWidth", Some(1))?, int("pageHeight", Some(1))?);
    let landscape = match cfg["orientation"].as_str() {
        Some("landscape") => true,
        Some("portrait") => false,
        _ => return Err("orientation must be portrait or landscape".into()),
    };
    if (landscape && w < h) || (!landscape && w > h) {
        std::mem::swap(&mut w, &mut h)
    }
    let orient = if landscape {
        r#" w:orient="landscape""#
    } else {
        ""
    };
    let size = format!(r#"<w:pgSz w:w="{w}" w:h="{h}"{orient}/>"#);
    let fresh = root(&xml)?.tags().next().is_none();
    if fresh
        || ["pageWidth", "pageHeight", "orientation"]
            .iter()
            .any(|k| settings.contains_key(*k))
    {
        if let Some(n) = root(&xml)?.child("w:pgSz") {
            let tag = set_attr(n.raw(&xml), "w:w", &w.to_string())?;
            let tag = set_attr(&tag, "w:h", &h.to_string())?;
            let tag = super::patch::edit_attr(&tag, "w:orient", landscape.then_some("landscape"))?;
            xml.replace_range(n.start..n.end, &tag);
        } else {
            insert_before(
                &mut xml,
                &size,
                &["pgMar", "pgBorders", "lnNumType", "pgNumType", "cols"],
                false,
            );
        }
    }
    let margins = format!(
        r#"<w:pgMar w:top="{}" w:right="{}" w:bottom="{}" w:left="{}" w:header="{}" w:footer="{}" w:gutter="{}"/>"#,
        int("marginTop", None)?,
        int("marginRight", None)?,
        int("marginBottom", None)?,
        int("marginLeft", None)?,
        int("headerDist", Some(0))?,
        int("footerDist", Some(0))?,
        int("gutter", Some(0))?
    );
    if let Some(border) = settings.get("pageBorder").and_then(Value::as_bool) {
        if let Some(n) = root(&xml)?.child("w:pgBorders") {
            if !border
                || !section_settings_from_xml(&xml)["pageBorder"]
                    .as_bool()
                    .unwrap_or(false)
            {
                xml.replace_range(n.start..n.end, "");
            }
        }
        if border && root(&xml)?.child("w:pgBorders").is_none() {
            let mut borders = String::from(r#"<w:pgBorders w:offsetFrom="page">"#);
            for side in ["top", "left", "bottom", "right"] {
                borders.push_str(&format!(
                    r#"<w:{side} w:val="single" w:sz="4" w:space="24" w:color="auto"/>"#
                ));
            }
            borders.push_str("</w:pgBorders>");
            insert_before(
                &mut xml,
                &borders,
                &["lnNumType", "pgNumType", "cols", "docGrid"],
                false,
            );
        }
    }
    let margin_keys = [
        ("marginTop", "w:top"),
        ("marginRight", "w:right"),
        ("marginBottom", "w:bottom"),
        ("marginLeft", "w:left"),
        ("headerDist", "w:header"),
        ("footerDist", "w:footer"),
        ("gutter", "w:gutter"),
    ];
    if let Some(m) = root(&xml)?.child("w:pgMar") {
        let mut tag = m.raw(&xml).to_owned();
        for (key, attr) in margin_keys {
            if settings.contains_key(key) {
                tag = set_attr(&tag, attr, &int(key, None)?.to_string())?;
            }
        }
        xml.replace_range(m.start..m.end, &tag);
    } else if fresh
        || margin_keys
            .iter()
            .any(|(key, _)| settings.contains_key(*key))
    {
        insert_before(
            &mut xml,
            &margins,
            &["pgBorders", "lnNumType", "pgNumType", "cols"],
            false,
        )
    }
    if fresh || settings.contains_key("columns") || settings.contains_key("colSpace") {
        let columns = int("columns", Some(1))?;
        let space = int("colSpace", Some(0))?;
        let num = if columns > 1 {
            format!(" w:num=\"{columns}\"")
        } else {
            String::new()
        };
        let mut cols = format!(r#"<w:cols{num} w:space="{space}"/>"#);
        if let Some(m) = tag_re("cols").find(&xml) {
            if let Ok(n) = root(m.as_str()) {
                if n.num("w:num").unwrap_or(1) == columns {
                    cols = set_attr(m.as_str(), "w:space", &space.to_string())?
                }
            }
            xml.replace_range(m.range(), &cols)
        } else {
            insert_before(
                &mut xml,
                &cols,
                &[
                    "formProt",
                    "vAlign",
                    "noEndnote",
                    "titlePg",
                    "textDirection",
                    "bidi",
                    "rtlGutter",
                    "docGrid",
                ],
                false,
            )
        }
    }
    let mut optional = |k: &str, tag: &str, anchors: &[&str]| {
        xml = tag_re(k).replace_all(&xml, "").into_owned();
        if !tag.is_empty() {
            insert_before(&mut xml, tag, anchors, true)
        }
    };
    if let Some(v) = settings.get("vAlign") {
        let tag = match v.as_str() {
            Some("top") => String::new(),
            Some(s @ ("center" | "both" | "bottom")) => format!("<w:vAlign w:val=\"{s}\"/>"),
            _ if v.is_null() => String::new(),
            _ => return Err("invalid vAlign".into()),
        };
        optional("vAlign", &tag, &["titlePg", "textDirection", "docGrid"]);
    }
    if let Some(v) = settings.get("textDirection") {
        let tag = if let Some(name) = v.as_str().filter(|v| *v != "lrTb") {
            format!("<w:textDirection w:val=\"{}\"/>", escape_xml_attr(name)?)
        } else {
            String::new()
        };
        optional("textDirection", &tag, &["docGrid"]);
    }
    if let Some(g) = settings.get("docGrid") {
        let mut tag = String::new();
        if g.as_object().is_some_and(|m| !m.is_empty()) {
            let ty = g["type"].as_str().unwrap_or("default");
            if !matches!(ty, "default" | "lines" | "linesAndChars" | "snapToChars") {
                return Err("invalid docGrid type".into());
            }
            tag.push_str("<w:docGrid");
            if ty != "default" {
                tag.push_str(&format!(" w:type=\"{ty}\""))
            }
            for k in ["linePitch", "charSpace"] {
                if !g[k].is_null() {
                    tag.push_str(&format!(
                        " w:{k}=\"{}\"",
                        number(&g[k]).ok_or("invalid docGrid number")?
                    ))
                }
            }
            tag.push_str("/>")
        }
        optional("docGrid", &tag, &[]);
    }
    Ok(xml)
}
pub fn apply_section_start_type(xml: &str, kind: &str) -> Result<String, String> {
    if !matches!(
        kind,
        "nextPage" | "continuous" | "evenPage" | "oddPage" | "nextColumn"
    ) {
        return Err("invalid section start type".into());
    }
    let mut out = tag_re("type").replace_all(xml, "").into_owned();
    if kind != "nextPage" {
        insert_before(
            &mut out,
            &format!("<w:type w:val=\"{kind}\"/>"),
            &[
                "type",
                "pgSz",
                "pgMar",
                "paperSrc",
                "pgBorders",
                "lnNumType",
                "pgNumType",
                "cols",
                "formProt",
                "vAlign",
                "noEndnote",
                "titlePg",
                "textDirection",
                "bidi",
                "rtlGutter",
                "docGrid",
            ],
            false,
        )
    }
    Ok(out)
}
