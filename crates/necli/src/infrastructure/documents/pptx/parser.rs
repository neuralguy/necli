use super::super::docx::xml_utils::XNode;
use super::{
    archive::{resolve_target, PackageArchive},
    models::*,
    xmlutil::{self as x, attr_float, attr_int, colour_from_node, local, parse_xml, Namespaces},
};
use crate::core::models::primitives::JsonMap;
use indexmap::IndexMap;
use serde_json::{json, Value};
pub type Theme = IndexMap<String, String>;
pub type Targets = IndexMap<String, String>;
macro_rules! obj{($($t:tt)*)=>{{let Value::Object(m)=json!({$($t)*})else{unreachable!()};m}};}
fn string(v: Option<&str>) -> Option<String> {
    v.map(str::to_owned)
}
fn on(s: &str) -> bool {
    matches!(s, "true" | "1" | "on")
}
fn off(v: Option<&str>) -> bool {
    matches!(v, Some("false" | "0" | "off"))
}
fn color(n: &XNode, theme: &Theme) -> String {
    colour_from_node(Some(n), theme, "000000")
}
pub fn parse_theme(xml: Option<&str>) -> Result<Theme, String> {
    let Some(xml) = xml else {
        return Ok(Theme::new());
    };
    let root = parse_xml(xml)?;
    let mut out = Theme::new();
    if let Some(s) = root.deep("a:clrScheme") {
        for child in s.tags() {
            out.insert(
                local(&child.name).to_owned(),
                color(child, &out).trim_start_matches('#').to_owned(),
            );
        }
    }
    if let Some(s) = root.deep("a:fontScheme") {
        for (family, code) in [("major", "mj"), ("minor", "mn")] {
            for (script, id) in [("latin", "lt"), ("ea", "ea"), ("cs", "cs")] {
                if let Some(name) = s
                    .path(&format!("a:{family}Font/a:{script}"))
                    .and_then(|n| n.attr("typeface"))
                    .filter(|s| !s.is_empty())
                {
                    out.insert(format!("+{code}-{id}"), name.into());
                }
            }
        }
    }
    Ok(out)
}
fn rect(off: Option<&XNode>, ext: Option<&XNode>) -> EmuRect {
    EmuRect {
        x: attr_int(off, "x", 0),
        y: attr_int(off, "y", 0),
        cx: attr_int(ext, "cx", 0),
        cy: attr_int(ext, "cy", 0),
    }
}
pub fn find_xfrm(n: &XNode) -> Transform {
    let Some(t) = ["a:xfrm", "p:spPr/a:xfrm", "p:grpSpPr/a:xfrm", "p:xfrm"]
        .into_iter()
        .find_map(|k| n.path(k))
    else {
        return Default::default();
    };
    Transform {
        offset: rect(t.child("a:off"), t.child("a:ext")),
        rot: t.num("rot").unwrap_or(0),
        flip_h: t.attr("flipH").is_some_and(on),
        flip_v: t.attr("flipV").is_some_and(on),
    }
}
fn parse_fill(parent: Option<&XNode>, theme: &Theme) -> Option<Fill> {
    let p = parent?;
    if p.child("a:noFill").is_some() {
        return Some(obj!("type":"none"));
    }
    if let Some(s) = p.child("a:solidFill") {
        return Some(obj!("type":"solid","color":color(s,theme)));
    }
    if let Some(g) = p.child("a:gradFill") {
        let stops = g
            .all("a:gs")
            .into_iter()
            .map(|n| json!({"pos":attr_float(Some(n),"pos",0.)/100000.,"color":color(n,theme)}))
            .collect::<Vec<_>>();
        let angle = attr_float(g.child("a:lin"), "ang", 0.) / 60000.;
        return Some(
            obj!("type":"gradient","stops":stops,"angle":angle,"path":g.child("a:path").and_then(|n|n.attr("path"))),
        );
    }
    if let Some(b) = p.child("a:blipFill") {
        let id = b
            .child("a:blip")
            .and_then(|c| c.attr("r:embed").or_else(|| c.attr("r:link")));
        let mut fill = obj!("type":"image","rel_id":id);
        if let Some(t) = b.child("a:tile") {
            fill.insert("tile".into(),json!({"sx":attr_int(Some(t),"sx",100000) as f64/100000.,"sy":attr_int(Some(t),"sy",100000) as f64/100000.,"tx":attr_int(Some(t),"tx",0),"ty":attr_int(Some(t),"ty",0),"algn":t.attr("algn").unwrap_or("tl"),"flip":t.attr("flip").unwrap_or("none")}));
        }
        return Some(fill);
    }
    p.child("a:pattFill").map(|q|obj!("type":"pattern","preset":q.attr("prst").unwrap_or("pct5"),"fg":colour_from_node(q.child("a:fgClr"),theme,"000000"),"bg":colour_from_node(q.child("a:bgClr"),theme,"000000")))
}
fn parse_stroke(parent: Option<&XNode>, theme: &Theme) -> Option<JsonMap> {
    let line = parent?.child("a:ln")?;
    let mut m = obj!("fill":parse_fill(Some(line),theme).unwrap_or_else(||obj!("type":"none")),"width":attr_int(Some(line),"w",12700),"dash":line.child("a:prstDash").and_then(|n|n.attr("val")),"cap":line.attr("cap"));
    for (tag, key) in [("a:headEnd", "head_end"), ("a:tailEnd", "tail_end")] {
        if let Some(n) = line.child(tag) {
            if let Some(ty) = n.attr("type").filter(|s| *s != "none") {
                m.insert(
                    key.into(),
                    json!({"type":ty,"w":n.attr("w"),"len":n.attr("len")}),
                );
            }
        }
    }
    Some(m)
}
fn run_format(r: &mut TextRun, p: &XNode, theme: &Theme) {
    r.bold = p.attr("b").map(on);
    r.italic = p.attr("i").map(on);
    r.underline = p.attr("u").map(|s| s != "none");
    r.strike = p.attr("strike").map(|s| s != "noStrike");
    r.font_size = p.attr("sz").map(|_| attr_float(Some(p), "sz", 0.) / 100.);
    r.font_family = p
        .child("a:latin")
        .and_then(|f| f.attr("typeface"))
        .map(|s| theme.get(s).cloned().unwrap_or_else(|| s.into()));
    r.color = p.child("a:solidFill").map(|f| color(f, theme));
    if let Some(h) = p.child("a:hlinkClick") {
        r.hyperlink = string(h.attr("r:id"));
        r.hyperlink_action = string(h.attr("action"))
    }
    r.baseline = p
        .attr("baseline")
        .map(|_| attr_float(Some(p), "baseline", 0.) / 100000.);
    r.letter_spacing = p.attr("spc").map(|_| attr_float(Some(p), "spc", 0.) / 100.);
}
fn parse_run(n: &XNode, theme: &Theme) -> TextRun {
    let text = n.child("a:t").map(XNode::text).unwrap_or_else(|| {
        if local(&n.name) == "br" {
            "\n".into()
        } else {
            String::new()
        }
    });
    let field = if local(&n.name) == "fld" {
        string(n.attr("type"))
    } else {
        None
    };
    let mut r = TextRun {
        text,
        field,
        ..Default::default()
    };
    if let Some(p) = n.child("a:rPr") {
        run_format(&mut r, p, theme)
    }
    r
}
fn paragraph_format(p: &mut Paragraph, n: &XNode) {
    p.align = string(match n.attr("algn") {
        Some("l") => Some("left"),
        Some("ctr") => Some("center"),
        Some("r") => Some("right"),
        Some("just") => Some("justify"),
        _ => None,
    });
    let num = |key| n.attr(key).map(|_| attr_int(Some(n), key, 0));
    p.level = num("lvl");
    p.mar_l = num("marL");
    p.indent = num("indent");
    let amount = |path, factor| {
        n.path(path)
            .map(|v| attr_float(Some(v), "val", 0.) / factor)
    };
    p.line_height = amount("a:lnSpc/a:spcPct", 1000.);
    p.line_exact = amount("a:lnSpc/a:spcPts", 100.);
    p.space_before = amount("a:spcBef/a:spcPts", 100.);
    p.space_after = amount("a:spcAft/a:spcPts", 100.);
    p.bullet = if n.child("a:buNone").is_some() {
        Some(obj!("type":"none"))
    } else if let Some(c) = n.child("a:buChar") {
        Some(obj!("type":"char","char":c.attr("char").unwrap_or("•")))
    } else {
        n.child("a:buAutoNum")
            .map(|c| obj!("type":"number","num_type":c.attr("type").unwrap_or("arabicPeriod")))
    };
}
fn parse_paragraph(n: &XNode, theme: &Theme) -> Paragraph {
    let mut p = Paragraph::default();
    if let Some(pr) = n.child("a:pPr") {
        paragraph_format(&mut p, pr)
    }
    p.runs = n
        .tags()
        .filter(|c| matches!(local(&c.name), "r" | "fld" | "br"))
        .map(|c| parse_run(c, theme))
        .collect();
    if p.runs.is_empty() {
        p.runs.push(TextRun::default())
    }
    p
}
fn parse_text(n: &XNode, theme: &Theme) -> Option<TextBody> {
    let tx = n.child("p:txBody").or_else(|| n.child("a:txBody"))?;
    let mut body = TextBody {
        paragraphs: tx.named("a:p").map(|n| parse_paragraph(n, theme)).collect(),
        autofit: Some("none".into()),
        wrap: Some(true),
        ..Default::default()
    };
    if let Some(p) = tx.child("a:bodyPr") {
        body.anchor = string(match p.attr("anchor") {
            Some("t") => Some("top"),
            Some("ctr") => Some("middle"),
            Some("b") => Some("bottom"),
            _ => None,
        });
        body.insets = Some(
            [("l", 91440), ("t", 45720), ("r", 91440), ("b", 45720)]
                .into_iter()
                .map(|(key, v)| (key.into(), attr_int(Some(p), &format!("{key}Ins"), v)))
                .collect(),
        );
        if let Some(f) = p.child("a:normAutofit") {
            body.autofit = Some("shrink".into());
            body.font_scale = Some(attr_float(Some(f), "fontScale", 100000.) / 100000.)
        } else if p.child("a:spAutoFit").is_some() {
            body.autofit = Some("resize".into())
        }
        body.wrap = Some(p.attr("wrap") != Some("none"));
    }
    Some(body)
}
fn parse_table(e: &mut Element, t: &XNode, theme: &Theme) {
    e.r#type = "table".into();
    e.col_widths = t
        .child("a:tblGrid")
        .into_iter()
        .flat_map(|g| g.named("a:gridCol"))
        .map(|c| attr_int(Some(c), "w", 0))
        .collect();
    for tr in t.named("a:tr") {
        e.row_heights.push(attr_int(Some(tr), "h", 0));
        e.rows.push(tr.named("a:tc").map(|tc|{
            let h=tc.attr("hMerge").is_some_and(on);let v=tc.attr("vMerge").is_some_and(on);
            obj!("text":parse_text(tc,theme),"fill":parse_fill(tc.child("a:tcPr"),theme),"grid_span":attr_int(Some(tc),"gridSpan",1),"row_span":attr_int(Some(tc),"rowSpan",1),"h_merge":h,"v_merge":v,"merged":h||v)
        }).collect())
    }
    for i in 0..e.rows.len() {
        for j in 0..e.rows[i].len() {
            let cell = &e.rows[i][j];
            if cell["h_merge"] == true || cell["v_merge"] == true {
                continue;
            }
            let height = cell["row_span"].as_u64().unwrap_or(0) as usize;
            let width = cell["grid_span"].as_u64().unwrap_or(0) as usize;
            for (dy, row) in e.rows.iter_mut().skip(i).take(height).enumerate() {
                for (dx, cell) in row.iter_mut().skip(j).take(width).enumerate() {
                    if dy > 0 {
                        cell.insert("v_merge".into(), json!(true));
                    }
                    if dx > 0 {
                        cell.insert("h_merge".into(), json!(true));
                    }
                    if dx > 0 || dy > 0 {
                        cell.insert("merged".into(), json!(true));
                    }
                }
            }
        }
    }
}
pub fn parse_chart(xml: Option<&str>) -> Result<JsonMap, String> {
    let mut m = obj!("kind":"unknown","series":[],"title":null);
    let Some(xml) = xml else { return Ok(m) };
    let n = parse_xml(xml)?;
    m.insert("legend".into(), json!(n.path("c:chart/c:legend").is_some()));
    if let Some(title) = n.deep("c:chart").and_then(|c| c.child("c:title")) {
        m.insert(
            "title".into(),
            json!(title
                .all("a:t")
                .iter()
                .map(|t| t.text())
                .collect::<String>()),
        );
    }
    let Some(plot) = n.deep("c:plotArea") else {
        return Ok(m);
    };
    let mut series = vec![];
    for chart in plot.tags() {
        let Some(mut kind) = local(&chart.name).strip_suffix("Chart") else {
            continue;
        };
        if kind == "bar" && chart.child("c:barDir").and_then(|c| c.attr("val")) == Some("col") {
            kind = "column"
        }
        if m["kind"] == "unknown" {
            m.insert("kind".into(), json!(kind));
        }
        if chart
            .path("c:dLbls/c:showVal")
            .is_some_and(|c| matches!(c.attr("val"), None | Some("1" | "true")))
        {
            m.insert("data_labels".into(), json!(true));
        }
        for s in chart.named("c:ser") {
            let name = s.deep("c:tx").and_then(|t| t.deep("c:v")).map(XNode::text);
            let cats = s
                .deep("c:cat")
                .into_iter()
                .flat_map(|c| c.all("c:pt"))
                .filter_map(|p| p.deep("c:v").map(XNode::text))
                .collect::<Vec<_>>();
            let mut item = json!({"name":name,"categories":cats,"values":[],"kind":kind});
            if let Some(v) = s
                .path("c:spPr/a:solidFill/a:srgbClr")
                .or_else(|| s.path("c:spPr/a:ln/a:solidFill/a:srgbClr"))
                .and_then(|c| c.attr("val"))
            {
                item["color"] = json!(format!("#{v}"))
            }
            let mut colors = JsonMap::new();
            for p in s.named("c:dPt") {
                if let (Some(idx), Some(c)) = (
                    p.child("c:idx")
                        .and_then(|i| i.num("val"))
                        .filter(|v| *v >= 0),
                    p.path("c:spPr/a:solidFill/a:srgbClr")
                        .and_then(|n| n.attr("val")),
                ) {
                    colors.insert(idx.to_string(), json!(format!("#{c}")));
                }
            }
            if !colors.is_empty() {
                item["point_colors"] = Value::Object(colors)
            }
            for (field, src) in [
                ("values", if kind == "scatter" { "c:yVal" } else { "c:val" }),
                ("x_values", "c:xVal"),
            ] {
                if field == "x_values" && kind != "scatter" {
                    continue;
                }
                let mut values = Vec::new();
                if let Some(v) = s.deep(src) {
                    for p in v.all("c:pt") {
                        let idx = if let Some(raw) = p.attr("idx") {
                            let Ok(i) = raw.parse::<usize>() else {
                                continue;
                            };
                            i
                        } else {
                            values.len()
                        };
                        if idx > 100000 {
                            continue;
                        }
                        if values.len() <= idx {
                            values.resize(idx + 1, Value::Null)
                        }
                        if let Some(text) =
                            p.child("c:v").map(XNode::text).filter(|s| !s.is_empty())
                        {
                            values[idx] = text
                                .trim()
                                .parse::<f64>()
                                .map(|v| json!(v))
                                .unwrap_or_else(|_| json!(text))
                        }
                    }
                    if let Some(count) = v
                        .deep("c:ptCount")
                        .and_then(|c| c.num("val"))
                        .filter(|c| *c > values.len() as i64 && *c <= 1048575)
                    {
                        values.resize(count as usize, Value::Null)
                    }
                }
                item[field] = Value::Array(values)
            }
            series.push(item)
        }
    }
    m.insert("series".into(), Value::Array(series));
    Ok(m)
}
struct DrawingParser<'a> {
    xml: &'a str,
    theme: &'a Theme,
    rels: &'a Targets,
    archive: &'a PackageArchive,
}
impl DrawingParser<'_> {
    fn children(&self, parent: &XNode, bindings: &Namespaces) -> (usize, Vec<Element>) {
        let nodes = parent
            .tags()
            .filter(|n| {
                matches!(
                    n.name.as_str(),
                    "p:sp" | "p:pic" | "p:grpSp" | "p:graphicFrame" | "p:cxnSp"
                )
            })
            .collect::<Vec<_>>();
        let close = x::close_start(self.xml, parent);
        let at = nodes.first().map_or(close, |n| n.start);
        let mut elements = vec![];
        for (i, n) in nodes.iter().enumerate() {
            let end = nodes.get(i + 1).map_or(close, |v| v.start);
            let ns = x::bindings_for(n, bindings);
            let anchor = ByteAnchor {
                original_xml: n.raw(self.xml).to_owned(),
                gap_after: self.xml[n.end..end].into(),
                namespaces: ns,
            };
            let mut element = self
                .drawing(n, &anchor.namespaces)
                .unwrap_or_else(|_| Element {
                    id: format!("unparsed-{i}"),
                    r#type: "passthrough".into(),
                    ..Default::default()
                });
            element.anchor = anchor;
            elements.push(element)
        }
        (at, elements)
    }
    fn drawing(&self, n: &XNode, ns: &Namespaces) -> Result<Element, String> {
        let c = n
            .deep("p:cNvPr")
            .ok_or("drawing element cNvPr is missing")?;
        let mut e = Element {
            id: c.attr("id").ok_or("drawing element id is missing")?.into(),
            name: string(c.attr("name")),
            descr: string(c.attr("descr")),
            transform: find_xfrm(n),
            hyperlink_r_id: n
                .tags()
                .find_map(|p| string(p.path("p:cNvPr/a:hlinkClick").and_then(|h| h.attr("r:id")))),
            ..Default::default()
        };
        let p = n.child("p:spPr");
        let geometry = p.and_then(|p| p.child("a:prstGeom"));
        let theme = self.theme;
        match n.name.as_str() {
            "p:sp" | "p:pic" => {
                e.preset_geometry = string(geometry.and_then(|g| g.attr("prst")));
                e.fill = parse_fill(p, theme);
                e.stroke = parse_stroke(p, theme);
                if n.name == "p:sp" {
                    e.r#type = if n
                        .path("p:nvSpPr/p:cNvSpPr")
                        .and_then(|s| s.attr("txBox"))
                        .is_some_and(on)
                    {
                        "text"
                    } else {
                        "shape"
                    }
                    .into();
                    e.placeholder = n
                        .deep("p:ph")
                        .map(|p| p.attr("type").unwrap_or("body").into());
                    e.text = parse_text(n, theme);
                    for g in geometry.into_iter().flat_map(|g| g.all("a:gd")) {
                        let mut parts = g.attr("fmla").unwrap_or("").split_whitespace();
                        if let (Some("val"), Some(v), None) =
                            (parts.next(), parts.next(), parts.next())
                        {
                            if let Ok(v) = v.parse() {
                                e.adjust.insert(g.attr("name").unwrap_or("adj").into(), v);
                            }
                        }
                    }
                } else {
                    e.r#type = "picture".into();
                    let blip = n.path("p:blipFill/a:blip");
                    e.media_r_id =
                        string(blip.and_then(|b| b.attr("r:embed").or_else(|| b.attr("r:link"))));
                    e.media_ref = e
                        .media_r_id
                        .as_ref()
                        .and_then(|id| self.rels.get(id))
                        .cloned();
                    e.src_rect = n.path("p:blipFill/a:srcRect").map(|src| {
                        ["l", "t", "r", "b"]
                            .into_iter()
                            .map(|k| (k.into(), attr_float(Some(src), k, 0.) / 100000.))
                            .collect()
                    });
                    e.opacity = blip
                        .and_then(|b| b.child("a:alphaModFix"))
                        .map(|v| attr_float(Some(v), "amt", 100000.) / 100000.);
                }
            }
            "p:grpSp" => {
                e.r#type = "group".into();
                e.children = self.children(n, ns).1;
                if let Some(t) = n.path("p:grpSpPr/a:xfrm") {
                    if let (Some(off), Some(ext)) = (t.child("a:chOff"), t.child("a:chExt")) {
                        e.child_offset = Some(rect(Some(off), Some(ext)))
                    }
                }
            }
            "p:graphicFrame" => {
                if let Some(table) = n.deep("a:tbl") {
                    parse_table(&mut e, table, theme)
                } else if let Some(c) = n.deep("c:chart") {
                    e.r#type = "chart".into();
                    e.chart_r_id = string(c.attr("r:id"));
                    let data = e
                        .chart_r_id
                        .as_ref()
                        .and_then(|id| self.rels.get(id))
                        .map(|path| self.archive.read_text(path))
                        .transpose()?
                        .flatten();
                    e.chart = Some(parse_chart(data)?)
                } else {
                    e.r#type = "passthrough".into();
                    e.kind = Some("graphicFrame".into())
                }
            }
            "p:cxnSp" => {
                e.r#type = "connector".into();
                e.preset_geometry = Some(
                    geometry
                        .and_then(|g| g.attr("prst"))
                        .unwrap_or("straightConnector1")
                        .into(),
                );
                for (k, tag) in [("start", "stCxn"), ("end", "endCxn")] {
                    if let Some(c) = n.path(&format!("p:nvCxnSpPr/p:cNvCxnSpPr/a:{tag}")) {
                        if let Some(id) = c.attr("id") {
                            e.connections.insert(
                                k.into(),
                                obj!("element_id":id,"site":attr_int(Some(c),"idx",0)),
                            );
                        }
                    }
                }
                e.stroke=parse_stroke(p,theme).or_else(||Some(obj!("fill":{"type":"solid","color":theme.get("accent1").map(String::as_str).unwrap_or("#333333")},"width":12700)))
            }
            _ => return Err("unknown drawing".into()),
        }
        Ok(e)
    }
}
fn mapped_colors(roots: [Option<&XNode>; 3], theme: &Theme) -> Theme {
    let mut colors = theme.clone();
    for (i, n) in roots.into_iter().enumerate() {
        let Some(n) = n else { continue };
        let mut mapping = n.path(if i == 2 {
            "p:clrMap"
        } else {
            "p:clrMapOvr/a:overrideClrMapping"
        });
        let use_master = n.path("p:clrMapOvr/a:masterClrMapping").is_some();
        if mapping.is_none() && use_master {
            mapping = roots[2].and_then(|m| m.child("p:clrMap"))
        }
        if let Some(map) = mapping {
            for (name, key) in &map.attrs {
                if let Some(value) = theme.get(key) {
                    colors.insert(name.clone(), value.clone());
                }
            }
            break;
        }
        if use_master {
            break;
        }
    }
    colors
}
fn background(
    archive: &PackageArchive,
    sources: [Option<(&XNode, &str)>; 3],
    theme: Option<(&XNode, &str)>,
    colors: &Theme,
) -> Result<Option<Fill>, String> {
    for (root, mut owner) in sources.into_iter().flatten() {
        let Some(bg) = root.path("p:cSld/p:bg") else {
            continue;
        };
        let mut fill = parse_fill(bg.child("p:bgPr"), colors);
        if let Some(reference) = bg.child("p:bgRef") {
            let index = attr_int(Some(reference), "idx", 0);
            if matches!(index, 0 | 1000) {
                return Ok(Some(obj!("type":"none")));
            }
            let Some((theme, path)) = theme.filter(|_| index > 0) else {
                return Ok(None);
            };
            let (name, pos) = if index > 1000 {
                ("a:bgFillStyleLst", index - 1001)
            } else {
                ("a:fillStyleLst", index - 1)
            };
            let Some(style) = theme
                .deep("a:fmtScheme")
                .and_then(|n| n.child(name))
                .and_then(|list| list.tags().nth(pos as usize))
            else {
                return Ok(None);
            };
            let mut override_colors = colors.clone();
            override_colors.insert("phClr".into(), color(reference, colors));
            fill = parse_fill(
                Some(&XNode {
                    children: vec![style.clone()],
                    ..Default::default()
                }),
                &override_colors,
            );
            owner = path;
        }
        if let Some(f) = fill.as_mut().filter(|f| f["type"] == "image") {
            let relations = archive.read_rels(owner)?;
            if let Some(r) = f
                .remove("rel_id")
                .as_ref()
                .and_then(Value::as_str)
                .and_then(|k| relations.get(k))
                .filter(|r| !r.external())
            {
                f.insert("media_ref".into(), json!(resolve_target(owner, &r.target)));
            }
        }
        return Ok(fill);
    }
    Ok(None)
}
fn tree_scope<'a>(node: &'a XNode, ns: &Namespaces) -> Option<(&'a XNode, Namespaces)> {
    let ns = x::bindings_for(node, ns);
    if node.name == "p:spTree" {
        return Some((node, ns));
    }
    node.tags().find_map(|n| tree_scope(n, &ns))
}
pub fn parse_slide(
    xml: &str,
    path: &str,
    theme: &Theme,
    relations: &Targets,
    archive: &PackageArchive,
    background: Option<Fill>,
) -> Result<Slide, String> {
    let n = parse_xml(xml)?;
    let mut slide = Slide {
        path: path.into(),
        background,
        ..Default::default()
    };
    let Some((tree, ns)) = tree_scope(&n, &x::default_bindings()) else {
        slide.body_prefix = xml.into();
        return Ok(slide);
    };
    let parser = DrawingParser {
        xml,
        theme,
        rels: relations,
        archive,
    };
    let (at, elements) = parser.children(tree, &ns);
    slide.elements = elements;
    slide.body_prefix = xml[..at].into();
    slide.body_suffix = xml[x::close_start(xml, tree)..].into();
    Ok(slide)
}
fn placeholder_shape<'a>(
    root: Option<&'a XNode>,
    kind: &str,
    index: Option<&str>,
) -> Option<&'a XNode> {
    let mut by_kind = None;
    for shape in root?.all("p:sp") {
        let Some(ph) = shape.path("p:nvSpPr/p:nvPr/p:ph") else {
            continue;
        };
        if index == Some(ph.attr("idx").unwrap_or("0")) {
            return Some(shape);
        }
        if by_kind.is_none() && ph.attr("type").unwrap_or("body") == kind {
            by_kind = Some(shape)
        }
    }
    by_kind
}
fn placeholder_geometry(root: Option<&XNode>, kind: &str, index: &str) -> Option<Transform> {
    let mut items = vec![];
    for shape in root?.all("p:sp") {
        if let Some(ph) = shape.deep("p:ph") {
            let t = find_xfrm(shape);
            if t.offset.cx != 0 || t.offset.cy != 0 {
                items.push((ph.attr("type").unwrap_or("body"), ph.attr("idx"), t))
            }
        }
    }
    items
        .iter()
        .find(|(k, i, _)| *k == kind && *i == Some(index))
        .or_else(|| items.iter().find(|(_, i, _)| *i == Some(index)))
        .or_else(|| items.iter().find(|(k, i, _)| *k == kind && i.is_none()))
        .map(|t| t.2.clone())
}
fn merge_properties(target: &mut XNode, source: &XNode) {
    target.attrs.extend(source.attrs.clone());
    for c in source.tags() {
        target.children.retain(|prev| prev.name != c.name);
        target.children.push(c.clone())
    }
}
fn inherit(
    e: &mut Element,
    layout: Option<&XNode>,
    master: Option<&XNode>,
    theme: &Theme,
    geometry: bool,
) -> Result<(), String> {
    for child in &mut e.children {
        inherit(child, layout, master, theme, false)?
    }
    if e.text.is_none() && e.placeholder.is_none() {
        return Ok(());
    }
    let shape = x::parse_fragment(&e.anchor.original_xml, &e.anchor.namespaces)?;
    let mut layout_shape = None;
    let mut master_shape = None;
    let mut master_style = None;
    if let Some(kind) = e.placeholder.as_deref() {
        let index = shape
            .path("p:nvSpPr/p:nvPr/p:ph")
            .map(|p| p.attr("idx").unwrap_or("0"));
        layout_shape = placeholder_shape(layout, kind, index);
        let actual = layout_shape
            .and_then(|s| s.path("p:nvSpPr/p:nvPr/p:ph"))
            .map(|p| p.attr("type").unwrap_or("body"))
            .unwrap_or(kind);
        if geometry && e.transform.offset.cx == 0 && e.transform.offset.cy == 0 {
            if let Some(t) = placeholder_geometry(layout, kind, index.unwrap_or("0"))
                .or_else(|| placeholder_geometry(master, actual, index.unwrap_or("0")))
            {
                e.transform = t
            }
        }
        master_shape = placeholder_shape(master, actual, None);
        let style = match actual {
            "title" | "ctrTitle" => "titleStyle",
            "body" | "obj" | "subTitle" => "bodyStyle",
            _ => "otherStyle",
        };
        master_style = master.and_then(|m| m.path(&format!("p:txStyles/p:{style}")));
    }
    let (Some(text), Some(body)) = (e.text.as_mut(), shape.child("p:txBody")) else {
        return Ok(());
    };
    let style_font = match shape.path("p:style/a:fontRef").and_then(|n| n.attr("idx")) {
        Some("major") => theme.get("+mj-lt"),
        Some("minor") => theme.get("+mn-lt"),
        _ => None,
    };
    for (p, raw) in text.paragraphs.iter_mut().zip(body.named("a:p")) {
        let level = p.level.unwrap_or(0).saturating_add(1);
        let mut pdef = XNode::default();
        let mut rdef = XNode::default();
        let mut sources = Vec::new();
        if let Some(master) = master_style {
            sources.push(master)
        }
        for s in [master_shape, layout_shape, Some(&shape)]
            .into_iter()
            .flatten()
        {
            if let Some(style) = s.path("p:txBody/a:lstStyle") {
                sources.push(style)
            }
            if !std::ptr::eq(s, &shape) {
                if let Some(prop) = s.path("p:txBody/a:p/a:pPr") {
                    sources.push(prop)
                }
            }
        }
        for source in sources {
            let levels = if local(&source.name) == "pPr" {
                [Some(source), None]
            } else {
                [
                    source.child("a:defPPr"),
                    source.child(&format!("a:lvl{level}pPr")),
                ]
            };
            for l in levels.into_iter().flatten() {
                merge_properties(&mut pdef, l);
                if let Some(r) = l.child("a:defRPr") {
                    merge_properties(&mut rdef, r)
                }
            }
        }
        if let Some(r) = raw.path("a:pPr/a:defRPr") {
            merge_properties(&mut rdef, r)
        }
        let mut dp = Paragraph::default();
        paragraph_format(&mut dp, &pdef);
        let mut dr = TextRun::default();
        run_format(&mut dr, &rdef, theme);
        macro_rules! defaults {($to:ident,$from:ident,$($key:ident),*)=>{$(if $to.$key.is_none(){$to.$key=$from.$key.clone()})*};}
        defaults!(
            p,
            dp,
            align,
            level,
            line_height,
            line_exact,
            space_before,
            space_after,
            mar_l,
            indent,
            bullet
        );
        for r in &mut p.runs {
            defaults!(
                r,
                dr,
                bold,
                italic,
                underline,
                strike,
                font_size,
                font_family,
                color,
                baseline,
                letter_spacing
            );
            if r.font_family.is_none() {
                r.font_family = style_font.cloned()
            }
        }
    }
    Ok(())
}
fn internal_targets(archive: &PackageArchive, path: &str) -> Result<Targets, String> {
    Ok(archive
        .read_rels(path)?
        .into_values()
        .filter(|r| !r.external())
        .map(|r| (r.id, resolve_target(path, &r.target)))
        .collect())
}
pub fn parse_slide_part(archive: &PackageArchive, path: &str) -> Result<(Slide, Theme), String> {
    let xml = archive
        .read_text(path)?
        .ok_or_else(|| format!("{path} is missing"))?;
    let chain = archive.resolve_slide_chain(path)?;
    let part = |p: Option<&str>| {
        p.map(|s| archive.read_text(s))
            .transpose()
            .map(Option::flatten)
    };
    let layout_xml = part(chain.layout_path.as_deref())?;
    let master_xml = part(chain.master_path.as_deref())?;
    let theme_xml = part(chain.theme_path.as_deref())?;
    let root = parse_xml(xml)?;
    let layout = layout_xml.map(parse_xml).transpose()?;
    let master = master_xml.map(parse_xml).transpose()?;
    let theme_root = theme_xml.map(parse_xml).transpose()?;
    let theme = parse_theme(theme_xml)?;
    let colors = mapped_colors([Some(&root), layout.as_ref(), master.as_ref()], &theme);
    let bg = background(
        archive,
        [
            Some((&root, path)),
            layout.as_ref().zip(chain.layout_path.as_deref()),
            master.as_ref().zip(chain.master_path.as_deref()),
        ],
        theme_root.as_ref().zip(chain.theme_path.as_deref()),
        &colors,
    )?;
    let mut slide = parse_slide(
        xml,
        path,
        &colors,
        &internal_targets(archive, path)?,
        archive,
        bg,
    )?;
    slide.hidden = off(root.attr("show"));
    slide.name = string(root.child("p:cSld").and_then(|c| c.attr("name")));
    if let Some(tr) = root.child("p:transition") {
        if let Some(effect) = tr
            .tags()
            .next()
            .filter(|c| !matches!(local(&c.name), "sndAc" | "extLst"))
        {
            let mut props = IndexMap::new();
            props.insert("effect".into(), local(&effect.name).into());
            props.insert("speed".into(), tr.attr("spd").unwrap_or("fast").into());
            if let Some(v) = effect.attr("dir") {
                props.insert("direction".into(), v.into());
            }
            slide.transition = Some(props)
        }
    }
    for e in &mut slide.elements {
        inherit(e, layout.as_ref(), master.as_ref(), &colors, true)?
    }
    if !off(root.attr("showMasterSp")) {
        for (i, part) in [
            chain.master_path.as_deref().zip(master_xml),
            chain.layout_path.as_deref().zip(layout_xml),
        ]
        .into_iter()
        .enumerate()
        {
            let Some((path, xml)) = part else { continue };
            if i == 0 && layout.as_ref().is_some_and(|n| off(n.attr("showMasterSp"))) {
                continue;
            }
            let inherited = parse_slide(
                xml,
                path,
                &colors,
                &internal_targets(archive, path)?,
                archive,
                None,
            )?;
            let mut drawings = vec![];
            for e in inherited.elements {
                let n = x::parse_fragment(&e.anchor.original_xml, &e.anchor.namespaces)?;
                if !n.tags().any(|c| c.path("p:nvPr/p:ph").is_some()) {
                    drawings.push(e)
                }
            }
            if !drawings.is_empty() {
                slide.inherited_drawings.push((path.to_owned(), drawings))
            }
        }
    }
    Ok((slide, theme))
}
pub fn parse_deck(archive: &PackageArchive) -> Result<Deck, String> {
    let (size, paths) = archive.read_presentation()?;
    let mut deck = Deck {
        size,
        ..Default::default()
    };
    for path in paths {
        let (slide, theme) = parse_slide_part(archive, &path)?;
        if deck.slides.is_empty() {
            deck.theme = theme
        }
        deck.slides.push(slide)
    }
    Ok(deck)
}
