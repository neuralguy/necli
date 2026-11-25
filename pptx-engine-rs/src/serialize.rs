use crate::xml::{self, attr, esc, number, str_};
use serde_json::{json, Value};
fn float(v: &Value, key: &str, d: f64) -> f64 {
    v[key].as_f64().unwrap_or(d)
}
pub(crate) fn col(color: &str) -> String {
    let raw = color.trim_start_matches('#');
    let val = if raw.len() >= 6 { &raw[..6] } else { "000000" };
    if raw.len() >= 8 {
        let opacity = u32::from_str_radix(&raw[6..8], 16).unwrap_or(255) as f64 / 255.0;
        return format!(
            "<a:srgbClr val=\"{}\"><a:alpha val=\"{}\"/></a:srgbClr>",
            attr(&val.to_uppercase()),
            (opacity * 100000.0).round() as i64
        );
    }
    format!("<a:srgbClr val=\"{}\"/>", attr(&val.to_uppercase()))
}
pub fn fill(f: &Value) -> Result<String, String> {
    match f["type"].as_str().unwrap_or("none") {
        "none" => Ok("<a:noFill/>".into()),
        "solid" => Ok(format!(
            "<a:solidFill>{}</a:solidFill>",
            col(f["color"].as_str().unwrap_or("#000000"))
        )),
        "gradient" => {
            let mut stops = String::new();
            for stop in f["stops"].as_array().into_iter().flatten() {
                stops.push_str(&format!(
                    "<a:gs pos=\"{}\">{}</a:gs>",
                    (float(stop, "pos", 0.0) * 100000.0).round() as i64,
                    col(stop["color"].as_str().unwrap_or("#000000"))
                ));
            }
            let angle = (float(f, "angle", 0.0) * 60000.0).round() as i64;
            let shape = if let Some(path) = f["path"].as_str() {
                format!("<a:path path=\"{}\"/>", attr(path))
            } else {
                format!("<a:lin ang=\"{angle}\" scaled=\"1\"/>")
            };
            Ok(format!(
                "<a:gradFill rotWithShape=\"1\"><a:gsLst>{stops}</a:gsLst>{shape}</a:gradFill>"
            ))
        }
        "pattern" => Ok(format!(
            "<a:pattFill prst=\"{}\"><a:fgClr>{}</a:fgClr><a:bgClr>{}</a:bgClr></a:pattFill>",
            attr(f["preset"].as_str().unwrap_or("pct5")),
            col(f["fg"].as_str().unwrap_or("#000000")),
            col(f["bg"].as_str().unwrap_or("#000000"))
        )),
        "image" => {
            let rid = f["rel_id"].as_str().ok_or("image fill missing rel_id")?;
            Ok(format!("<a:blipFill><a:blip r:embed=\"{}\"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>",attr(rid)))
        }
        other => Err(format!("unsupported fill type: {other}")),
    }
}
fn stroke(stroke: &Value) -> Result<String, String> {
    if !stroke.is_object() {
        return Ok("<a:ln><a:noFill/></a:ln>".into());
    }
    let width = stroke["width"].as_f64().unwrap_or(12700.0);
    let w = width.round() as i64;
    let cap = stroke["cap"]
        .as_str()
        .map_or(String::new(), |c| format!(" cap=\"{}\"", attr(c)));
    let line_fill = fill(&stroke["fill"])?;
    let dash = stroke["dash"].as_str().map_or(String::new(), |s| {
        format!("<a:prstDash val=\"{}\"/>", attr(s))
    });
    let mut ends = String::new();
    for (key, tag) in [("head_end", "headEnd"), ("tail_end", "tailEnd")] {
        if let Some(end) = stroke[key].as_object() {
            let mut props = format!(
                " type=\"{}\"",
                attr(end.get("type").and_then(Value::as_str).unwrap_or("none"))
            );
            for key in ["w", "len"] {
                if let Some(s) = end.get(key).and_then(Value::as_str) {
                    props.push_str(&format!(" {key}=\"{}\"", attr(s)))
                }
            }
            ends.push_str(&format!("<a:{tag}{props}/>"));
        }
    }
    Ok(format!(
        "<a:ln w=\"{w}\"{cap}>{line_fill}{dash}{ends}</a:ln>"
    ))
}
fn run(run: &Value) -> String {
    let mut attrs = String::new();
    for (key, xml_key, value) in [
        ("bold", "b", "1"),
        ("italic", "i", "1"),
        ("underline", "u", "sng"),
        ("strike", "strike", "sngStrike"),
    ] {
        if xml::truthy(&run[key]) {
            attrs.push_str(&format!(" {xml_key}=\"{value}\""))
        }
    }
    for (key, xml_key, scale) in [
        ("font_size", "sz", 100.0),
        ("baseline", "baseline", 1000.0),
        ("letter_spacing", "spc", 100.0),
    ] {
        if let Some(val) = run[key].as_f64() {
            attrs.push_str(&format!(" {xml_key}=\"{}\"", (val * scale).round() as i64))
        }
    }
    let mut props = String::new();
    if let Some(name) = run["font_family"].as_str() {
        props.push_str(&format!("<a:latin typeface=\"{}\"/>", attr(name)))
    }
    if let Some(color) = run["color"].as_str() {
        props.push_str(&format!("<a:solidFill>{}</a:solidFill>", col(color)))
    }
    if let Some(rid) = run["hyperlink"].as_str() {
        props.push_str(&format!("<a:hlinkClick r:id=\"{}\"/>", attr(rid)))
    }
    let props = if attrs.is_empty() && props.is_empty() {
        "<a:rPr/>".into()
    } else {
        format!("<a:rPr{attrs}>{props}</a:rPr>")
    };
    let text = esc(run["text"].as_str().unwrap_or(""));
    if let Some(field) = run["field"].as_str() {
        return format!("<a:fld type=\"{}\" id=\"{{00000000-0000-0000-0000-000000000000}}\">{props}<a:t>{text}</a:t></a:fld>",attr(field));
    }
    format!("<a:r>{props}<a:t>{text}</a:t></a:r>")
}
fn paragraph(p: &Value) -> String {
    let mut attrs = String::new();
    let mut extras = String::new();
    if let Some(align) = p["align"].as_str() {
        let name = match align {
            "left" => "l",
            "center" => "ctr",
            "right" => "r",
            "justify" => "just",
            other => other,
        };
        attrs.push_str(&format!(" algn=\"{}\"", attr(name)));
    }
    for (key, xml_key) in [("level", "lvl"), ("mar_l", "marL"), ("indent", "indent")] {
        if let Some(n) = p[key].as_i64() {
            attrs.push_str(&format!(" {xml_key}=\"{n}\""))
        }
    }
    for (key, parent, element, scale) in [
        ("line_height", "lnSpc", "spcPct", 1000.0),
        ("line_exact", "lnSpc", "spcPts", 100.0),
        ("space_before", "spcBef", "spcPts", 100.0),
        ("space_after", "spcAft", "spcPts", 100.0),
    ] {
        if key == "line_exact" && p["line_height"].is_number() {
            continue;
        }
        if let Some(val) = p[key].as_f64() {
            extras.push_str(&format!(
                "<a:{parent}><a:{element} val=\"{}\"/></a:{parent}>",
                (val * scale).round() as i64
            ));
        }
    }
    if p["bullet"].is_object() {
        let bu = &p["bullet"];
        extras.push_str(&match bu["type"].as_str().unwrap_or("char") {
            "none" => "<a:buNone/>".into(),
            "number" => format!(
                "<a:buAutoNum type=\"{}\"/>",
                attr(bu["num_type"].as_str().unwrap_or("arabicPeriod"))
            ),
            _ => format!(
                "<a:buChar char=\"{}\"/>",
                attr(bu["char"].as_str().unwrap_or("•"))
            ),
        });
    }
    let ppr = if attrs.is_empty() && extras.is_empty() {
        String::new()
    } else {
        format!("<a:pPr{attrs}>{extras}</a:pPr>")
    };
    let runs = p["runs"]
        .as_array()
        .map(|runs| runs.iter().map(run).collect::<String>())
        .unwrap_or_default();
    format!("<a:p>{ppr}{runs}<a:endParaRPr/></a:p>")
}
fn text_xml(data: &Value) -> String {
    if !data.is_object() {
        return String::new();
    }
    let ins = &data["insets"];
    let l = number(ins, "l", 91440);
    let r = number(ins, "r", 91440);
    let t = number(ins, "t", 45720);
    let b = number(ins, "b", 45720);
    let anchor = match data["anchor"].as_str() {
        Some("middle") => "ctr",
        Some("bottom") => "b",
        _ => "t",
    };
    let wrap = if data["wrap"] == false {
        "none"
    } else {
        "square"
    };
    let fit = match data["autofit"].as_str() {
        Some("shrink") => format!(
            "<a:normAutofit fontScale=\"{}\"/>",
            (float(data, "font_scale", 1.0) * 100000.0).round() as i64
        ),
        Some("resize") => "<a:spAutoFit/>".into(),
        _ => "<a:noAutofit/>".into(),
    };
    let paras = data["paragraphs"]
        .as_array()
        .map(|ps| ps.iter().map(paragraph).collect::<String>())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| paragraph(&json!({"runs":[{"text":""}]})));
    format!("<p:txBody><a:bodyPr lIns=\"{l}\" tIns=\"{t}\" rIns=\"{r}\" bIns=\"{b}\" anchor=\"{anchor}\" wrap=\"{wrap}\">{fit}</a:bodyPr><a:lstStyle/>{paras}</p:txBody>")
}
/// Matches Element.is_dirty in the Python engine, including nested groups.
pub fn is_dirty(element: &Value) -> bool {
    element["dirty"] == true
        || element["children"]
            .as_array()
            .is_some_and(|children| children.iter().any(is_dirty))
}

