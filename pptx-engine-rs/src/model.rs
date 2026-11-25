use crate::archive::{resolve, PptxArchive};
use crate::xml::{self, number, A, P, R};
use roxmltree::Node;
use serde_json::{json, Value};
use std::collections::HashMap;

fn opt_string(node: Option<Node<'_, '_>>, key: &str) -> Value {
    node.and_then(|n| n.attribute(key))
        .map_or(Value::Null, |s| json!(s))
}
fn val(node: Option<Node<'_, '_>>, name: &str) -> Value {
    opt_string(node, name)
}
fn val_int(node: Option<Node<'_, '_>>, name: &str) -> Value {
    node.and_then(|n| n.attribute(name))
        .and_then(|s| s.parse::<i64>().ok())
        .map_or(Value::Null, |v| json!(v))
}
fn color(node: Option<Node<'_, '_>>, theme: &HashMap<String, String>) -> Value {
    let Some(node) = node else {
        return json!("#000000");
    };
    let mut found = "000000".to_owned();
    for child in node.descendants().filter(|n| n.is_element()) {
        if xml::is(child, A, "srgbClr") {
            found = child.attribute("val").unwrap_or("000000").into();
            break;
        } else if xml::is(child, A, "sysClr") {
            found = child
                .attribute("lastClr")
                .or_else(|| child.attribute("val"))
                .unwrap_or("000000")
                .into();
            break;
        } else if xml::is(child, A, "schemeClr") {
            found = theme
                .get(child.attribute("val").unwrap_or(""))
                .cloned()
                .unwrap_or("000000".into());
            break;
        } else if xml::is(child, A, "prstClr") {
            found = child.attribute("val").unwrap_or("000000").into();
            break;
        }
    }
    let mut alpha = 1.0f64;
    for n in node
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().namespace() == Some(A))
    {
        let modifier = n
            .attribute("val")
            .and_then(|v| v.parse::<f64>().ok())
            .unwrap_or(100000.0)
            / 100000.0;
        match n.tag_name().name() {
            "alpha" => alpha = modifier,
            "alphaMod" => alpha *= modifier,
            "alphaOff" => alpha += modifier,
            _ => {}
        }
    }
    let opaque = found.trim_start_matches('#').to_ascii_uppercase();
    let suffix = if alpha < 1.0 {
        format!("{:02X}", (alpha.clamp(0.0, 1.0) * 255.0).round() as u8)
    } else {
        String::new()
    };
    json!(format!("#{opaque}{suffix}"))
}
fn fill(node: Option<Node<'_, '_>>, theme: &HashMap<String, String>) -> Value {
    let Some(n) = node else { return Value::Null };
    if xml::child(n, A, "noFill").is_some() {
        return json!({"type":"none"});
    }
    if let Some(s) = xml::child(n, A, "solidFill") {
        return json!({"type":"solid","color":color(Some(s),theme)});
    }
    if let Some(gradient) = xml::child(n, A, "gradFill") {
        let stops=gradient.descendants().filter(|n|xml::is(*n,A,"gs")).map(|stop|{
            json!({"pos":stop.attribute("pos").and_then(|v|v.parse::<f64>().ok()).unwrap_or(0.0)/100000.0,
                "color":color(Some(stop),theme)})
        }).collect::<Vec<_>>();
        let angle = xml::child(gradient, A, "lin")
            .and_then(|n| n.attribute("ang"))
            .and_then(|v| v.parse::<f64>().ok())
            .unwrap_or(0.0)
            / 60000.0;
        let path = xml::child(gradient, A, "path")
            .and_then(|n| n.attribute("path"))
            .map_or(Value::Null, |s| json!(s));
        return json!({"type":"gradient","stops":stops,"angle":angle,"path":path});
    }
    if let Some(blip) = xml::child(n, A, "blipFill") {
        let id = xml::descendant(blip, A, "blip")
            .and_then(|n| n.attribute((R, "embed")))
            .map_or(Value::Null, |v| json!(v));
        return json!({"type":"image","rel_id":id});
    }
    if let Some(pattern) = xml::child(n, A, "pattFill") {
        return json!({"type":"pattern","preset":pattern.attribute("prst").unwrap_or("pct5"),
            "fg":color(xml::child(pattern,A,"fgClr"),theme),
            "bg":color(xml::child(pattern,A,"bgClr"),theme)});
    }
    Value::Null
}
fn stroke(node: Option<Node<'_, '_>>, theme: &HashMap<String, String>) -> Value {
    let Some(n) = node.and_then(|n| xml::child(n, A, "ln")) else {
        return Value::Null;
    };
    let parsed = fill(Some(n), theme);
    let line_fill = if parsed.is_null() {
        json!({"type":"none"})
    } else {
        parsed
    };
    let mut result = json!({
        "fill":line_fill,
        "width":n.attribute("w").and_then(|v|v.parse::<i64>().ok()).unwrap_or(12700),
        "dash":null,"cap":n.attribute("cap")
    });
    if let Some(dash) = xml::child(n, A, "prstDash").and_then(|n| n.attribute("val")) {
        result["dash"] = json!(dash)
    }
    for (source, key) in [("headEnd", "head_end"), ("tailEnd", "tail_end")] {
        if let Some(end) = xml::child(n, A, source) {
            if let Some(t) = end.attribute("type").filter(|t| *t != "none") {
                result[key] = json!({"type":t,"w":end.attribute("w"),"len":end.attribute("len")});
            }
        }
    }
    result
}
fn text_run(node: Node<'_, '_>, theme: &HashMap<String, String>) -> Value {
    let rpr = xml::child(node, A, "rPr");
    let content = if xml::is(node, A, "br") {
        "\n".to_owned()
    } else {
        xml::child(node, A, "t")
            .and_then(|n| n.text())
            .unwrap_or("")
            .to_owned()
    };
    let mut out = json!({"text":content,"bold":null,"italic":null,"underline":null,"strike":null,
        "font_size":null,"font_family":null,"color":null,"hyperlink":null,
        "baseline":null,"letter_spacing":null,"field":null});
    if let Some(r) = rpr {
        for (attr_name, key) in [("b", "bold"), ("i", "italic")] {
            if let Some(s) = r.attribute(attr_name) {
                out[key] = json!(s == "1" || s == "true");
            }
        }
        out["underline"] = json!(!matches!(r.attribute("u"), None | Some("none")));
        out["strike"] = json!(!matches!(r.attribute("strike"), None | Some("noStrike")));
        if let Some(v) = r.attribute("sz").and_then(|v| v.parse::<f64>().ok()) {
            out["font_size"] = json!(v / 100.0)
        }
        if let Some(latin) = xml::child(r, A, "latin") {
            out["font_family"] = val(Some(latin), "typeface")
        }
        if let Some(c) = xml::child(r, A, "solidFill") {
            out["color"] = color(Some(c), theme)
        }
        if let Some(link) = xml::child(r, A, "hlinkClick") {
            out["hyperlink"] = link
                .attribute((R, "id"))
                .or_else(|| link.attribute("action"))
                .map_or(Value::Null, |v| json!(v));
        }
        if let Some(b) = r.attribute("baseline").and_then(|v| v.parse::<f64>().ok()) {
            out["baseline"] = json!(b / 1000.0)
        }
        if let Some(s) = r.attribute("spc").and_then(|v| v.parse::<f64>().ok()) {
            out["letter_spacing"] = json!(s / 100.0)
        }
    }
    if xml::is(node, A, "fld") {
        out["field"] = val(Some(node), "type")
    }
    out
}
fn paragraph(node: Node<'_, '_>, theme: &HashMap<String, String>) -> Value {
    let mut out = json!({"runs":[],"align":null,"level":null,"line_height":null,"line_exact":null,
        "space_before":null,"space_after":null,"mar_l":null,"indent":null,"bullet":null});
    if let Some(pr) = xml::child(node, A, "pPr") {
        out["align"] = match pr.attribute("algn") {
            Some("l") => json!("left"),
            Some("ctr") => json!("center"),
            Some("r") => json!("right"),
            Some("just") => json!("justify"),
            _ => Value::Null,
        };
        for (source, target) in [("lvl", "level"), ("marL", "mar_l"), ("indent", "indent")] {
            out[target] = val_int(Some(pr), source);
        }
        for (block, tag, key, scale) in [
            ("lnSpc", "spcPct", "line_height", 1000.0),
            ("lnSpc", "spcPts", "line_exact", 100.0),
            ("spcBef", "spcPts", "space_before", 100.0),
            ("spcAft", "spcPts", "space_after", 100.0),
        ] {
            if let Some(val) = xml::child(pr, A, block)
                .and_then(|p| xml::child(p, A, tag))
                .and_then(|n| n.attribute("val"))
                .and_then(|s| s.parse::<f64>().ok())
            {
                out[key] = json!(val / scale);
            }
        }
        if xml::child(pr, A, "buNone").is_some() {
            out["bullet"] = json!({"type":"none"})
        } else if let Some(b) = xml::child(pr, A, "buChar") {
            out["bullet"] = json!({"type":"char","char":b.attribute("char").unwrap_or("•")});
        } else if let Some(b) = xml::child(pr, A, "buAutoNum") {
            out["bullet"] =
                json!({"type":"number","num_type":b.attribute("type").unwrap_or("arabicPeriod")});
        }
    }
    let mut runs = Vec::new();
    for n in node.children() {
        if n.is_element()
            && matches!(n.tag_name().name(), "r" | "fld" | "br")
            && n.tag_name().namespace() == Some(A)
        {
            runs.push(text_run(n, theme));
        }
    }
    if runs.is_empty() {
        runs.push(text_run_placeholder())
    }
    out["runs"] = json!(runs);
    out
}
fn text_run_placeholder() -> Value {
    json!({"text":"","bold":null,"italic":null,"underline":null,"strike":null,
    "font_size":null,"font_family":null,"color":null,"hyperlink":null,"baseline":null,
    "letter_spacing":null,"field":null})
}
fn body(node: Node<'_, '_>, theme: &HashMap<String, String>) -> Value {
    let Some(tx) = xml::child(node, P, "txBody").or_else(|| xml::child(node, A, "txBody")) else {
        return Value::Null;
    };
    let mut out = json!({"paragraphs":[],"anchor":null,"insets":null,"autofit":"none","wrap":true,"font_scale":null});
    if let Some(pr) = xml::child(tx, A, "bodyPr") {
        out["anchor"] = match pr.attribute("anchor") {
            Some("t") => json!("top"),
            Some("ctr") => json!("middle"),
            Some("b") => json!("bottom"),
            _ => Value::Null,
        };
        let mut insets = serde_json::Map::new();
        for name in ["l", "r", "t", "b"] {
            let key = format!("{name}Ins");
            let default = if matches!(name, "l" | "r") {
                91440
            } else {
                45720
            };
            let value = pr
                .attribute(key.as_str())
                .and_then(|s| s.parse::<i64>().ok())
                .unwrap_or(default);
            insets.insert(name.into(), json!(value));
        }
        if !insets.is_empty() {
            out["insets"] = Value::Object(insets)
        }
        out["wrap"] = json!(pr.attribute("wrap") != Some("none"));
        if let Some(fit) = xml::child(pr, A, "normAutofit") {
            out["autofit"] = json!("shrink");
            if let Some(scale) = fit
                .attribute("fontScale")
                .and_then(|s| s.parse::<f64>().ok())
            {
                out["font_scale"] = json!(scale / 100000.0);
            }
        } else if xml::child(pr, A, "spAutoFit").is_some() {
            out["autofit"] = json!("resize")
        } else if xml::child(pr, A, "noAutofit").is_some() {
            out["autofit"] = json!("none")
        }
    }
    out["paragraphs"] = json!(tx
        .children()
        .filter(|n| xml::is(*n, A, "p"))
        .map(|p| paragraph(p, theme))
        .collect::<Vec<_>>());
    out
}
pub fn theme(archive: &PptxArchive) -> HashMap<String, String> {
    // Match the Python parser: resolve the theme from the first slide's
    // slideLayout -> slideMaster -> theme relationships, not a fixed filename.
    let source = archive
        .slide_paths()
        .ok()
        .and_then(|paths| paths.into_iter().next())
        .and_then(|slide| related(archive, &slide, "/slideLayout").ok().flatten())
        .and_then(|layout| related(archive, &layout, "/slideMaster").ok().flatten())
        .and_then(|master| related(archive, &master, "/theme").ok().flatten())
        .and_then(|part| archive.xml_opt(&part));
    let Some(source) = source else {
        return HashMap::new();
    };
    let Ok(doc) = roxmltree::Document::parse(&source) else {
        return HashMap::new();
    };
    let mut colors = HashMap::new();
    if let Some(scheme) = xml::descendant(doc.root_element(), A, "clrScheme") {
        for entry in scheme.children().filter(|n| n.is_element()) {
            let key = entry.tag_name().name().to_string();
            let clr = entry.descendants().find_map(|n| {
                if xml::is(n, A, "srgbClr") {
                    n.attribute("val")
                } else if xml::is(n, A, "sysClr") {
                    n.attribute("lastClr")
                } else {
                    None
                }
            });
            if let Some(hex) = clr {
                colors.insert(key, hex.to_owned());
            }
        }
    }
    colors
}

