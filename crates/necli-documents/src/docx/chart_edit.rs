//! Surgical edits to an existing DrawingML chart, its anchors, and its XLSX.
//! References are followed from the chart, never inferred from chart order.
use super::super::{
    office_json::{read_parts, write_parts, Parts},
    pptx::archive::{rels_path_for, resolve_target},
};
use super::{
    chart::{
        apply_edits, build_chart_part_xml, chart_data_columns, parse_chart_part_xml,
        patch_chart_part_xml, Edits, CHART_WORKBOOK_REL_TYPE, MAX_XLSX_COLS, MAX_XLSX_ROWS,
    },
    xml_utils::{escape_xml_attr as attr, escape_xml_text as esc, root, XNode, EMU_PER_PX},
};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::BTreeMap;
fn merge(target: &mut Value, settings: &Value) {
    if target.is_object() && settings.is_object() {
        for (k, v) in settings.as_object().unwrap() {
            merge(&mut target[k], v)
        }
    } else {
        *target = settings.clone()
    }
}
fn sorted_series(root: &XNode) -> Vec<&XNode> {
    let mut series = root.all("c:ser");
    let idx = |n: &&XNode| {
        n.child("c:idx")
            .and_then(|n| n.num("val"))
            .filter(|i| *i >= 0)
    };
    if series.iter().all(|node| idx(node).is_some()) {
        series.sort_by_key(idx)
    }
    series
}
fn end(xml: &str, n: &XNode) -> usize {
    n.start + n.raw(xml).rfind("</").unwrap_or(n.open_end - n.start)
}
fn child_edit(
    xml: &str,
    n: &XNode,
    tag: &str,
    new: Option<&XNode>,
    template: &str,
    before: &[&str],
    edits: &mut Edits,
) {
    let replacement = new.map(|x| x.raw(template)).unwrap_or("");
    if let Some(old) = n.child(tag) {
        edits.push((old.start, old.end, replacement.into()))
    } else if new.is_some() {
        if n.open_end == n.end {
            let open = n.raw(xml).trim_end_matches("/>");
            edits.push((n.start, n.end, format!("{open}>{replacement}</{}>", n.name)));
            return;
        }
        let pos = n
            .tags()
            .find(|c| before.contains(&c.name.as_str()))
            .map(|c| c.start)
            .unwrap_or_else(|| end(xml, n));
        edits.push((pos, pos, replacement.into()))
    }
}
fn replace_attribute(text: &str, key: &str, new_value: &str) -> String {
    let re = Regex::new(&format!(
        r#"\s{}\s*=\s*(?:"[^"]*"|'[^']*')"#,
        regex::escape(key)
    ))
    .unwrap();
    let prop = format!(r#" {key}="{new_value}""#);
    if re.is_match(text) {
        re.replace(text, regex::NoExpand(&prop)).into_owned()
    } else {
        let mut s = text.to_owned();
        let i = s.find('>').unwrap_or(s.len());
        let at = if s[..i].ends_with('/') { i - 1 } else { i };
        s.insert_str(at, &prop);
        s
    }
}
pub fn patch_chart_drawing(xml: &str, changes: &Value) -> Result<String, String> {
    let n = root(xml)?;
    let mut edits = vec![];
    if let Some(extent) = n.deep("wp:extent") {
        let mut x = extent.raw(xml).to_owned();
        for (key, prop) in [("widthPx", "cx"), ("heightPx", "cy")] {
            if let Some(size) = changes.get(key) {
                let emu = size.as_f64().ok_or("invalid drawing size")? * EMU_PER_PX as f64;
                if !emu.is_finite() || emu <= 0. {
                    return Err("chart widthPx/heightPx must be finite positive numbers".into());
                }
                x = replace_attribute(
                    &x,
                    prop,
                    &format!("{}", (emu.round_ties_even() as i64).max(1)),
                )
            }
        }
        edits.push((extent.start, extent.end, x))
    }
    if let Some(align) = changes["align"].as_str() {
        let tag = format!(r#"<w:jc w:val="{}"/>"#, attr(align)?);
        let fragment = root(&tag)?;
        if let Some(pr) = n.child("w:pPr") {
            child_edit(
                xml,
                pr,
                "w:jc",
                Some(&fragment),
                &tag,
                &[
                    "w:textDirection",
                    "w:textAlignment",
                    "w:textboxTightWrap",
                    "w:outlineLvl",
                    "w:divId",
                    "w:cnfStyle",
                    "w:rPr",
                    "w:sectPr",
                    "w:pPrChange",
                ],
                &mut edits,
            )
        } else {
            edits.push((n.open_end, n.open_end, format!("<w:pPr>{tag}</w:pPr>")))
        }
    }
    apply_edits(xml, edits)
}
fn patch_style(
    xml: &str,
    template: &str,
    changes: &Value,
    settings: &[Value],
) -> Result<String, String> {
    let (dom, source) = (root(xml)?, root(template)?);
    let chart = dom.deep("c:chart").ok_or("missing chart")?;
    let fresh = source.deep("c:chart").ok_or("missing template chart")?;
    let mut edits = vec![];
    for (key, tag, before) in [
        (
            "legend",
            "c:legend",
            &[
                "c:plotVisOnly",
                "c:dispBlanksAs",
                "c:showDLblsOverMax",
                "c:extLst",
            ][..],
        ),
        (
            "blanks",
            "c:dispBlanksAs",
            &["c:showDLblsOverMax", "c:extLst"][..],
        ),
        (
            "title",
            "c:autoTitleDeleted",
            &[
                "c:view3D",
                "c:floor",
                "c:sideWall",
                "c:backWall",
                "c:plotArea",
            ][..],
        ),
    ] {
        if changes.get(key).is_none() {
            continue;
        }
        let new = fresh.child(tag);
        if key == "legend" {
            if let (Some(old), Some(new)) = (chart.child(tag), new) {
                for (prop, sub, later) in [
                    (
                        "position",
                        "c:legendPos",
                        &[
                            "c:legendEntry",
                            "c:layout",
                            "c:overlay",
                            "c:spPr",
                            "c:txPr",
                            "c:extLst",
                        ][..],
                    ),
                    (
                        "overlay",
                        "c:overlay",
                        &["c:spPr", "c:txPr", "c:extLst"][..],
                    ),
                ] {
                    if changes[key].is_boolean() || changes[key].get(prop).is_some() {
                        child_edit(xml, old, sub, new.child(sub), template, later, &mut edits)
                    }
                }
                continue;
            }
        }
        child_edit(xml, chart, tag, new, template, before, &mut edits)
    }
    if changes["title"] == "" {
        child_edit(xml, chart, "c:title", None, template, &[], &mut edits)
    }
    let plot = chart.child("c:plotArea").ok_or("missing plot area")?;
    let new_plot = fresh.child("c:plotArea").ok_or("missing new plot area")?;
    let groups = plot
        .tags()
        .filter(|t| t.name.ends_with("Chart"))
        .collect::<Vec<_>>();
    let new_groups = new_plot
        .tags()
        .filter(|t| t.name.ends_with("Chart"))
        .collect::<Vec<_>>();
    if changes.get("labels").is_some() {
        if groups.len() != new_groups.len() {
            return Err("chart has unsupported groups".into());
        }
        for (&old, &new) in groups.iter().zip(&new_groups) {
            let label = new.child("c:dLbls");
            if let (Some(prev), Some(fresh)) = (old.child("c:dLbls"), label) {
                for (key, tag) in [
                    ("numberFormat", "c:numFmt"),
                    ("position", "c:dLblPos"),
                    ("value", "c:showVal"),
                    ("category", "c:showCatName"),
                    ("series", "c:showSerName"),
                    ("percent", "c:showPercent"),
                ] {
                    if changes["labels"].get(key).is_some() {
                        let mut later = fresh
                            .tags()
                            .skip_while(|n| n.name != tag)
                            .skip(1)
                            .map(|n| n.name.as_str())
                            .collect::<Vec<_>>();
                        later.extend([
                            "c:separator",
                            "c:showLeaderLines",
                            "c:leaderLines",
                            "c:extLst",
                        ]);
                        child_edit(
                            xml,
                            prev,
                            tag,
                            fresh.child(tag),
                            template,
                            &later,
                            &mut edits,
                        )
                    }
                }
            } else {
                child_edit(
                    xml,
                    old,
                    "c:dLbls",
                    label,
                    template,
                    &[
                        "c:gapWidth",
                        "c:overlap",
                        "c:dropLines",
                        "c:hiLowLines",
                        "c:upDownBars",
                        "c:marker",
                        "c:smooth",
                        "c:axId",
                        "c:firstSliceAng",
                        "c:holeSize",
                        "c:extLst",
                    ],
                    &mut edits,
                )
            }
        }
    }
    if let Some(axes) = changes["axes"].as_object() {
        let ids = groups
            .first()
            .into_iter()
            .flat_map(|n| n.named("c:axId"))
            .filter_map(|n| n.attr("val"))
            .collect::<Vec<_>>();
        let axes_old = plot
            .tags()
            .filter(|n| matches!(n.name.as_str(), "c:catAx" | "c:dateAx" | "c:valAx"))
            .collect::<Vec<_>>();
        let axes_new = new_plot
            .tags()
            .filter(|n| matches!(n.name.as_str(), "c:catAx" | "c:valAx"))
            .collect::<Vec<_>>();
        for (key, props) in axes {
            let i = match key.as_str() {
                "x" => 0,
                "y" => 1,
                "secondaryY" => 3,
                _ => return Err(format!("chart has no {key} axis")),
            };
            let find = axes_old.iter().find(|a| {
                let id = a
                    .child("c:axId")
                    .and_then(|n| n.attr("val"))
                    .unwrap_or_default();
                if i == 3 {
                    a.name == "c:valAx" && !ids.contains(&id)
                } else {
                    ids.get(i) == Some(&id)
                }
            });
            let (Some(&axis), Some(&source)) = (find, axes_new.get(i)) else {
                return Err(format!("chart has no {key} axis"));
            };
            let order = [
                "c:axId",
                "c:scaling",
                "c:delete",
                "c:axPos",
                "c:majorGridlines",
                "c:minorGridlines",
                "c:title",
                "c:numFmt",
                "c:majorTickMark",
                "c:minorTickMark",
                "c:tickLblPos",
                "c:spPr",
                "c:txPr",
                "c:crossAx",
                "c:crosses",
                "c:crossesAt",
                "c:crossBetween",
                "c:majorUnit",
                "c:minorUnit",
                "c:dispUnits",
                "c:extLst",
            ];
            for (key, tag) in [
                ("gridlines", "c:majorGridlines"),
                ("title", "c:title"),
                ("numberFormat", "c:numFmt"),
                ("majorUnit", "c:majorUnit"),
            ] {
                if props.get(key).is_some() {
                    let p = order.iter().position(|k| *k == tag).unwrap();
                    child_edit(
                        xml,
                        axis,
                        tag,
                        source.child(tag),
                        template,
                        &order[p + 1..],
                        &mut edits,
                    )
                }
            }
            for (key, tag, later) in [
                ("max", "c:max", &["c:min", "c:extLst"][..]),
                ("min", "c:min", &["c:extLst"][..]),
            ] {
                if props.get(key).is_some() {
                    child_edit(
                        xml,
                        axis.child("c:scaling").ok_or("axis has no scaling")?,
                        tag,
                        source.child("c:scaling").and_then(|n| n.child(tag)),
                        template,
                        later,
                        &mut edits,
                    )
                }
            }
        }
    }
    for ((old, new), item) in sorted_series(&dom)
        .into_iter()
        .zip(sorted_series(&source))
        .zip(settings)
    {
        if item.get("color").is_some() || item.get("lineWidth").is_some() {
            let shape = new.child("c:spPr");
            let after = [
                "a:effectLst",
                "a:effectDag",
                "a:scene3d",
                "a:sp3d",
                "a:extLst",
            ];
            if let (Some(prev), Some(shape)) = (old.child("c:spPr"), shape) {
                if item.get("color").is_some() {
                    for fill in [
                        "a:noFill",
                        "a:gradFill",
                        "a:blipFill",
                        "a:pattFill",
                        "a:grpFill",
                    ] {
                        child_edit(xml, prev, fill, None, template, &[], &mut edits)
                    }
                    child_edit(
                        xml,
                        prev,
                        "a:solidFill",
                        shape.child("a:solidFill"),
                        template,
                        &[
                            "a:ln",
                            "a:effectLst",
                            "a:effectDag",
                            "a:scene3d",
                            "a:sp3d",
                            "a:extLst",
                        ],
                        &mut edits,
                    );
                }
                if let (Some(line), Some(newline)) = (prev.child("a:ln"), shape.child("a:ln")) {
                    if item.get("lineWidth").is_some() {
                        let open = replace_attribute(
                            &xml[line.start..line.open_end],
                            "w",
                            newline.attr("w").unwrap_or_default(),
                        );
                        edits.push((line.start, line.open_end, open));
                    }
                    if item.get("color").is_some() {
                        for fill in ["a:noFill", "a:gradFill", "a:pattFill"] {
                            child_edit(xml, line, fill, None, template, &[], &mut edits)
                        }
                        let later = line.tags().map(|n| n.name.as_str()).collect::<Vec<_>>();
                        child_edit(
                            xml,
                            line,
                            "a:solidFill",
                            newline.child("a:solidFill"),
                            template,
                            &later,
                            &mut edits,
                        )
                    }
                } else {
                    child_edit(
                        xml,
                        prev,
                        "a:ln",
                        shape.child("a:ln"),
                        template,
                        &after,
                        &mut edits,
                    )
                }
            } else {
                child_edit(
                    xml,
                    old,
                    "c:spPr",
                    shape,
                    template,
                    &[
                        "c:invertIfNegative",
                        "c:marker",
                        "c:dPt",
                        "c:dLbls",
                        "c:trendline",
                        "c:errBars",
                        "c:cat",
                        "c:val",
                        "c:xVal",
                        "c:yVal",
                    ],
                    &mut edits,
                )
            }
        }
        if item.get("marker").is_some() {
            let marker = new
                .child("c:marker")
                .ok_or("markers require line or scatter series")?;
            child_edit(
                xml,
                old,
                "c:marker",
                Some(marker),
                template,
                &[
                    "c:dPt",
                    "c:dLbls",
                    "c:trendline",
                    "c:errBars",
                    "c:cat",
                    "c:val",
                    "c:xVal",
                    "c:yVal",
                ],
                &mut edits,
            )
        }
        if let Some(colors) = item["pointColors"].as_object() {
            let relevant = |node: &&XNode| {
                node.child("c:idx")
                    .and_then(|n| n.attr("val"))
                    .is_some_and(|id| colors.contains_key(id))
            };
            for point in old.named("c:dPt").filter(relevant) {
                edits.push((point.start, point.end, String::new()))
            }
            let at = old
                .tags()
                .find(|n| {
                    matches!(
                        n.name.as_str(),
                        "c:dLbls"
                            | "c:trendline"
                            | "c:errBars"
                            | "c:cat"
                            | "c:val"
                            | "c:xVal"
                            | "c:yVal"
                            | "c:extLst"
                    )
                })
                .map(|n| n.start)
                .unwrap_or_else(|| end(xml, old));
            for point in new.named("c:dPt").filter(relevant) {
                edits.push((at, at, point.raw(template).into()))
            }
        }
    }
    edits.reverse();
    apply_edits(xml, edits)
}
fn part<'a>(parts: &'a Parts, path: &str) -> Result<&'a str, String> {
    std::str::from_utf8(
        parts
            .get(path)
            .ok_or_else(|| format!("missing package part {path}"))?,
    )
    .map_err(|e| e.to_string())
}
fn column_no(col: &str) -> Option<usize> {
    let mut result = 0usize;
    for c in col.bytes() {
        if !c.is_ascii_uppercase() {
            return None;
        }
        result = result
            .checked_mul(26)?
            .checked_add((c - b'A' + 1) as usize)?;
    }
    (result > 0 && result <= MAX_XLSX_COLS).then_some(result)
}
fn cell_xml(old: Option<&XNode>, address: &str, value: &Value) -> Result<String, String> {
    let mut attrs = format!(r#" r="{address}""#);
    if let Some(c) = old {
        for (k, v) in &c.attrs {
            if k != "r" && k != "t" {
                attrs += &format!(r#" {k}="{}""#, attr(v)?);
            }
        }
    }
    if value.is_null() || value.as_str() == Some("") {
        return Ok(if old.is_some_and(|n| n.attr("s").is_some()) {
            format!("<c{attrs}/>")
        } else {
            String::new()
        });
    }
    if let Some(text) = value.as_str() {
        return Ok(format!(
            r#"<c{attrs} t="inlineStr"><is><t xml:space="preserve">{}</t></is></c>"#,
            esc(text)?
        ));
    }
    let number = super::chart::num_text(value).ok_or("invalid worksheet value")?;
    Ok(format!("<c{attrs}><v>{number}</v></c>"))
}
fn previous_value(node: &XNode, strings: &[String]) -> Value {
    let text = node.child("v").map(XNode::text);
    match node.attr("t") {
        Some("s") => text
            .and_then(|s| s.parse::<usize>().ok())
            .and_then(|i| strings.get(i))
            .map(|s| json!(s))
            .unwrap_or_default(),
        Some("inlineStr") => json!(node.deep("t").map(XNode::text)),
        Some("str") => json!(text),
        _ => text
            .and_then(|s| s.parse::<f64>().ok())
            .map(|v| json!(v))
            .unwrap_or_default(),
    }
}
type Writes = BTreeMap<usize, BTreeMap<usize, (String, Value, bool)>>;
fn apply_cells(
    xml: &str,
    sheet: &str,
    writes: Writes,
    shared: &[String],
) -> Result<String, String> {
    let dom = root(xml)?;
    let data = dom
        .child("sheetData")
        .ok_or("worksheet missing sheetData")?;
    let rows = data
        .named("row")
        .filter_map(|n| Some((n.attr("r")?.parse::<usize>().ok()?, n)))
        .collect::<BTreeMap<_, _>>();
    let mut edits = Vec::new();
    // openpyxl rewrites an empty shared string as an empty cell on save.
    // Retain its position and formatting, but do not touch a formula or
    // overlap a cell explicitly targeted by the chart update.
    for (r, row) in &rows {
        for cell in row
            .named("c")
            .filter(|c| c.attr("t") == Some("s") && c.child("f").is_none())
        {
            let Some(address) = cell.attr("r") else {
                continue;
            };
            let Some(col) = column_no(address.trim_end_matches(|ch: char| ch.is_ascii_digit()))
            else {
                continue;
            };
            if !writes
                .get(r)
                .is_some_and(|values| values.contains_key(&col))
                && previous_value(cell, shared).as_str() == Some("")
            {
                edits.push((
                    cell.start,
                    cell.end,
                    cell_xml(Some(cell), address, &Value::Null)?,
                ));
            }
        }
    }
    for (r, columns) in writes {
        let row = rows.get(&r).copied();
        let cells = row
            .into_iter()
            .flat_map(|n| n.named("c"))
            .filter_map(|n| {
                Some((
                    column_no(n.attr("r")?.trim_end_matches(|c: char| c.is_ascii_digit()))?,
                    n,
                ))
            })
            .collect::<BTreeMap<_, _>>();
        let mut buffer = String::new();
        for (column, (coord, value, expands)) in columns {
            let cell = cells.get(&column).copied();
            if let Some(c) = cell.filter(|c| expands || c.child("f").is_some()) {
                let prev = previous_value(c, shared);
                let unchanged = !prev.is_null()
                    && (prev == value || (prev.is_number() && prev.as_f64() == value.as_f64()));
                if c.child("f").is_some() && !expands {
                    if unchanged {
                        continue;
                    }
                    return Err(format!(
                        "chart data edit would overwrite a formula at {sheet}!{coord}"
                    ));
                }
                if c.child("f").is_some() || (!prev.is_null() && !unchanged) {
                    return Err(format!(
                        "chart data edit would overwrite unrelated data at {sheet}!{coord}"
                    ));
                }
            }
            let replacement = cell_xml(cell, &coord, &value)?;
            if let Some(c) = cell {
                edits.push((c.start, c.end, replacement))
            } else if let Some(row) = row.filter(|n| n.end > n.open_end) {
                let at = cells
                    .range(column..)
                    .next()
                    .map(|(_, c)| c.start)
                    .unwrap_or_else(|| end(xml, row));
                edits.push((at, at, replacement));
            } else {
                buffer += &replacement
            }
        }
        if !buffer.is_empty() {
            if let Some(row) = row {
                let open = row.raw(xml).trim_end_matches("/>");
                edits.push((row.start, row.end, format!("{open}>{buffer}</row>")))
            } else {
                let at = rows
                    .range(r..)
                    .next()
                    .map(|(_, row)| row.start)
                    .unwrap_or_else(|| end(xml, data));
                edits.push((at, at, format!(r#"<row r="{r}">{buffer}</row>"#)))
            }
        }
    }
    edits.reverse();
    apply_edits(xml, edits)
}
fn workbook_updates(
    package: &Parts,
    path: &str,
    dom: &XNode,
    patch: &Value,
    settings: &[Value],
) -> Result<(String, Vec<u8>), String> {
    let missing = "chart data edits require an embedded XLSX workbook";
    let external = dom.all("c:externalData");
    if external.len() != 1 {
        return Err(missing.into());
    }
    let reference = external[0].attr("r:id").ok_or(missing)?;
    let rels = root(part(package, &rels_path_for(path)).map_err(|_| missing)?)?;
    let rel = rels
        .tags()
        .find(|n| {
            n.attr("Id") == Some(reference)
                && n.attr("TargetMode") != Some("External")
                && n.attr("Type") == Some(CHART_WORKBOOK_REL_TYPE)
        })
        .ok_or(missing)?;
    let wb = resolve_target(path, rel.attr("Target").ok_or(missing)?);
    if !wb.to_ascii_lowercase().ends_with(".xlsx") {
        return Err(missing.into());
    }
    let (mut parts, options) = read_parts(package.get(&wb).ok_or(missing)?, false)?;
    let workbook = root(part(&parts, "xl/workbook.xml")?)?;
    let rels = root(part(&parts, "xl/_rels/workbook.xml.rels")?)?;
    let shared = if parts.contains_key("xl/sharedStrings.xml") {
        root(part(&parts, "xl/sharedStrings.xml")?)?
            .named("si")
            .map(XNode::text)
            .collect::<Vec<_>>()
    } else {
        vec![]
    };
    let mut writes = BTreeMap::<String, Writes>::new();
    let formula_re = Regex::new(
        r"^(?:'((?:[^']|'')+)'|([^!]+))!\$([A-Z]+)\$([1-9]\d*)(?::\$([A-Z]+)\$([1-9]\d*))?$",
    )
    .unwrap();
    for (series, item) in sorted_series(dom).into_iter().zip(settings) {
        for (key, tags) in [
            ("name", &["c:tx"][..]),
            ("categories", &["c:cat"][..]),
            ("xValues", &["c:xVal"][..]),
            ("values", &["c:val", "c:yVal"][..]),
        ] {
            let Some(value) = (if key == "categories" {
                patch.get(key)
            } else {
                item.get(key)
            }) else {
                continue;
            };
            let source = series
                .tags()
                .find(|n| tags.contains(&n.name.as_str()))
                .ok_or_else(|| format!("chart does not have a supported {key} reference"))?;
            let formula = source
                .deep("c:f")
                .ok_or_else(|| format!("chart {key} data has no workbook reference"))?
                .text();
            let bad = || format!("unsupported chart workbook reference: {formula}");
            let m = formula_re.captures(&formula).ok_or_else(bad)?;
            let sheet = m
                .get(1)
                .or_else(|| m.get(2))
                .ok_or_else(bad)?
                .as_str()
                .replace("''", "'");
            let col = &m[3];
            if m.get(5).is_some_and(|n| n.as_str() != col) {
                return Err(bad());
            }
            let column = column_no(col).ok_or_else(bad)?;
            let start = m[4].parse::<usize>().map_err(|_| bad())?;
            let last = m
                .get(6)
                .map(|n| n.as_str().parse::<usize>())
                .transpose()
                .map_err(|_| bad())?
                .unwrap_or(start);
            let cells = if key == "name" {
                std::slice::from_ref(value)
            } else {
                value
                    .as_array()
                    .ok_or("chart values must be an array")?
                    .as_slice()
            };
            if last < start
                || last > MAX_XLSX_ROWS
                || start.saturating_add(cells.len()) > MAX_XLSX_ROWS + 1
            {
                return Err(bad());
            }
            let sheets = writes.entry(sheet.clone()).or_default();
            for offset in 0..cells.len().max(last - start + 1) {
                let row = start + offset;
                let coord = format!("{col}{row}");
                let new = cells.get(offset).cloned().unwrap_or_default();
                let columns = sheets.entry(row).or_default();
                if columns.get(&column).is_some_and(|(_, v, _)| v != &new) {
                    return Err(format!(
                        "chart data edit would overwrite unrelated data at {sheet}!{coord}"
                    ));
                }
                columns.insert(column, (coord, new, row > last));
            }
        }
    }
    for (sheet, writes) in writes {
        let id = workbook
            .all("sheet")
            .into_iter()
            .find(|s| s.attr("name") == Some(sheet.as_str()))
            .and_then(|s| s.attr("r:id"))
            .ok_or_else(|| format!("chart references unknown sheet {sheet}"))?;
        let target = rels
            .tags()
            .find(|n| {
                n.attr("Id") == Some(id)
                    && n.attr("TargetMode") != Some("External")
                    && n.attr("Type").is_some_and(|s| s.ends_with("/worksheet"))
            })
            .and_then(|n| n.attr("Target"))
            .ok_or_else(|| format!("chart references unknown sheet {sheet}"))?;
        let path = resolve_target("xl/workbook.xml", target);
        let data = apply_cells(part(&parts, &path)?, &sheet, writes, &shared)?;
        parts.insert(path, data.into_bytes());
    }
    Ok((wb, write_parts(&parts, &options, true)?))
}
pub(crate) fn edit_chart_parts(
    package: &Parts,
    path: &str,
    changes: &Value,
) -> Result<(String, Parts), String> {
    let xml = part(package, path)?;
    let dom = root(xml)?;
    let ordered = sorted_series(&dom);
    let requested = changes["series"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    if requested.len() > ordered.len() {
        return Err("too many series patches".into());
    }
    let mut settings = requested.to_vec();
    settings.resize(ordered.len(), json!({}));
    let mut patch = json!({"resizeReferences":true});
    for key in ["title", "categories"] {
        if let Some(v) = changes.get(key) {
            patch[key] = v.clone()
        }
    }
    patch["series"] = Value::Array(
        dom.all("c:ser")
            .into_iter()
            .map(|node| {
                let i = ordered.iter().position(|n| n.start == node.start).unwrap();
                let mut edit = json!({});
                for key in ["name", "values", "xValues"] {
                    if let Some(v) = settings[i].get(key) {
                        edit[key] = v.clone()
                    }
                }
                edit
            })
            .collect(),
    );
    let mut updated = patch_chart_part_xml(xml, &patch)?;
    let data = changes.get("categories").is_some()
        || settings.iter().any(|s| {
            ["name", "values", "xValues"]
                .iter()
                .any(|k| s.get(*k).is_some())
        });
    let format = ["color", "lineWidth", "marker", "pointColors"];
    let series_style = settings
        .iter()
        .any(|s| format.iter().any(|k| s.get(*k).is_some()));
    let style = series_style
        || ["title", "legend", "labels", "axes", "blanks"]
            .iter()
            .any(|k| changes.get(*k).is_some());
    let mut result = Parts::default();
    if data || style {
        let mut model = Value::Object(
            parse_chart_part_xml(&updated, path)?
                .ok_or("chart part does not contain a supported chart")?,
        );
        model.as_object_mut().unwrap().remove("originalXml");
        for key in ["legend", "labels", "axes", "blanks"] {
            if let Some(v) = changes.get(key) {
                merge(&mut model[key], v)
            }
        }
        let combo = model["kind"] == "combo";
        for (s, setting) in model["series"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .zip(&settings)
        {
            if combo && s.get("labels").is_some() && changes.get("labels").is_some() {
                merge(&mut s["labels"], &changes["labels"])
            }
            for key in format {
                if let Some(v) = setting.get(key) {
                    merge(&mut s[key], v)
                }
            }
        }
        if data {
            chart_data_columns(&model)?;
            let (name, payload) = workbook_updates(package, path, &dom, &patch, &settings)?;
            result.insert(name, payload);
        }
        if style {
            if model["kind"] == "other"
                && !series_style
                && changes.get("labels").is_none()
                && changes.get("axes").is_none()
            {
                model["kind"] = json!("line");
                model["series"] = json!([{"values":[0]}]);
                model["categories"] = json!([""]);
                model["axes"] = json!({});
            }
            updated = patch_style(
                &updated,
                &build_chart_part_xml(&model, None)?,
                changes,
                &settings,
            )?;
        }
    }
    Ok((updated, result))
}
