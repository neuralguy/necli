//! Editable native charts. Keep formula references, display caches, and the
//! embedded workbook in sync. Copy shared parts before mutating their data.
use super::super::{
    docx::chart::{build_chart_workbook_xlsx, xlsx_col},
    office_json::{read_parts, write_parts},
};
use super::{
    archive::{relative_target, resolve_target, PackageArchive, Relationship},
    constants::{A_NS, C_NS, R_NS},
    xmlutil::{close_start, local, parse_xml, xml_escape_attr as attr, xml_escape_text as esc},
};
use crate::core::model_mapper::value_text;
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::Value;
pub const CHART_TYPES: [(&str, &str); 6] = [
    ("column", "barChart"),
    ("bar", "barChart"),
    ("line", "lineChart"),
    ("area", "areaChart"),
    ("pie", "pieChart"),
    ("doughnut", "doughnutChart"),
];
pub const CHART_PALETTE: [&str; 6] = ["4472C4", "C65319", "28816B", "7030A0", "C18913", "4F596C"];
const CHART_TYPE: &str = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml";
fn data(categories: &[Value], series: &[Value]) -> Result<Vec<u8>, String> {
    if series
        .iter()
        .any(|s| s["values"].as_array().map(Vec::len) != Some(categories.len()))
    {
        return Err("each chart series must have one value per category".into());
    }
    if series.len() > 16383 || categories.len() > 1048575 {
        return Err("chart data exceeds worksheet dimensions".into());
    }
    if series
        .iter()
        .flat_map(|s| s["values"].as_array().unwrap())
        .any(|v| !v.is_null() && !v.as_f64().is_some_and(f64::is_finite))
    {
        return Err("chart values must be finite numbers or null".into());
    }
    let source = STANDARD
        .decode(build_chart_workbook_xlsx(categories, series, "line")?)
        .map_err(|e| e.to_string())?;
    let (mut parts, options) = read_parts(&source, false)?;
    let book = "xl/workbook.xml";
    let xml = std::str::from_utf8(parts.get(book).ok_or("missing XLSX workbook")?)
        .map_err(|e| e.to_string())?
        .replace("name=\"Sheet1\"", "name=\"Data\"");
    parts.insert(book.into(), xml.into_bytes());
    let sheet = "xl/worksheets/sheet1.xml";
    let mut xml = std::str::from_utf8(parts.get(sheet).ok_or("missing XLSX worksheet")?)
        .map_err(|e| e.to_string())?
        .to_owned();
    if let Some(first) = parse_xml(&xml)?
        .all("c")
        .into_iter()
        .find(|n| n.attr("r") == Some("A1"))
    {
        xml.replace_range(first.start..first.end, "")
    }
    parts.insert(sheet.into(), xml.into_bytes());
    write_parts(&parts, &options, true)
}
fn reference(field: &str, formula: &str, values: &[Value]) -> String {
    let (kind, code) = if field == "val" {
        ("num", "<c:formatCode>General</c:formatCode>")
    } else {
        ("str", "")
    };
    let mut cache = String::new();
    for (i, value) in values.iter().enumerate() {
        if !value.is_null() {
            cache += &format!(
                r#"<c:pt idx="{i}"><c:v>{}</c:v></c:pt>"#,
                esc(&value_text(value))
            )
        }
    }
    format!(
        r#"<c:{field}><c:{kind}Ref><c:f>{formula}</c:f><c:{kind}Cache>{code}<c:ptCount val="{}"/>{cache}</c:{kind}Cache></c:{kind}Ref></c:{field}>"#,
        values.len()
    )
}
fn series_data(index: usize, categories: &[Value], series: &Value) -> Result<[String; 3], String> {
    let col = xlsx_col(index + 1)?;
    let last = categories.len() + 1;
    Ok([
        reference(
            "tx",
            &format!("Data!\u{24}{col}$1"),
            std::slice::from_ref(&series["name"]),
        ),
        reference("cat", &format!("Data!$A$2:$A\u{24}{last}"), categories),
        reference(
            "val",
            &format!("Data!\u{24}{col}$2:\u{24}{col}\u{24}{last}"),
            series["values"].as_array().ok_or("missing values")?,
        ),
    ])
}
fn axes_xml(kind: &str) -> String {
    let (category, value) = if kind == "bar" {
        ("l", "b")
    } else {
        ("b", "l")
    };
    format!(
        r#"<c:catAx><c:axId val="1"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:axPos val="{category}"/><c:tickLblPos val="nextTo"/><c:crossAx val="2"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/></c:catAx><c:valAx><c:axId val="2"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:axPos val="{value}"/><c:majorGridlines/><c:numFmt formatCode="General" sourceLinked="1"/><c:tickLblPos val="nextTo"/><c:crossAx val="1"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>"#
    )
}
fn write_data(
    archive: &mut PackageArchive,
    path: &str,
    mut xml: String,
    data: Vec<u8>,
) -> Result<(), String> {
    let node = parse_xml(&xml)?;
    let source = node.child("c:externalData");
    let mut rels = archive.read_rels(path)?;
    let relation = source
        .and_then(|n| n.attr("r:id"))
        .and_then(|id| rels.get(id))
        .cloned();
    let mut book = relation
        .as_ref()
        .filter(|r| !r.external() && r.r#type.ends_with("/package"))
        .map(|r| resolve_target(path, &r.target));
    if let Some(target) = book.as_ref() {
        for other in archive.entries.keys().filter(|s| {
            s.as_str() != path && s.starts_with("ppt/charts/") && !s.contains("/_rels/")
        }) {
            if archive.related_part(other, "package")?.as_ref() == Some(target) {
                book = None;
                break;
            }
        }
    }
    let book = if let Some(book) = book.filter(|s| s.to_lowercase().ends_with(".xlsx")) {
        book
    } else {
        let book = archive.next_part("ppt/embeddings/Workbook", "xlsx");
        archive.set_content_type(
            &book,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )?;
        book
    };
    let rel = if let Some(old) = relation {
        let rel = Relationship {
            id: old.id.clone(),
            r#type: format!("{R_NS}/package"),
            target: relative_target(path, &book),
            target_mode: None,
        };
        if rel != old {
            rels.insert(old.id, rel.clone());
            archive.write_rels(path, &rels)
        }
        rel
    } else {
        archive.relate(path, "package", &book, false)?
    };
    if let Some(existing) = source {
        if existing.attr("r:id") != Some(rel.id.as_str()) {
            let open = &xml[existing.start..existing.open_end];
            let updated = super::engine::attributes(open, &[("r:id", Some(&rel.id))]);
            xml.replace_range(existing.start..existing.open_end, &updated);
        }
    } else {
        let at = node
            .tags()
            .find(|n| matches!(local(&n.name), "printSettings" | "userShapes" | "extLst"))
            .map(|n| n.start)
            .unwrap_or_else(|| close_start(&xml, &node));
        xml.insert_str(at,&format!(r#"<c:externalData xmlns:c="{C_NS}" xmlns:r="{R_NS}" r:id="{}"><c:autoUpdate val="0"/></c:externalData>"#,attr(&rel.id)));
    }
    archive.entries.insert(book, data);
    archive.write_text(path, xml);
    Ok(())
}
fn series_style(
    kind: &str,
    index: usize,
    count: usize,
    series: &Value,
    point_colors: &[Value],
) -> String {
    let color = attr(
        series["color"]
            .as_str()
            .unwrap_or(CHART_PALETTE[index % 6])
            .trim_start_matches('#'),
    );
    let paint = format!(r#"<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>"#);
    match kind{
        "line"=>format!(r#"<c:spPr><a:ln w="38100">{paint}</a:ln></c:spPr><c:marker><c:symbol val="none"/></c:marker>"#),
        "column"|"bar"|"area"=>format!("<c:spPr>{paint}</c:spPr>"),
        _=>(0..count).map(|i|{
            let c=attr(point_colors.get(i).and_then(Value::as_str).unwrap_or(CHART_PALETTE[i%6]).trim_start_matches('#'));
            format!(r#"<c:dPt><c:idx val="{i}"/><c:spPr><a:solidFill><a:srgbClr val="{c}"/></a:solidFill></c:spPr></c:dPt>"#)
        }).collect()
    }
}
pub fn create_chart(archive: &mut PackageArchive, spec: &Value) -> Result<String, String> {
    let kind = spec["kind"].as_str().ok_or("missing kind")?;
    let categories = spec["categories"].as_array().ok_or("missing categories")?;
    let series = spec["series"].as_array().ok_or("missing series")?;
    let chart_tag = CHART_TYPES
        .iter()
        .find(|(k, _)| *k == kind)
        .map(|(_, v)| *v)
        .ok_or_else(|| format!("unsupported chart kind: {kind}"))?;
    let circular = matches!(kind, "pie" | "doughnut");
    if circular && series.len() != 1 {
        return Err(format!("{kind} charts require exactly one series"));
    }
    let colors = spec["point_colors"].as_array();
    if colors.is_some_and(|v| !circular || v.len() != categories.len()) {
        return Err("point_colors requires one color per pie or doughnut category".into());
    }
    let data = data(categories, series)?;
    let title=spec["title"].as_str().map(|s|format!(r#"<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>"#,esc(s))).unwrap_or_default();
    let options = match kind {
        "column" => r#"<c:barDir val="col"/><c:grouping val="clustered"/>"#,
        "bar" => r#"<c:barDir val="bar"/><c:grouping val="clustered"/>"#,
        "area" | "line" => r#"<c:grouping val="standard"/>"#,
        _ => r#"<c:varyColors val="1"/>"#,
    };
    let axes = if circular {
        String::new()
    } else {
        axes_xml(kind)
    };
    let after = match kind {
        "line" => r#"<c:marker val="0"/><c:smooth val="0"/><c:axId val="1"/><c:axId val="2"/>"#,
        "doughnut" => r#"<c:holeSize val="50"/>"#,
        "pie" => "",
        _ => r#"<c:axId val="1"/><c:axId val="2"/>"#,
    };
    let mut series_xml = String::new();
    for (i, item) in series.iter().enumerate() {
        let [name, labels, numbers] = series_data(i, categories, item)?;
        let style = series_style(
            kind,
            i,
            categories.len(),
            item,
            colors.map(Vec::as_slice).unwrap_or_default(),
        );
        let smooth = if kind == "line" {
            r#"<c:smooth val="0"/>"#
        } else {
            ""
        };
        series_xml += &format!(
            r#"<c:ser><c:idx val="{i}"/><c:order val="{i}"/>{name}{style}{labels}{numbers}{smooth}</c:ser>"#
        );
    }
    let labels = if spec["data_labels"] == true {
        r#"<c:dLbls><c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>"#
    } else {
        ""
    };
    let legend = if spec["legend"] == false {
        ""
    } else {
        r#"<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>"#
    };
    let xml = format!(
        r#"<c:chartSpace xmlns:a="{A_NS}" xmlns:c="{C_NS}" xmlns:r="{R_NS}"><c:chart>{title}<c:plotArea><c:layout/><c:{chart_tag}>{options}{series_xml}{labels}{after}</c:{chart_tag}>{axes}</c:plotArea>{legend}<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart></c:chartSpace>"#
    );
    let path = archive.next_part("ppt/charts/chart", "xml");
    archive.set_content_type(&path, CHART_TYPE)?;
    write_data(archive, &path, xml, data)?;
    Ok(path)
}
pub fn update_chart(
    archive: &mut PackageArchive,
    slide_path: &str,
    rel_id: &str,
    categories: &[Value],
    series: &[Value],
) -> Result<String, String> {
    let rels = archive.read_rels(slide_path)?;
    let rel = rels
        .get(rel_id)
        .filter(|r| !r.external())
        .ok_or("chart relationship is missing")?;
    let mut path = resolve_target(slide_path, &rel.target);
    let mut xml = archive
        .read_text(&path)?
        .ok_or("chart part is missing")?
        .to_owned();
    let root = parse_xml(&xml)?;
    let charts = root
        .path("c:chart/c:plotArea")
        .into_iter()
        .flat_map(|p| p.tags())
        .filter(|p| local(&p.name).ends_with("Chart"))
        .collect::<Vec<_>>();
    if charts.len() != 1
        || !CHART_TYPES
            .iter()
            .any(|(_, tag)| *tag == local(&charts[0].name))
    {
        return Err(
            "data editing requires a single column, bar, line, area, pie or doughnut chart".into(),
        );
    }
    let chart = charts[0];
    let existing = chart.named("c:ser").collect::<Vec<_>>();
    let mut kind = local(&chart.name).trim_end_matches("Chart");
    if kind == "bar" && chart.child("c:barDir").and_then(|n| n.attr("val")) == Some("col") {
        kind = "column"
    }
    if matches!(kind, "pie" | "doughnut") && series.len() != 1 {
        return Err(format!("{kind} charts require exactly one series"));
    }
    let fields = ["c:tx", "c:cat", "c:val"];
    let known = existing
        .iter()
        .flat_map(|n| n.tags())
        .filter(|n| fields.contains(&n.name.as_str()))
        .map(|n| n.all("c:f").len())
        .sum::<usize>();
    if root.all("c:f").len() != known {
        return Err(
            "chart contains additional workbook formulas that cannot be updated safely".into(),
        );
    }
    let data = data(categories, series)?;
    let mut edits = Vec::new();
    for (index, (item, values)) in existing.iter().zip(series).enumerate() {
        let fragments = series_data(index, categories, values)?;
        for (tag, fragment) in fields.iter().zip(fragments) {
            let prev = item
                .child(tag)
                .ok_or("chart series is missing a name, category or value data source")?;
            let updated = fragment.replacen('>', &format!(" xmlns:c=\"{C_NS}\">"), 1);
            edits.push((prev.start, prev.end, updated))
        }
    }
    if existing.len() < series.len() {
        let at = chart
            .tags()
            .find(|n| {
                matches!(
                    local(&n.name),
                    "dLbls"
                        | "gapWidth"
                        | "overlap"
                        | "serLines"
                        | "dropLines"
                        | "hiLowLines"
                        | "upDownBars"
                        | "marker"
                        | "smooth"
                        | "axId"
                        | "extLst"
                )
            })
            .map(|n| n.start)
            .unwrap_or_else(|| close_start(&xml, chart));
        let mut next = existing
            .iter()
            .flat_map(|s| s.tags())
            .filter(|n| matches!(n.name.as_str(), "c:idx" | "c:order"))
            .filter_map(|n| n.num("val"))
            .max()
            .unwrap_or(-1)
            .saturating_add(1)
            .max(existing.len() as i64);
        let mut buffer = String::new();
        for (i, item) in series.iter().enumerate().skip(existing.len()) {
            let [name, labels, numbers] = series_data(i, categories, item)?;
            let style = series_style(kind, i, categories.len(), item, &[]);
            buffer += &format!(
                r#"<c:ser xmlns:c="{C_NS}" xmlns:a="{A_NS}"><c:idx val="{next}"/><c:order val="{next}"/>{name}{style}{labels}{numbers}</c:ser>"#
            );
            next = next.checked_add(1).ok_or("chart index overflow")?;
        }
        edits.push((at, at, buffer))
    }
    for old in existing.iter().skip(series.len()) {
        edits.push((old.start, old.end, String::new()))
    }
    edits.sort_by_key(|e| std::cmp::Reverse(e.0));
    for (start, end, text) in edits {
        xml.replace_range(start..end, &text)
    }
    let mut shared = false;
    for other in archive.entries.keys().filter(|p| {
        p.as_str() != slide_path
            && p.starts_with("ppt/slides/")
            && !p.contains("/_rels/")
            && p.ends_with(".xml")
    }) {
        if archive
            .read_rels(other)?
            .values()
            .any(|r| !r.external() && resolve_target(other, &r.target) == path)
        {
            shared = true;
            break;
        }
    }
    if shared {
        let copy = archive.next_part("ppt/charts/chart", "xml");
        archive.set_content_type(&copy, CHART_TYPE)?;
        archive.write_rels(&copy, &archive.read_rels(&path)?);
        path = copy;
    }
    let relation = archive.relate(slide_path, "chart", &path, false)?;
    write_data(archive, &path, xml, data)?;
    Ok(relation.id)
}
