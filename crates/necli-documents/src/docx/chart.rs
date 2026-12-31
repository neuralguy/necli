use super::xml_utils::{root, XNode};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
use std::collections::HashSet;
pub const MAX_XLSX_ROWS: usize = 1_048_576;
pub const MAX_XLSX_COLS: usize = 16_384;
pub const CHART_WORKBOOK_REL_TYPE: &str =
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/package";
pub const XML_DECL: &str = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n";
pub const ACCENT_COLORS: [&str; 6] = ["4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47"];
fn chart_kind(tag: &str) -> &'static str {
    match tag {
        "c:barChart" | "c:bar3DChart" => "bar",
        "c:lineChart" | "c:line3DChart" => "line",
        "c:pieChart" | "c:pie3DChart" => "pie",
        "c:doughnutChart" => "doughnut",
        "c:areaChart" | "c:area3DChart" => "area",
        "c:scatterChart" => "scatter",
        _ => "other",
    }
}
fn cache_points(container: Option<&XNode>) -> Vec<Option<String>> {
    let Some(c) = container else { return vec![] };
    let Some(cache) = [
        "c:strRef/c:strCache",
        "c:numRef/c:numCache",
        "c:strLit",
        "c:numLit",
    ]
    .into_iter()
    .find_map(|path| c.path(path)) else {
        return vec![];
    };
    let count = cache
        .child("c:ptCount")
        .and_then(|n| n.num("val"))
        .unwrap_or(0)
        .clamp(0, MAX_XLSX_ROWS as i64) as usize;
    let mut out = vec![None; count];
    for pt in cache.named("c:pt") {
        let Some(idx) = pt
            .attr("idx")
            .and_then(|s| s.parse::<usize>().ok())
            .filter(|i| *i < MAX_XLSX_ROWS)
        else {
            continue;
        };
        if idx >= out.len() {
            out.resize(idx + 1, None)
        }
        out[idx] = Some(pt.child("c:v").map(XNode::text).unwrap_or_default())
    }
    out
}
fn numeric_points(n: Option<&XNode>) -> Vec<Option<f64>> {
    cache_points(n)
        .into_iter()
        .map(|s| s?.trim().parse::<f64>().ok().filter(|v| v.is_finite()))
        .collect()
}
pub fn parse_chart_part_xml(xml: &str, part_path: &str) -> Result<Option<JsonMap>, String> {
    let root = root(xml)?;
    let Some(chart) = root
        .child("c:chart")
        .filter(|_| root.name == "c:chartSpace")
    else {
        return Ok(None);
    };
    let Some(area) = chart.child("c:plotArea") else {
        return Ok(None);
    };
    let plots = area
        .tags()
        .filter(|n| n.name.ends_with("Chart"))
        .collect::<Vec<_>>();
    if plots.is_empty() {
        return Ok(None);
    }
    let mut kind = chart_kind(&plots[0].name);
    let mut categories = Vec::new();
    let mut indexed = vec![];
    let axes = |p: &XNode| {
        p.named("c:axId")
            .filter_map(|s| s.attr("val").map(str::to_owned))
            .collect::<HashSet<_>>()
    };
    let primary = axes(plots[0]);
    for p in &plots {
        let pk = chart_kind(&p.name);
        let ids = axes(p);
        for ser in p.named("c:ser") {
            let values = numeric_points(ser.child("c:val").or_else(|| ser.child("c:yVal")));
            let cat = ser.child("c:cat").or_else(|| ser.child("c:xVal"));
            if cat.is_some() && categories.is_empty() && pk != "scatter" {
                categories = cache_points(cat)
                    .into_iter()
                    .map(Option::unwrap_or_default)
                    .collect()
            }
            let mut item = json!({"values":values});
            item.as_object_mut().unwrap().extend(series_format(ser));
            if pk == "scatter" && cat.is_some() {
                item["xValues"] = json!(numeric_points(cat))
            }
            if plots.len() > 1 {
                item["kind"] = json!(pk);
                if let Some(labels) = p.child("c:dLbls") {
                    item["labels"] = json!(label_format(labels))
                }
                if !ids.is_empty() && ids.is_disjoint(&primary) {
                    item["axis"] = json!("secondary")
                }
            }
            if let Some(name) = ser
                .path("c:tx/c:v")
                .map(XNode::text)
                .or_else(|| cache_points(ser.child("c:tx")).into_iter().next().flatten())
            {
                item["name"] = json!(name)
            }
            let idx = ser
                .child("c:idx")
                .and_then(|n| n.num("val"))
                .filter(|v| *v >= 0);
            indexed.push((idx, item))
        }
    }
    if indexed.is_empty() {
        return Ok(None);
    }
    if indexed.iter().all(|(i, _)| i.is_some()) {
        indexed.sort_by_key(|(i, _)| *i)
    }
    let series = indexed.into_iter().map(|(_, s)| s).collect::<Vec<_>>();
    if plots.len() > 1
        && plots
            .iter()
            .all(|p| matches!(chart_kind(&p.name), "line" | "bar"))
    {
        kind = "combo"
    }
    let mut out = json!({"partPath":part_path,"kind":kind,"categories":categories,"series":series});
    out.as_object_mut()
        .unwrap()
        .extend(display_format(chart, plots[0], area));
    if let Some(title) = chart.child("c:title") {
        out["title"] = json!(title
            .all("a:t")
            .iter()
            .map(|n| n.text())
            .collect::<String>())
    }
    if matches!(kind, "other" | "scatter") || plots.len() > 1 {
        out["originalXml"] = Value::String(xml.to_owned())
    }
    Ok(out.as_object().cloned())
}
pub fn xlsx_col(i: usize) -> Result<String, String> {
    if i >= MAX_XLSX_COLS {
        return Err(format!("Excel column index out of range: {i}"));
    }
    let mut n = i + 1;
    let mut s = String::new();
    while n > 0 {
        s.insert(0, (b'A' + ((n - 1) % 26) as u8) as char);
        n = (n - 1) / 26
    }
    Ok(s)
}
const XLSX_WB: &str = r###"<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>"###;
const XLSX_WB_RELS: &str = r###"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>"###;
const XLSX_TOP_RELS: &str = r###"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>"###;
const XLSX_CT: &str = r###"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>"###;
use super::{
    chart_format::*,
    xml_utils::{escape_xml_attr as attr, escape_xml_text as esc},
};
use crate::core::model_mapper::value_text;
use base64::{engine::general_purpose::STANDARD, Engine};
use indexmap::IndexMap;
pub fn num_text(v: &Value) -> Option<String> {
    let f = v
        .as_f64()
        .or_else(|| v.as_str()?.parse::<f64>().ok())
        .filter(|n| n.is_finite())?;
    Some(value_text(&json!(f)))
}
type DataColumn = (String, Vec<Value>, bool);
pub fn chart_data_columns(chart: &Value) -> Result<Vec<DataColumn>, String> {
    let kind = chart["kind"].as_str().unwrap_or("line");
    let series = chart["series"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let categories = chart["categories"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let scatter = kind == "scatter";
    let circle = matches!(kind, "pie" | "doughnut");
    if !matches!(
        kind,
        "bar" | "line" | "pie" | "area" | "doughnut" | "scatter" | "combo"
    ) {
        return Err(format!("unsupported chart kind: {kind}"));
    }
    if series.is_empty() || (!scatter && categories.is_empty()) {
        return Err("chart requires series and, except for scatter charts, categories".into());
    }
    if scatter && !categories.is_empty() {
        return Err("scatter charts use numeric xValues instead of categories".into());
    }
    if circle && series.len() != 1 {
        return Err("pie and doughnut charts require exactly one series".into());
    }
    if kind == "combo" {
        let kinds = series
            .iter()
            .map(|s| s["kind"].as_str().unwrap_or(""))
            .collect::<HashSet<_>>();
        if kinds != HashSet::from(["bar", "line"]) {
            return Err("combo charts require bar and line series".into());
        }
        if chart["direction"] == "horizontal" || series.iter().all(|s| s["axis"] == "secondary") {
            return Err(
                "combo charts require vertical bars and at least one primary series".into(),
            );
        }
    }
    if let Some(axes) = chart["axes"].as_object() {
        if circle && !axes.is_empty() {
            return Err("pie and doughnut charts do not have axes".into());
        }
        if axes.contains_key("secondaryY") && !series.iter().any(|s| s["axis"] == "secondary") {
            return Err("secondaryY requires a series on the secondary axis".into());
        }
        for (k, spec) in axes {
            for field in ["min", "max", "majorUnit"] {
                if let Some(n) = spec.get(field) {
                    if k == "x" && !scatter {
                        return Err(
                            "numeric x-axis bounds and units require a scatter chart".into()
                        );
                    }
                    if num_text(n).is_none() {
                        return Err(format!("chart axis {k} must have finite bounds and step"));
                    }
                }
            }
            if spec["min"]
                .as_f64()
                .zip(spec["max"].as_f64())
                .is_some_and(|(a, b)| a >= b)
            {
                return Err(format!("chart axis {k} min must be less than max"));
            }
        }
    }
    let mut cols = vec![];
    if !scatter {
        cols.push((String::new(), categories.to_vec(), false))
    }
    for (i, s) in series.iter().enumerate() {
        let n = i + 1;
        let name = s["name"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| format!("Series {n}"));
        let values = s["values"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        let reference = if scatter {
            let x = s["xValues"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default();
            cols.push((format!("{name} X"), x.to_vec(), true));
            x
        } else {
            if s.get("xValues").is_some() {
                return Err("xValues are only supported on scatter charts".into());
            }
            categories
        };
        if s.get("marker").is_some()
            && !matches!(kind, "line" | "scatter")
            && !(kind == "combo" && s["kind"] == "line")
        {
            return Err("markers require line or scatter series".into());
        }
        if s["axis"] == "secondary" && kind != "combo" {
            return Err("secondary series require a combo chart".into());
        }
        if reference.is_empty() || values.len() != reference.len() {
            return Err(format!(
                "chart series {n} must have as many values as {}, using null for gaps",
                if scatter { "xValues" } else { "categories" }
            ));
        }
        if values
            .iter()
            .chain(reference.iter().filter(|_| scatter))
            .any(|v| !v.is_null() && num_text(v).is_none())
        {
            return Err(format!(
                "chart series {n} must contain finite values or null"
            ));
        }
        if s["pointColors"].as_object().is_some_and(|m| {
            m.keys()
                .any(|k| k.parse::<usize>().map_or(true, |j| j >= values.len()))
        }) {
            return Err(format!(
                "point color index exceeds the length of series {n}"
            ));
        }
        cols.push((name, values.to_vec(), true));
    }
    if cols.len() > MAX_XLSX_COLS || cols.iter().any(|(_, v, _)| v.len() >= MAX_XLSX_ROWS) {
        return Err("chart data exceeds the dimensions of an XLSX worksheet".into());
    }
    Ok(cols)
}
fn cache(values: &[Value], formula: &str, numeric: bool) -> Result<String, String> {
    let key = if numeric { "num" } else { "str" };
    let fmt = if numeric {
        "<c:formatCode>General</c:formatCode>"
    } else {
        ""
    };
    let mut out = format!(
        r#"<c:{key}Ref><c:f>{}</c:f><c:{key}Cache>{fmt}<c:ptCount val="{}"/>"#,
        esc(formula)?,
        values.len()
    );
    for (i, v) in values.iter().enumerate() {
        let text = if numeric {
            num_text(v)
        } else {
            (!v.is_null()).then(|| value_text(v))
        };
        if let Some(t) = text {
            out += &format!(r#"<c:pt idx="{i}"><c:v>{}</c:v></c:pt>"#, esc(&t)?)
        }
    }
    Ok(out + &format!("</c:{key}Cache></c:{key}Ref>"))
}
fn series_xml(
    kind: &str,
    categories: &[Value],
    i: usize,
    s: &Value,
    palette: &[&str],
) -> Result<String, String> {
    let vals = s["values"].as_array().ok_or("missing values")?;
    let last = vals.len() + 1;
    let dollar = '$';
    let name = s
        .get("name")
        .cloned()
        .unwrap_or_else(|| json!(format!("Series {}", i + 1)));
    let color = s["color"].as_str().unwrap_or(palette[i % palette.len()]);
    let scatter = kind == "scatter";
    let col = xlsx_col(if scatter { 2 * i + 1 } else { i + 1 })?;
    let marker = if matches!(kind, "line" | "scatter") && s.get("marker").is_some() {
        marker_xml(&s["marker"])?
    } else {
        String::new()
    };
    let (x, y, xcol, coordinates) = if scatter {
        (
            "xVal",
            "yVal",
            xlsx_col(2 * i)?,
            s["xValues"].as_array().unwrap().as_slice(),
        )
    } else {
        ("cat", "val", "A".to_owned(), categories)
    };
    let formula = |c: &str| format!("Sheet1!{dollar}{c}$2:{dollar}{c}{dollar}{last}");
    let xdata = cache(coordinates, &formula(&xcol), scatter)?;
    let ydata = cache(vals, &formula(&col), true)?;
    let mut points = String::new();
    for (index, v) in vals.iter().enumerate().filter(|(_, v)| !v.is_null()) {
        let color = s["pointColors"][index.to_string()]
            .as_str()
            .or_else(|| matches!(kind, "pie" | "doughnut").then(|| palette[index % palette.len()]));
        if let Some(c) = color {
            points += &format!(
                r#"<c:dPt><c:idx val="{index}"/>{}</c:dPt>"#,
                shape_xml(c, "spPr", true, None)?
            )
        }
        let _ = v;
    }
    let title = cache(&[name], &format!("Sheet1!{dollar}{col}$1"), false)?;
    let shape = shape_xml(color, "spPr", true, s["lineWidth"].as_f64())?;
    Ok(format!(
        r#"<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx>{title}</c:tx>{shape}{marker}{points}<c:{x}>{xdata}</c:{x}><c:{y}>{ydata}</c:{y}></c:ser>"#
    ))
}
fn plot_xml(
    chart: &Value,
    kind: &str,
    secondary: bool,
    series: &[(usize, &Value)],
) -> Result<String, String> {
    let palette = chart["palette"]
        .as_array()
        .map(|a| a.iter().filter_map(Value::as_str).collect::<Vec<_>>())
        .unwrap_or_else(|| ACCENT_COLORS.to_vec());
    if palette.is_empty() {
        return Err("empty chart palette".into());
    }
    let cats = chart["categories"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let data = series
        .iter()
        .map(|(i, s)| series_xml(kind, cats, *i, s, &palette))
        .collect::<Result<String, _>>()?;
    let labels = series[0]
        .1
        .get("labels")
        .or_else(|| chart.get("labels"))
        .filter(|v| !v.is_null())
        .map(labels_xml)
        .transpose()?
        .unwrap_or_default();
    if matches!(kind, "pie" | "doughnut") {
        let hole = if kind == "doughnut" {
            format!(
                r#"<c:holeSize val="{}"/>"#,
                chart["holeSize"].as_i64().unwrap_or(50)
            )
        } else {
            String::new()
        };
        let angle = chart["firstSliceAngle"].as_i64().unwrap_or(0);
        return Ok(format!(
            r#"<c:{kind}Chart><c:varyColors val="1"/>{data}{labels}<c:firstSliceAng val="{angle}"/>{hole}</c:{kind}Chart>"#
        ));
    }
    let (x, y) = if secondary { (3, 4) } else { (1, 2) };
    let grouping = chart["grouping"].as_str().unwrap_or("standard");
    let mut tail = "";
    let head = match kind {
        "bar" => {
            let grouping = if grouping == "standard" {
                "clustered"
            } else {
                grouping
            };
            if matches!(grouping, "stacked" | "percentStacked") {
                tail = r#"<c:overlap val="100"/>"#
            }
            let dir = if chart["direction"] == "horizontal" {
                "bar"
            } else {
                "col"
            };
            format!(
                r#"<c:barDir val="{dir}"/><c:grouping val="{}"/>"#,
                attr(grouping)?
            )
        }
        "scatter" => format!(
            r#"<c:scatterStyle val="{}"/>"#,
            attr(chart["scatterStyle"].as_str().unwrap_or("marker"))?
        ),
        _ => {
            if kind == "line" {
                tail = r#"<c:marker val="1"/>"#
            }
            format!(
                r#"<c:grouping val="{}"/>"#,
                attr(if grouping == "clustered" {
                    "standard"
                } else {
                    grouping
                })?
            )
        }
    };
    Ok(format!(
        r#"<c:{kind}Chart>{head}<c:varyColors val="0"/>{data}{labels}{tail}<c:axId val="{x}"/><c:axId val="{y}"/></c:{kind}Chart>"#
    ))
}
pub fn build_chart_part_xml(chart: &Value, external: Option<&str>) -> Result<String, String> {
    if let Some(original) = chart["originalXml"].as_str().filter(|s| !s.is_empty()) {
        let parsed = parse_chart_part_xml(original, chart["partPath"].as_str().unwrap_or(""))?;
        if parsed.as_ref().is_none_or(|m| {
            ["kind", "categories", "series", "title"]
                .iter()
                .any(|k| chart.get(*k) != m.get(*k))
        }) {
            return Err("modified complex chart must be patched in place".into());
        }
        if external.is_some() {
            return Err("cannot replace workbook relationship on a complex chart".into());
        }
        return Ok(original.to_owned());
    }
    chart_data_columns(chart)?;
    let kind = chart["kind"].as_str().unwrap_or("line");
    let mut plots = IndexMap::<(&str, bool), Vec<(usize, &Value)>>::new();
    for (i, s) in chart["series"].as_array().unwrap().iter().enumerate() {
        let k = if kind == "combo" {
            s["kind"].as_str().unwrap()
        } else {
            kind
        };
        plots
            .entry((k, s["axis"] == "secondary"))
            .or_default()
            .push((i, s));
    }
    let mut plot = String::new();
    for secondary in [false, true] {
        for ((k, second), series) in &plots {
            if *second == secondary {
                plot += &plot_xml(chart, k, *second, series)?
            }
        }
    }
    if !matches!(kind, "pie" | "doughnut") {
        let (x, y) = if chart["direction"] == "horizontal" {
            ("l", "b")
        } else {
            ("b", "l")
        };
        let a = &chart["axes"];
        plot += &axis_xml(1, 2, kind == "scatter", x, &a["x"], false, false)?;
        plot += &axis_xml(2, 1, true, y, &a["y"], false, false)?;
        if plots.keys().any(|(_, b)| *b) {
            plot += &axis_xml(3, 4, false, "t", &Value::Null, false, true)?;
            plot += &axis_xml(4, 3, true, "r", &a["secondaryY"], true, false)?;
        }
    }
    let title = if let Some(t) = chart["title"].as_str().filter(|s| !s.is_empty()) {
        title_xml(t)? + r#"<c:autoTitleDeleted val="0"/>"#
    } else {
        r#"<c:autoTitleDeleted val="1"/>"#.into()
    };
    let legend = legend_xml(&chart["legend"])?;
    let blanks = attr(chart["blanks"].as_str().unwrap_or("gap"))?;
    let workbook = if let Some(id) = external.filter(|s| !s.is_empty()) {
        format!(
            r#"<c:externalData r:id="{}"><c:autoUpdate val="0"/></c:externalData>"#,
            attr(id)?
        )
    } else {
        String::new()
    };
    Ok(format!(
        r#"{XML_DECL}<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><c:chart>{title}<c:plotArea><c:layout/>{plot}</c:plotArea>{legend}<c:plotVisOnly val="1"/><c:dispBlanksAs val="{blanks}"/></c:chart>{workbook}</c:chartSpace>"#
    ))
}
pub fn build_chart_workbook_xlsx(
    categories: &[Value],
    series: &[Value],
    kind: &str,
) -> Result<String, String> {
    let cols = chart_data_columns(&json!({"kind":kind,"categories":categories,"series":series}))?;
    let rows = cols
        .iter()
        .map(|(_, a, _)| a.len())
        .max()
        .unwrap_or_default();
    let mut strings = IndexMap::<String, usize>::new();
    let mut si = |s: String| {
        let i = strings.len();
        *strings.entry(s).or_insert(i)
    };
    let mut header = String::new();
    for (j, (name, _, _)) in cols.iter().enumerate() {
        header += &format!(
            r#"<c r="{}1" t="s"><v>{}</v></c>"#,
            xlsx_col(j)?,
            si(name.clone())
        )
    }
    let mut data = String::new();
    for i in 0..rows {
        let r = i + 2;
        data += &format!(r#"<row r="{r}">"#);
        for (j, (_, values, numeric)) in cols.iter().enumerate() {
            let Some(v) = values.get(i).filter(|v| !v.is_null()) else {
                continue;
            };
            let col = xlsx_col(j)?;
            if *numeric {
                data += &format!(
                    r#"<c r="{col}{r}"><v>{}</v></c>"#,
                    num_text(v).ok_or("invalid numeric chart value")?
                )
            } else {
                data += &format!(r#"<c r="{col}{r}" t="s"><v>{}</v></c>"#, si(value_text(v)))
            }
        }
        data += "</row>";
    }
    let sheet = format!(
        r#"<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1">{header}</row>{data}</sheetData></worksheet>"#
    );
    let count = strings.len();
    let mut sst = format!(
        r#"<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{count}" uniqueCount="{count}">"#
    );
    for text in strings.keys() {
        sst += &format!("<si><t>{}</t></si>", esc(text)?)
    }
    sst += "</sst>";
    let parts = [
        ("[Content_Types].xml", XLSX_CT),
        ("_rels/.rels", XLSX_TOP_RELS),
        ("xl/workbook.xml", XLSX_WB),
        ("xl/_rels/workbook.xml.rels", XLSX_WB_RELS),
        ("xl/worksheets/sheet1.xml", &sheet),
        ("xl/sharedStrings.xml", &sst),
    ]
    .into_iter()
    .map(|(path, text)| (path.to_string(), format!("{XML_DECL}{text}").into_bytes()))
    .collect();
    Ok(STANDARD.encode(super::super::office_json::write_parts(
        &parts,
        &Default::default(),
        true,
    )?))
}
pub(super) type Edits = Vec<(usize, usize, String)>;
fn inner_end(xml: &str, n: &XNode) -> usize {
    n.raw(xml).rfind("</").map_or(n.open_end, |i| n.start + i)
}
fn text_edit(xml: &str, n: &XNode, text: &str, edits: &mut Edits) -> Result<(), String> {
    let x = esc(text)?;
    if n.open_end == n.end {
        let open = n.raw(xml).trim_end_matches("/>");
        edits.push((n.start, n.end, format!("{open}>{x}</{}>", n.name)));
    } else {
        edits.push((n.open_end, inner_end(xml, n), x))
    }
    Ok(())
}
fn cache_edit(
    container: &XNode,
    values: &[Value],
    numeric: bool,
    edits: &mut Edits,
) -> Result<(), String> {
    let c = ["c:numCache", "c:strCache", "c:numLit", "c:strLit"]
        .iter()
        .filter_map(|tag| container.deep(tag))
        .min_by_key(|n| n.start)
        .filter(|n| n.end > n.open_end)
        .ok_or("chart cache is missing or empty")?;
    let mut points = format!(r#"<c:ptCount val="{}"/>"#, values.len());
    for (i, v) in values.iter().enumerate() {
        if let Some(text) = if numeric {
            num_text(v)
        } else {
            (!v.is_null()).then(|| value_text(v))
        } {
            points += &format!(r#"<c:pt idx="{i}"><c:v>{}</c:v></c:pt>"#, esc(&text)?)
        }
    }
    if !numeric
        && matches!(c.name.as_str(), "c:numCache" | "c:numLit")
        && values.iter().any(Value::is_string)
    {
        if c.name == "c:numCache" {
            let reference = container
                .child("c:numRef")
                .ok_or("missing numeric category reference")?;
            edits.push((
                reference.start + 1,
                reference.start + 1 + "c:numRef".len(),
                "c:strRef".into(),
            ));
            edits.push((
                reference.end - "c:numRef>".len(),
                reference.end - 1,
                "c:strRef".into(),
            ));
        }
        let kind = if c.name == "c:numCache" {
            "strCache"
        } else {
            "strLit"
        };
        edits.push((c.start, c.end, format!("<c:{kind}>{points}</c:{kind}>")));
        return Ok(());
    }
    let mut position = None;
    for n in c
        .tags()
        .filter(|n| matches!(n.name.as_str(), "c:pt" | "c:ptCount"))
    {
        position.get_or_insert(n.start);
        edits.push((n.start, n.end, String::new()));
    }
    let at = position.unwrap_or(c.open_end);
    edits.push((at, at, points));
    Ok(())
}
pub(super) fn apply_edits(xml: &str, mut edits: Edits) -> Result<String, String> {
    edits.sort_by_key(|(a, b, _)| std::cmp::Reverse((*a, *b)));
    let mut x = xml.to_owned();
    let mut end = x.len();
    for (a, b, text) in edits {
        if a > b || b > end || !x.is_char_boundary(a) || !x.is_char_boundary(b) {
            return Err("overlapping chart edits".into());
        }
        x.replace_range(a..b, &text);
        end = a;
    }
    Ok(x)
}
pub fn patch_chart_part_xml(xml: &str, patch: &Value) -> Result<String, String> {
    let n = root(xml).map_err(|_| "malformed chart XML")?;
    let mut edits = vec![];
    if !patch["title"].is_null() {
        let chart = if n.name == "c:chart" {
            &n
        } else {
            n.deep("c:chart").ok_or("chart has no chart element")?
        };
        let text = value_text(&patch["title"]);
        let inner=format!("<c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{}</a:t></a:r></a:p></c:rich></c:tx><c:layout/>",esc(&text)?);
        let ns = r#"xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main""#;
        if let Some(title) = chart.child("c:title") {
            let texts = title.all("a:t");
            if texts.is_empty() {
                if title.end == title.open_end {
                    let mut open = title.raw(xml).trim_end_matches("/>").to_owned();
                    if !open.contains("xmlns:a=") {
                        open.push(' ');
                        open += ns;
                    }
                    edits.push((title.start, title.end, format!("{open}>{inner}</c:title>")));
                } else {
                    let tx = title.child("c:tx");
                    edits.push((
                        tx.map_or(title.open_end, |n| n.start),
                        tx.map_or(title.open_end, |n| n.end),
                        inner
                            .replacen("<c:tx>", &format!("<c:tx {ns}>"), 1)
                            .replace("<c:layout/>", ""),
                    ));
                }
            } else {
                for (i, t) in texts.iter().enumerate() {
                    text_edit(xml, t, if i == 0 { &text } else { "" }, &mut edits)?
                }
            }
        } else if chart.end == chart.open_end {
            return Err("chart element is empty".into());
        } else {
            edits.push((
                chart.open_end,
                chart.open_end,
                format!("<c:title {ns}>{inner}</c:title>"),
            ));
        }
    }
    let series = n
        .all("c:ser")
        .into_iter()
        .filter(|n| n.end > n.open_end)
        .collect::<Vec<_>>();
    let changes = patch["series"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    if changes.len() > series.len() {
        return Err("too many series patches".into());
    }
    let formula = regex::Regex::new(r"^(.+!\$[A-Z]+\$)([1-9]\d*)(:\$[A-Z]+\$)([1-9]\d*)$").unwrap();
    for (i, s) in series.iter().enumerate() {
        let sp = changes.get(i).unwrap_or(&Value::Null);
        if !sp["name"].is_null() {
            let tag = s
                .deep("c:tx")
                .and_then(|tx| tx.deep("c:v"))
                .ok_or("series has no name cache")?;
            text_edit(xml, tag, &value_text(&sp["name"]), &mut edits)?;
        }
        for (field, tags, v, num) in [
            ("values", &["c:val", "c:yVal"][..], &sp["values"], true),
            ("categories", &["c:cat"][..], &patch["categories"], false),
            ("xValues", &["c:xVal"][..], &sp["xValues"], true),
        ] {
            if v.is_null() {
                continue;
            }
            let values = v.as_array().ok_or("chart values must be an array")?;
            let container = s
                .tags()
                .find(|t| tags.contains(&t.name.as_str()))
                .ok_or_else(|| format!("series has no {field} cache"))?;
            cache_edit(container, values, num, &mut edits)?;
            if patch["resizeReferences"] == true
                && values.len() != cache_points(Some(container)).len()
            {
                if let Some(f) = container.deep("c:f") {
                    let end = inner_end(xml, f);
                    let raw = &xml[f.open_end..end];
                    let groups = formula
                        .captures(raw)
                        .ok_or("cannot resize a nonstandard chart reference")?;
                    let first = groups[2].parse::<usize>().map_err(|e| e.to_string())?;
                    let last = first
                        .checked_add(values.len())
                        .ok_or("chart row overflow")?
                        - 1;
                    edits.push((
                        f.open_end,
                        end,
                        format!("{}{}{}{last}", &groups[1], &groups[2], &groups[3]),
                    ));
                }
            }
        }
    }
    apply_edits(xml, edits)
}