pub fn element(element: &Value) -> Result<String, String> {
    if !is_dirty(element)
        && element["anchor"]["original_xml"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
    {
        return Ok(str_(&element["anchor"], "original_xml", ""));
    }
    let kind = element["type"].as_str().ok_or("element.type required")?;
    let id = element["id"].as_str().ok_or("element.id required")?;
    let name = attr(element["name"].as_str().unwrap_or(kind));
    let desc = element["descr"]
        .as_str()
        .map_or(String::new(), |s| format!(" descr=\"{}\"", attr(s)));
    let transform = xml::xfrm(&element["transform"], &element["child_offset"]);
    let nvid = format!("<p:cNvPr id=\"{}\" name=\"{name}\"{desc}/>", attr(id));
    match kind {
        "text" | "shape" => {
            let geometry = attr(element["preset_geometry"].as_str().unwrap_or("rect"));
            let mut guides = String::new();
            if let Some(adjust) = element["adjust"].as_object() {
                for (name, value) in adjust {
                    guides.push_str(&format!(
                        "<a:gd name=\"{}\" fmla=\"val {}\"/>",
                        attr(name),
                        value.as_i64().unwrap_or(0)
                    ));
                }
            }
            let props=format!("<p:spPr>{transform}<a:prstGeom prst=\"{geometry}\"><a:avLst>{guides}</a:avLst></a:prstGeom>{}{}</p:spPr>",
                fill(&element["fill"])?,stroke(&element["stroke"])?);
            let ph = element["placeholder"]
                .as_str()
                .map_or(String::new(), |s| format!("<p:ph type=\"{}\"/>", attr(s)));
            let textbox = if kind == "text" { "1" } else { "0" };
            Ok(format!("<p:sp><p:nvSpPr>{nvid}<p:cNvSpPr txBox=\"{textbox}\"/><p:nvPr>{ph}</p:nvPr></p:nvSpPr>{props}{}</p:sp>",text_xml(&element["text"])))
        }
        "picture" => {
            let rel = element["media_r_id"]
                .as_str()
                .map_or(String::new(), |s| format!(" r:embed=\"{}\"", attr(s)));
            let crop = element["src_rect"].as_object().map_or(String::new(), |m| {
                let mut buf = String::new();
                for key in ["l", "t", "r", "b"] {
                    if let Some(v) = m.get(key).and_then(Value::as_f64) {
                        buf.push_str(&format!(" {key}=\"{}\"", (v * 100000.0).round() as i64))
                    }
                }
                format!("<a:srcRect{buf}/>")
            });
            let opacity =
                element["opacity"]
                    .as_f64()
                    .filter(|v| *v < 0.999)
                    .map_or(String::new(), |v| {
                        format!(
                            "<a:alphaModFix amt=\"{}\"/>",
                            (v.clamp(0.0, 1.0) * 100000.0).round() as i64
                        )
                    });
            let geo = attr(element["preset_geometry"].as_str().unwrap_or("rect"));
            Ok(format!("<p:pic><p:nvPicPr>{nvid}<p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip{rel}>{opacity}</a:blip>{crop}<a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr>{transform}<a:prstGeom prst=\"{geo}\"><a:avLst/></a:prstGeom>{}{}</p:spPr></p:pic>",
                fill(&element["fill"])?,stroke(&element["stroke"])?))
        }
        "group" => {
            let children = element["children"]
                .as_array()
                .ok_or("group children missing")?
                .iter()
                .map(self::element)
                .collect::<Result<String, String>>()?;
            Ok(format!("<p:grpSp><p:nvGrpSpPr>{nvid}<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>{transform}</p:grpSpPr>{children}</p:grpSp>"))
        }
        "table" => {
            let widths = element["col_widths"]
                .as_array()
                .ok_or("table col_widths missing")?;
            let heights = element["row_heights"]
                .as_array()
                .ok_or("table row_heights missing")?;
            let grid = widths
                .iter()
                .map(|w| format!("<a:gridCol w=\"{}\"/>", w.as_i64().unwrap_or(1).max(1)))
                .collect::<String>();
            let mut rows = String::new();
            for (i, height) in heights.iter().enumerate() {
                let mut cells = String::new();
                for j in 0..widths.len() {
                    let cell = &element["rows"][i][j];
                    let mut attrs = String::new();
                    for (source, key) in [("grid_span", "gridSpan"), ("row_span", "rowSpan")] {
                        if let Some(span) = cell[source].as_i64().filter(|s| *s > 1) {
                            attrs.push_str(&format!(" {key}=\"{span}\""))
                        }
                    }
                    if cell["merged"] == true {
                        attrs.push_str(" hMerge=\"1\"")
                    }
                    let text = if cell["text"].is_null() {
                        text_xml(&xml::text_body(""))
                    } else {
                        text_xml(&cell["text"])
                    };
                    let text = text
                        .replace("<p:txBody>", "<a:txBody>")
                        .replace("</p:txBody>", "</a:txBody>");
                    let fill = if cell["fill"].is_object() {
                        self::fill(&cell["fill"])?
                    } else {
                        String::new()
                    };
                    cells.push_str(&format!(
                        "<a:tc{attrs}>{text}<a:tcPr>{fill}</a:tcPr></a:tc>"
                    ));
                }
                rows.push_str(&format!(
                    "<a:tr h=\"{}\">{cells}</a:tr>",
                    height.as_i64().unwrap_or(1).max(1)
                ));
            }
            let offset = &element["transform"]["offset"];
            let x = number(offset, "x", 0);
            let y = number(offset, "y", 0);
            let cx = number(offset, "cx", 0);
            let cy = number(offset, "cy", 0);
            Ok(format!("<p:graphicFrame><p:nvGraphicFramePr>{nvid}<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x=\"{x}\" y=\"{y}\"/><a:ext cx=\"{cx}\" cy=\"{cy}\"/></p:xfrm><a:graphic><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/table\"><a:tbl><a:tblPr firstRow=\"1\" bandRow=\"1\"/><a:tblGrid>{grid}</a:tblGrid>{rows}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"))
        }
        "chart" | "passthrough" => element["anchor"]["original_xml"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .ok_or("cannot serialize unknown modified element".into()),
        other => Err(format!("unhandled PPTX element type: {other}")),
    }
}
pub fn slide(slide: &Value) -> Result<String, String> {
    let mut xml = str_(slide, "body_prefix", "");
    for element in slide["elements"]
        .as_array()
        .ok_or("slide.elements missing")?
    {
        xml.push_str(&self::element(element)?);
        xml.push_str(element["anchor"]["gap_after"].as_str().unwrap_or(""));
    }
    xml.push_str(slide["body_suffix"].as_str().unwrap_or(""));
    Ok(xml)
}