fn parse_chart(source: Option<String>) -> Value {
    let mut chart = json!({"kind":"unknown","series":[],"title":null});
    let Some(raw) = source else { return chart };
    let Ok(doc) = roxmltree::Document::parse(&raw) else {
        return chart;
    };
    const C: &str = "http://schemas.openxmlformats.org/drawingml/2006/chart";
    let root = doc.root_element();
    if let Some(title) = xml::descendant(root, C, "title") {
        chart["title"] = title
            .descendants()
            .find(|n| xml::is(*n, A, "t"))
            .and_then(|n| n.text())
            .map_or(Value::Null, |v| json!(v));
    }
    let Some(plot) = xml::descendant(root, C, "plotArea") else {
        return chart;
    };
    if let Some(drawing) = plot.children().find(|n| {
        n.is_element()
            && n.tag_name().namespace() == Some(C)
            && n.tag_name().name().ends_with("Chart")
    }) {
        chart["kind"] = json!(drawing.tag_name().name().trim_end_matches("Chart"));
        let mut series = Vec::new();
        for s in drawing.children().filter(|n| xml::is(*n, C, "ser")) {
            let tx = xml::descendant(s, C, "tx")
                .and_then(|n| xml::descendant(n, C, "v"))
                .and_then(|n| n.text())
                .map_or(Value::Null, |v| json!(v));
            let texts = |tag| -> Vec<String> {
                xml::descendant(s, C, tag)
                    .into_iter()
                    .flat_map(|cat| cat.descendants())
                    .filter(|n| xml::is(*n, C, "pt"))
                    .filter_map(|p| xml::descendant(p, C, "v"))
                    .map(|v| v.text().unwrap_or("").to_owned())
                    .collect()
            };
            let cats = texts("cat");
            let vals = texts("val")
                .iter()
                .map(|s| s.parse::<f64>().map_or(json!(s), |v| json!(v)))
                .collect::<Vec<_>>();
            series.push(json!({"name":tx,"categories":cats,"values":vals}));
        }
        chart["series"] = json!(series);
    }
    chart
}

