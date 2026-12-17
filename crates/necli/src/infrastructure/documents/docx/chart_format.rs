//! Native DrawingML chart and axis display preferences.
use super::xml_utils::{escape_xml_attr as attr, escape_xml_text as esc, XNode};
use crate::core::{model_mapper::value_text, models::primitives::JsonMap};
use serde_json::{json, Value};

const LABEL_FIELDS: [(&str, &str); 4] = [
    ("value", "showVal"),
    ("category", "showCatName"),
    ("series", "showSerName"),
    ("percent", "showPercent"),
];
const POSITIONS: [(&str, &str); 9] = [
    ("center", "ctr"),
    ("insideEnd", "inEnd"),
    ("insideBase", "inBase"),
    ("outsideEnd", "outEnd"),
    ("bestFit", "bestFit"),
    ("top", "t"),
    ("bottom", "b"),
    ("left", "l"),
    ("right", "r"),
];
const LEGEND: [(&str, &str); 5] = [
    ("top", "t"),
    ("bottom", "b"),
    ("left", "l"),
    ("right", "r"),
    ("topRight", "tr"),
];
pub fn value<'a>(n: &'a XNode, tag: &str) -> Option<&'a str> {
    n.child(&format!("c:{tag}"))?.attr("val")
}
pub fn rich_text(n: &XNode) -> String {
    if n.name == "a:t" {
        n.text()
    } else {
        n.tags().map(rich_text).collect()
    }
}
pub fn title_xml(text: &str) -> Result<String, String> {
    Ok(format!(
        r#"<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{}</a:t></a:r></a:p></c:rich></c:tx><c:layout/><c:overlay val="0"/></c:title>"#,
        esc(text)?
    ))
}
pub fn shape_xml(
    color: &str,
    key: &str,
    outline: bool,
    line_width: Option<f64>,
) -> Result<String, String> {
    let fill = format!(
        r#"<a:solidFill><a:srgbClr val="{}"/></a:solidFill>"#,
        attr(color)?
    );
    let w = line_width
        .map(|v| format!(r#" w="{}""#, (v * 12700.).round_ties_even() as i64))
        .unwrap_or_default();
    let line = if outline {
        format!("<a:ln{w}>{fill}</a:ln>")
    } else {
        String::new()
    };
    Ok(format!("<c:{key}>{fill}{line}</c:{key}>"))
}
pub fn marker_xml(spec: &Value) -> Result<String, String> {
    let symbol = attr(spec["symbol"].as_str().unwrap_or("circle"))?;
    let size = spec["size"]
        .as_u64()
        .map(|n| format!(r#"<c:size val="{n}"/>"#))
        .unwrap_or_default();
    let shape = spec["color"]
        .as_str()
        .map(|s| shape_xml(s, "spPr", true, None))
        .transpose()?
        .unwrap_or_default();
    Ok(format!(
        r#"<c:marker><c:symbol val="{symbol}"/>{size}{shape}</c:marker>"#
    ))
}
pub fn legend_xml(v: &Value) -> Result<String, String> {
    if v == false {
        return Ok(String::new());
    }
    let position = v["position"].as_str().unwrap_or("bottom");
    let code = LEGEND
        .iter()
        .find(|(k, _)| *k == position)
        .ok_or("invalid legend position")?
        .1;
    Ok(format!(
        r#"<c:legend><c:legendPos val="{code}"/><c:overlay val="{}"/></c:legend>"#,
        u8::from(v["overlay"] == true)
    ))
}
fn num_format(v: &Value) -> Result<String, String> {
    Ok(if let Some(s) = v["numberFormat"].as_str() {
        format!(r#"<c:numFmt formatCode="{}" sourceLinked="0"/>"#, attr(s)?)
    } else {
        String::new()
    })
}
pub fn labels_xml(spec: &Value) -> Result<String, String> {
    let mut out = "<c:dLbls>".to_owned() + &num_format(spec)?;
    if let Some(pos) = spec["position"].as_str() {
        let code = POSITIONS
            .iter()
            .find(|(k, _)| *k == pos)
            .ok_or("invalid label position")?
            .1;
        out += &format!(r#"<c:dLblPos val="{code}"/>"#)
    }
    for (key, tag) in LABEL_FIELDS {
        out += &format!(r#"<c:{tag} val="{}"/>"#, u8::from(spec[key] == true))
    }
    Ok(out + "</c:dLbls>")
}
pub fn axis_xml(
    id: i64,
    cross: i64,
    numeric: bool,
    pos: &str,
    spec: &Value,
    secondary: bool,
    hidden: bool,
) -> Result<String, String> {
    let mut scale = r#"<c:orientation val="minMax"/>"#.to_owned();
    for key in ["max", "min"] {
        if let Some(v) = spec.get(key) {
            scale += &format!(r#"<c:{key} val="{}"/>"#, attr(&value_text(v))?)
        }
    }
    let grid = if spec["gridlines"] == true {
        "<c:majorGridlines/>"
    } else {
        ""
    };
    let title = spec["title"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(title_xml)
        .transpose()?
        .unwrap_or_default();
    let fmt = num_format(spec)?;
    let crossing = if secondary { "max" } else { "autoZero" };
    let tag = if numeric { "valAx" } else { "catAx" };
    let tail = if numeric {
        let mut x = r#"<c:crossBetween val="between"/>"#.to_string();
        if let Some(v) = spec.get("majorUnit") {
            x += &format!(r#"<c:majorUnit val="{}"/>"#, attr(&value_text(v))?)
        }
        x
    } else {
        r#"<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/>"#.into()
    };
    Ok(format!(
        r#"<c:{tag}><c:axId val="{id}"/><c:scaling>{scale}</c:scaling><c:delete val="{}"/><c:axPos val="{}"/>{grid}{title}{fmt}<c:tickLblPos val="nextTo"/><c:crossAx val="{cross}"/><c:crosses val="{crossing}"/>{tail}</c:{tag}>"#,
        u8::from(hidden),
        attr(pos)?
    ))
}
fn color(n: &XNode, line: bool) -> Option<&str> {
    n.path(if line {
        "c:spPr/a:ln/a:solidFill/a:srgbClr"
    } else {
        "c:spPr/a:solidFill/a:srgbClr"
    })?
    .attr("val")
}
fn numeric(v: Option<&str>) -> Option<f64> {
    v?.parse::<f64>().ok().filter(|n| n.is_finite())
}
pub fn series_format(n: &XNode) -> JsonMap {
    let mut m = json!({});
    if let Some(c) = color(n, false).or_else(|| color(n, true)) {
        m["color"] = json!(c)
    }
    if let Some(w) = numeric(n.path("c:spPr/a:ln").and_then(|n| n.attr("w"))) {
        m["lineWidth"] = json!(w / 12700.)
    }
    if let Some(marker) = n.child("c:marker") {
        let mut spec = json!({});
        if let Some(s) = value(marker, "symbol") {
            spec["symbol"] = json!(s)
        }
        if let Some(size) = numeric(value(marker, "size")) {
            spec["size"] = json!(size as i64)
        }
        if let Some(c) = color(marker, false) {
            spec["color"] = json!(c)
        }
        m["marker"] = spec
    }
    for point in n.named("c:dPt") {
        if let (Some(i), Some(c)) = (value(point, "idx"), color(point, false)) {
            m["pointColors"][i] = json!(c)
        }
    }
    m.as_object().unwrap().clone()
}
pub fn label_format(n: &XNode) -> JsonMap {
    let mut m = json!({});
    for (key, tag) in LABEL_FIELDS {
        if let Some(v) = value(n, tag) {
            m[key] = json!(matches!(v, "1" | "true"))
        }
    }
    if let Some((pos, _)) = POSITIONS
        .iter()
        .find(|(_, code)| value(n, "dLblPos") == Some(*code))
    {
        m["position"] = json!(pos)
    }
    if let Some(s) = n.child("c:numFmt").and_then(|n| n.attr("formatCode")) {
        m["numberFormat"] = json!(s)
    }
    m.as_object().unwrap().clone()
}
pub fn display_format(chart: &XNode, plot: &XNode, area: &XNode) -> JsonMap {
    let mut m = json!({"legend":false});
    if let Some(legend) = chart.child("c:legend") {
        let pos = LEGEND
            .iter()
            .find(|(_, code)| value(legend, "legendPos") == Some(*code))
            .map_or("bottom", |(s, _)| *s);
        m["legend"] =
            json!({"position":pos,"overlay":matches!(value(legend,"overlay"),Some("1"|"true"))})
    }
    if let Some(s) = value(chart, "dispBlanksAs") {
        m["blanks"] = json!(s)
    }
    if let Some(labels) = plot.child("c:dLbls") {
        m["labels"] = json!(label_format(labels))
    }
    if let Some(s) = value(plot, "barDir") {
        m["direction"] = json!(match s {
            "bar" => "horizontal",
            "col" => "vertical",
            _ => s,
        })
    }
    for k in ["grouping", "scatterStyle"] {
        if let Some(s) = value(plot, k) {
            m[k] = json!(s)
        }
    }
    for (k, tag) in [
        ("holeSize", "holeSize"),
        ("firstSliceAngle", "firstSliceAng"),
    ] {
        if let Some(v) = numeric(value(plot, tag)) {
            m[k] = json!(v as i64)
        }
    }
    let ids = plot
        .named("c:axId")
        .filter_map(|n| n.attr("val"))
        .collect::<Vec<_>>();
    for axis in area
        .tags()
        .filter(|n| matches!(n.name.as_str(), "c:catAx" | "c:valAx" | "c:dateAx"))
    {
        let id = value(axis, "axId");
        let key = if !ids.is_empty() && id == ids.first().copied() {
            "x"
        } else if ids.len() > 1 && id == ids.get(1).copied() {
            "y"
        } else if matches!(value(axis, "axPos"), Some("b" | "t")) || axis.name != "c:valAx" {
            continue;
        } else {
            "secondaryY"
        };
        let mut props = json!({"gridlines":axis.child("c:majorGridlines").is_some()});
        if let Some(t) = axis.child("c:title") {
            props["title"] = json!(rich_text(t))
        }
        if let Some(s) = axis.child("c:numFmt").and_then(|n| n.attr("formatCode")) {
            props["numberFormat"] = json!(s)
        }
        for bound in ["min", "max", "majorUnit"] {
            let src = if bound == "majorUnit" {
                Some(axis)
            } else {
                axis.child("c:scaling")
            };
            if let Some(n) = numeric(src.and_then(|n| value(n, bound))) {
                props[bound] = json!(n)
            }
        }
        m["axes"][key] = props;
    }
    m.as_object().unwrap().clone()
}
