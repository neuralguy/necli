use super::xml_utils::{escape_xml_attr, XNode};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
use std::collections::BTreeSet;
pub const BORDER_SIDES: [&str; 6] = ["top", "left", "bottom", "right", "insideH", "insideV"];
const LOOK: [(&str, &str, u32); 6] = [
    ("header", "firstRow", 0x20),
    ("total", "lastRow", 0x40),
    ("firstColumn", "firstColumn", 0x80),
    ("lastColumn", "lastColumn", 0x100),
    ("bandRows", "noHBand", 0x200),
    ("bandColumns", "noVBand", 0x400),
];
pub fn border_xml(tag: &str, borders: &JsonMap) -> Result<String, String> {
    let mut xml = format!("<w:{tag}>");
    for side in BORDER_SIDES {
        if let Some(s) = borders.get(side) {
            let style = escape_xml_attr(s["style"].as_str().unwrap_or("single"))?;
            let width = s["width"].as_i64().unwrap_or(4);
            let color = escape_xml_attr(s["color"].as_str().unwrap_or("auto"))?;
            xml.push_str(&format!(
                r#"<w:{side} w:val="{style}" w:sz="{width}" w:color="{color}"/>"#
            ));
        }
    }
    Ok(format!("{xml}</w:{tag}>"))
}
pub fn border_model(n: &XNode) -> JsonMap {
    let mut out = JsonMap::new();
    for side in BORDER_SIDES {
        let alias = match side {
            "left" => "w:start",
            "right" => "w:end",
            _ => "",
        };
        if let Some(e) = n.child(&format!("w:{side}")).or_else(|| n.child(alias)) {
            let mut s = JsonMap::new();
            if let Some(v) = e.attr("w:val") {
                s.insert("style".into(), json!(v));
            }
            if let Some(v) = e.num("w:sz").filter(|v| *v >= 0) {
                s.insert("width".into(), json!(v));
            }
            if let Some(v) = e.attr("w:color") {
                s.insert("color".into(), json!(v));
            }
            out.insert(side.into(), Value::Object(s));
        }
    }
    out
}
pub fn shading_xml(color: Option<&str>) -> Result<String, String> {
    Ok(match color {
        None | Some("none") => r#"<w:shd w:val="nil"/>"#.into(),
        Some(s) => format!(
            r#"<w:shd w:val="clear" w:color="auto" w:fill="{}"/>"#,
            escape_xml_attr(s)?
        ),
    })
}
pub fn table_look_xml(look: &JsonMap) -> String {
    let attrs = LOOK
        .into_iter()
        .map(|(key, tag, _)| {
            let enabled = look
                .get(key)
                .and_then(Value::as_bool)
                .unwrap_or(matches!(key, "header" | "bandRows"))
                ^ key.starts_with("band");
            format!("w:{tag}=\"{}\"", u8::from(enabled))
        })
        .collect::<Vec<_>>()
        .join(" ");
    format!("<w:tblLook {attrs}/>")
}
pub fn table_look_model(n: &XNode) -> JsonMap {
    let mask = n
        .attr("w:val")
        .and_then(|v| u32::from_str_radix(v, 16).ok());
    LOOK.into_iter()
        .filter_map(|(key, tag, bit)| {
            let enabled = n
                .attr(&format!("w:{tag}"))
                .map(|v| matches!(v, "1" | "true" | "on"))
                .or_else(|| mask.map(|m| m & bit != 0))?;
            Some((key.into(), json!(enabled ^ key.starts_with("band"))))
        })
        .collect()
}
pub fn table_width_properties(
    model: &Value,
    available: i64,
    columns: &[i64],
) -> Result<(String, String, Vec<i64>), String> {
    let mut total = available;
    let layout = model["layout"].as_str().unwrap_or("fixed");
    let layout_xml = format!(
        r#"<w:tblLayout w:type="{}"/>"#,
        escape_xml_attr(&layout.to_ascii_lowercase())?
    );
    let pref = if model["width"].is_object() {
        let w = &model["width"];
        if w["unit"] == "twips" {
            total = w["value"].as_i64().ok_or("invalid table width")?;
            format!(r#"<w:tblW w:w="{total}" w:type="dxa"/>"#)
        } else {
            let pct = w["value"].as_f64().ok_or("invalid table width")?;
            total = (available as f64 * pct / 100.).round_ties_even() as i64;
            format!(
                r#"<w:tblW w:w="{}" w:type="pct"/>"#,
                (pct * 50.).round_ties_even() as i64
            )
        }
    } else if let Some(v) = model["colWidthsTwips"].as_array() {
        if v.len() != columns.len() {
            return Err("table column widths must match the column count".into());
        }
        let widths = v
            .iter()
            .map(|n| n.as_i64().ok_or("invalid table column width"))
            .collect::<Result<Vec<_>, _>>()?;
        let sum = widths.iter().map(|v| *v as i128).sum::<i128>();
        return Ok((
            format!(r#"<w:tblW w:w="{sum}" w:type="dxa"/>"#),
            layout_xml,
            widths,
        ));
    } else if layout == "autoFit" {
        r#"<w:tblW w:w="0" w:type="auto"/>"#.into()
    } else {
        r#"<w:tblW w:w="5000" w:type="pct"/>"#.into()
    };
    if total < columns.len() as i64 {
        return Err("table width is too small for its column count".into());
    }
    let ratios = model["colWidthsTwips"]
        .as_array()
        .or_else(|| model["colWidthsPct"].as_array())
        .map(|r| {
            r.iter()
                .map(|v| v.as_f64().unwrap_or(0.))
                .collect::<Vec<_>>()
        })
        .unwrap_or_else(|| columns.iter().map(|c| *c as f64).collect());
    let sum = ratios.iter().sum::<f64>();
    if ratios.len() != columns.len() || sum <= 0. {
        return Err(
            "table column widths must match the column count and have a positive sum".into(),
        );
    }
    let (mut prev, mut cumulative, mut widths) = (0, 0., vec![]);
    for (i, ratio) in ratios.iter().enumerate() {
        cumulative += ratio;
        let end = ((total as f64 * cumulative / sum).round_ties_even() as i64)
            .clamp(prev + 1, total - ratios.len() as i64 + i as i64 + 1);
        widths.push(end - prev);
        prev = end;
    }
    Ok((pref, layout_xml, widths))
}
pub fn width_model(n: &XNode) -> JsonMap {
    let mut m = JsonMap::new();
    if let Some(w) = n.child("w:tblW") {
        if let Some(amount) = w.num("w:w").filter(|v| *v >= 0) {
            match w.attr("w:type") {
                Some("pct") => {
                    m.insert(
                        "width".into(),
                        json!({"unit":"percent","value":amount as f64/50.}),
                    );
                }
                Some("dxa") => {
                    m.insert("width".into(), json!({"unit":"twips","value":amount}));
                }
                _ => {}
            }
        }
    }
    for (key, tag) in [
        ("layout", "w:tblLayout"),
        ("align", "w:jc"),
        ("styleId", "w:tblStyle"),
    ] {
        if let Some(v) = n
            .child(tag)
            .and_then(|e| e.attr("w:val").or_else(|| e.attr("w:type")))
        {
            m.insert(
                key.into(),
                json!(if v == "autofit" { "autoFit" } else { v }),
            );
        }
    }
    if let Some(s @ ("ReportGrid" | "ReportStriped" | "ReportMinimal" | "ReportAcademic")) =
        m.get("styleId").and_then(Value::as_str)
    {
        m.insert("style".into(), json!(s[6..].to_ascii_lowercase()));
    }
    m
}
pub fn table_styles_xml(xml: &str, presets: &BTreeSet<String>) -> Result<String, String> {
    let mut styles = String::new();
    for p in presets {
        let mut chars = p.chars();
        let Some(c) = chars.next() else { continue };
        let name = format!("{}{}", c.to_uppercase(), chars.as_str().to_lowercase());
        let id = format!("Report{name}");
        if xml.contains(&format!("w:styleId=\"{id}\"")) {
            continue;
        }
        let mut borders = BORDER_SIDES
            .iter()
            .map(|s| (s.to_string(), json!({"style":"nil"})))
            .collect::<JsonMap>();
        let (mut header, mut total, mut band) = (String::new(), String::new(), String::new());
        match p.as_str() {
            "grid" => {
                for v in borders.values_mut() {
                    *v = json!({"color":"8497B0"})
                }
                header = shading_xml(Some("D9E5F4"))?
            }
            "striped" => {
                header = shading_xml(Some("CADCF2"))?;
                total = shading_xml(Some("E0EAF7"))?;
                band = shading_xml(Some("F0F5FB"))?
            }
            "minimal" => {
                borders.insert("insideH".into(), json!({"color":"D0D5DD"}));
            }
            _ => {
                for side in ["top", "bottom"] {
                    borders.insert(side.into(), json!({"width":8,"color":"000000"}));
                }
                header = border_xml(
                    "tcBorders",
                    json!({"bottom":{"width":6,"color":"000000"}})
                        .as_object()
                        .unwrap(),
                )?
            }
        }
        let mut regions = format!(
            r#"<w:tblStylePr w:type="firstRow"><w:rPr><w:b/></w:rPr><w:tcPr>{header}</w:tcPr></w:tblStylePr><w:tblStylePr w:type="lastRow"><w:rPr><w:b/></w:rPr><w:tcPr>{total}</w:tcPr></w:tblStylePr>"#
        );
        if !band.is_empty() {
            for k in ["band1Horz", "band1Vert"] {
                regions.push_str(&format!(
                    r#"<w:tblStylePr w:type="{k}"><w:tcPr>{band}</w:tcPr></w:tblStylePr>"#
                ))
            }
        }
        styles.push_str(&format!(r#"<w:style w:type="table" w:styleId="{}"><w:name w:val="Report {}"/><w:tblPr>{}</w:tblPr>{regions}</w:style>"#,escape_xml_attr(&id)?,escape_xml_attr(&name)?,border_xml("tblBorders",&borders)?))
    }
    Ok(xml.replacen("</w:styles>", &format!("{styles}</w:styles>"), 1))
}
pub fn row_format_model(row: &XNode) -> JsonMap {
    let mut m = JsonMap::new();
    let Some(p) = row.child("w:trPr") else {
        return m;
    };
    for (key, tag) in [
        ("repeatHeader", "w:tblHeader"),
        ("cantSplit", "w:cantSplit"),
    ] {
        if let Some(f) = p.child(tag) {
            m.insert(
                key.into(),
                json!(!matches!(f.attr("w:val"), Some("0" | "false" | "off"))),
            );
        }
    }
    if let Some(h) = p.child("w:trHeight") {
        if let Some(v) = h.num("w:val").filter(|v| *v >= 0) {
            m.insert("height".into(), json!(v));
            m.insert(
                "heightRule".into(),
                json!(h.attr("w:hRule").unwrap_or("atLeast")),
            );
        }
    }
    m
}
pub fn row_properties_xml(spec: &JsonMap) -> Result<JsonMap, String> {
    let mut m = JsonMap::new();
    for (key, tag) in [
        ("cantSplit", "w:cantSplit"),
        ("height", "w:trHeight"),
        ("repeatHeader", "w:tblHeader"),
    ] {
        if let Some(v) = spec.get(key) {
            let s = if key == "height" {
                format!(
                    r#"<w:trHeight w:val="{}" w:hRule="{}"/>"#,
                    v.as_i64().ok_or("invalid row height")?,
                    escape_xml_attr(
                        spec.get("heightRule")
                            .and_then(Value::as_str)
                            .unwrap_or("atLeast")
                    )?
                )
            } else {
                format!("<{tag}{}/>", if v == true { "" } else { " w:val=\"0\"" })
            };
            m.insert(tag.into(), json!(s));
        }
    }
    Ok(m)
}
pub fn row_header_count(table: &XNode) -> usize {
    table
        .named("w:tr")
        .take_while(|r| row_format_model(r).get("repeatHeader") == Some(&Value::Bool(true)))
        .count()
}