fn element(
    node: Node<'_, '_>,
    source: &str,
    theme: &HashMap<String, String>,
    links: &HashMap<String, String>,
    archive: &PptxArchive,
) -> Value {
    let element_type = match node.tag_name().name() {
        "sp" => "shape",
        "pic" => "picture",
        "grpSp" => "group",
        "graphicFrame" => "passthrough",
        _ => "passthrough",
    };
    let mut element_type = element_type;
    if element_type == "shape" {
        if let Some(c) = xml::descendant(node, P, "cNvSpPr") {
            if matches!(c.attribute("txBox"), Some("1" | "true")) {
                element_type = "text"
            }
        }
    }
    let nv = xml::descendant(node, P, "cNvPr");
    let id = nv.and_then(|n| n.attribute("id")).unwrap_or("0");
    let name = nv.and_then(|n| n.attribute("name")).map(|s| s.to_owned());
    let description = nv.and_then(|n| n.attribute("descr")).map(|s| s.to_owned());
    let mut e = xml::default_element(
        id,
        element_type,
        name.as_deref().unwrap_or(element_type),
        xml::parse_transform(node),
    );
    e["anchor"]["original_xml"] = json!(xml::raw(source, node));
    e["dirty"] = json!(false);
    e["name"] = name.map_or(Value::Null, |s| json!(s));
    e["descr"] = description.map_or(Value::Null, |s| json!(s));
    if let Some(ph) = xml::descendant(node, P, "ph") {
        e["placeholder"] = json!(ph.attribute("type").unwrap_or("body"));
    }
    let props = xml::child(node, P, "spPr");
    if let Some(pr) = props {
        if let Some(geom) = xml::child(pr, A, "prstGeom") {
            e["preset_geometry"] = val(Some(geom), "prst");
            let mut adjustments = serde_json::Map::new();
            for guide in geom.descendants().filter(|n| xml::is(*n, A, "gd")) {
                let name = guide.attribute("name").unwrap_or("adj");
                let value = guide
                    .attribute("fmla")
                    .unwrap_or("val 0")
                    .split_whitespace()
                    .last()
                    .unwrap_or("0")
                    .parse::<i64>()
                    .unwrap_or(0);
                adjustments.insert(name.to_owned(), json!(value));
            }
            e["adjust"] = Value::Object(adjustments);
        }
        e["fill"] = fill(Some(pr), theme);
        e["stroke"] = stroke(Some(pr), theme);
    }
    e["text"] = body(node, theme);
    if element_type == "picture" {
        if let Some(blip) = xml::descendant(node, A, "blip") {
            if let Some(rid) = blip.attribute((R, "embed")) {
                e["media_r_id"] = json!(rid);
                if let Some(path) = links.get(rid) {
                    e["media_ref"] = json!(path)
                }
            }
            if let Some(alpha) = xml::descendant(blip, A, "alphaModFix") {
                if let Some(v) = alpha.attribute("amt").and_then(|v| v.parse::<f64>().ok()) {
                    e["opacity"] = json!(v / 100000.0);
                }
            }
        }
        if let Some(src) = xml::descendant(node, A, "srcRect") {
            let mut rect = serde_json::Map::new();
            for key in ["l", "t", "r", "b"] {
                rect.insert(
                    key.into(),
                    json!(
                        src.attribute(key)
                            .and_then(|s| s.parse::<f64>().ok())
                            .unwrap_or(0.0)
                            / 100000.0
                    ),
                );
            }
            e["src_rect"] = Value::Object(rect);
        }
    }
    if element_type == "group" {
        let mut children = Vec::new();
        for item in node.children().filter(|n| {
            n.is_element()
                && n.tag_name().namespace() == Some(P)
                && matches!(
                    n.tag_name().name(),
                    "sp" | "pic" | "grpSp" | "graphicFrame" | "cxnSp"
                )
        }) {
            children.push(element(item, source, theme, links, archive));
        }
        e["children"] = json!(children);
        if let Some(transform) = xml::descendant(node, A, "xfrm") {
            if let (Some(off), Some(ext)) = (
                xml::child(transform, A, "chOff"),
                xml::child(transform, A, "chExt"),
            ) {
                e["child_offset"] = json!({"x":off.attribute("x").and_then(|s|s.parse::<i64>().ok()).unwrap_or(0),
                    "y":off.attribute("y").and_then(|s|s.parse::<i64>().ok()).unwrap_or(0),
                    "cx":ext.attribute("cx").and_then(|s|s.parse::<i64>().ok()).unwrap_or(0),
                    "cy":ext.attribute("cy").and_then(|s|s.parse::<i64>().ok()).unwrap_or(0)});
            }
        }
    }
    if xml::is(node, P, "graphicFrame") {
        if let Some(tbl) = xml::descendant(node, A, "tbl") {
            e["type"] = json!("table");
            e["col_widths"] = json!(tbl
                .descendants()
                .filter(|n| xml::is(*n, A, "gridCol"))
                .filter_map(|n| n.attribute("w").and_then(|s| s.parse::<i64>().ok()))
                .collect::<Vec<_>>());
            let mut rows = Vec::new();
            let mut heights = Vec::new();
            for tr in tbl.children().filter(|n| xml::is(*n, A, "tr")) {
                heights.push(
                    tr.attribute("h")
                        .and_then(|s| s.parse::<i64>().ok())
                        .unwrap_or(0),
                );
                let mut cells = Vec::new();
                for tc in tr.children().filter(|n| xml::is(*n, A, "tc")) {
                    let props = xml::child(tc, A, "tcPr");
                    cells.push(json!({
                        "text":body(tc,theme),
                        "fill":fill(props,theme),
                        "grid_span":tc.attribute("gridSpan").and_then(|s|s.parse::<i64>().ok()).unwrap_or(1),
                        "row_span":tc.attribute("rowSpan").and_then(|s|s.parse::<i64>().ok()).unwrap_or(1),
                        "merged":matches!(tc.attribute("hMerge"),Some("1"|"true")) ||
                                 matches!(tc.attribute("vMerge"),Some("1"|"true"))
                    }));
                }
                rows.push(cells);
            }
            e["rows"] = json!(rows);
            e["row_heights"] = json!(heights);
        } else if let Some(chart) = node.descendants().find(|n| {
            xml::is(
                *n,
                "http://schemas.openxmlformats.org/drawingml/2006/chart",
                "chart",
            )
        }) {
            e["type"] = json!("chart");
            let chart_path = chart.attribute((R, "id")).and_then(|r| links.get(r));
            e["chart"] = parse_chart(chart_path.and_then(|p| archive.xml_opt(p)));
        } else {
            e["kind"] = json!("smartart");
        }
    }
    e
}
pub fn parse_slide(
    archive: &PptxArchive,
    path: &str,
    theme: &HashMap<String, String>,
) -> Result<Value, String> {
    let source = archive.xml(path)?;
    let doc = roxmltree::Document::parse(&source).map_err(|e| e.to_string())?;
    let links = archive
        .rels(path)?
        .into_iter()
        .map(|r| {
            let location = if r.mode.as_deref() == Some("External") {
                r.target
            } else {
                resolve(path, &r.target)
            };
            (r.id, location)
        })
        .collect::<HashMap<_, _>>();
    let tree = xml::descendant(doc.root_element(), P, "spTree");
    let mut background = Value::Null;
    if let Some(bg) = xml::descendant(doc.root_element(), P, "bg") {
        background = fill(xml::child(bg, P, "bgPr"), theme);
    }
    let Some(tree) = tree else {
        return Ok(
            json!({"path":path,"body_prefix":source,"body_suffix":"","elements":[],
            "background":background,"structure_dirty":false}),
        );
    };
    let mut children = tree
        .children()
        .filter(|n| {
            n.is_element()
                && n.tag_name().namespace() == Some(P)
                && matches!(
                    n.tag_name().name(),
                    "sp" | "pic" | "grpSp" | "graphicFrame" | "cxnSp"
                )
        })
        .collect::<Vec<_>>();
    let start = source[tree.range()].find('>').unwrap_or(0) + tree.range().start + 1;
    let end = tree.range().end - ("</p:spTree>".len());
    let prefix = if let Some(first) = children.first() {
        source[..first.range().start].to_string()
    } else {
        source[..end].to_string()
    };
    let suffix = source[end..].to_string();
    let mut elements = Vec::new();
    for (index, node) in children.drain(..).enumerate() {
        let mut model = element(node, &source, theme, &links, archive);
        let next = tree
            .children()
            .filter(|n| {
                n.is_element()
                    && n.range().start > node.range().start
                    && n.tag_name().namespace() == Some(P)
                    && matches!(
                        n.tag_name().name(),
                        "sp" | "pic" | "grpSp" | "graphicFrame" | "cxnSp"
                    )
            })
            .map(|n| n.range().start)
            .min()
            .unwrap_or(end);
        model["anchor"]["gap_after"] = json!(source[node.range().end..next].to_string());
        let _ = index;
        elements.push(model);
    }
    let _ = start;
    Ok(
        json!({"path":path,"body_prefix":prefix,"body_suffix":suffix,"elements":elements,
        "background":background,"structure_dirty":false}),
    )
}
fn placeholder_geometry(archive: &PptxArchive, path: Option<&str>) -> HashMap<String, Value> {
    let mut result = HashMap::new();
    let Some(path) = path else { return result };
    let Some(raw) = archive.xml_opt(path) else {
        return result;
    };
    let Ok(doc) = roxmltree::Document::parse(&raw) else {
        return result;
    };
    for shape in doc.descendants().filter(|n| xml::is(*n, P, "sp")) {
        let Some(ph) = xml::descendant(shape, P, "ph") else {
            continue;
        };
        let kind = ph.attribute("type").unwrap_or("body");
        let tr = xml::parse_transform(shape);
        if number(&tr["offset"], "cx", 0) != 0 || number(&tr["offset"], "cy", 0) != 0 {
            result.entry(kind.to_owned()).or_insert(tr);
        }
    }
    result
}
fn related(archive: &PptxArchive, part: &str, suffix: &str) -> Result<Option<String>, String> {
    Ok(archive
        .rels(part)?
        .into_iter()
        .find(|rel| rel.kind.ends_with(suffix))
        .map(|rel| resolve(part, &rel.target)))
}
pub fn parse_deck(archive: &PptxArchive) -> Result<Value, String> {
    let colors = theme(archive);
    let mut slides = Vec::new();
    for path in archive.slide_paths()? {
        let mut slide = parse_slide(archive, &path, &colors)?;
        let layout_path = related(archive, &path, "/slideLayout")?;
        let master_path = if let Some(layout) = layout_path.as_deref() {
            related(archive, layout, "/slideMaster")?
        } else {
            None
        };
        let layouts = placeholder_geometry(archive, layout_path.as_deref());
        let masters = placeholder_geometry(archive, master_path.as_deref());
        if let Some(elements) = slide["elements"].as_array_mut() {
            for el in elements {
                let Some(kind) = el["placeholder"].as_str() else {
                    continue;
                };
                if number(&el["transform"]["offset"], "cx", 0) != 0
                    || number(&el["transform"]["offset"], "cy", 0) != 0
                {
                    continue;
                }
                if let Some(geometry) = layouts.get(kind).or_else(|| masters.get(kind)) {
                    el["transform"] = geometry.clone();
                }
            }
        }
        slides.push(slide)
    }
    Ok(json!({"slides":slides,"size":archive.size()?,"theme":colors}))
}
