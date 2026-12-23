use super::{
    archive::PackageArchive,
    constants::{A_NS, P_NS, R_NS},
    models::{Deck, Element, Slide},
    parser::parse_deck,
};
use indexmap::IndexMap;
use serde_json::Value;
pub const XML_DECL: &str = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n";
const _BLANK_SP_TREE_XML: &str = r###"<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree>"###;
pub fn blank_slide_xml() -> String {
    format!(
        r###"{XML_DECL}<p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"###
    )
}
pub fn blank_entries(width: i64, height: i64) -> IndexMap<String, Vec<u8>> {
    let content = format!(
        r###"{XML_DECL}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/><Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/><Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/><Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/><Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>"###
    );
    let root_rels = format!(
        r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/></Relationships>"###
    );
    let presentation = format!(
        r###"{XML_DECL}<p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst><p:sldSz cx="{width}" cy="{height}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>"###
    );
    let presentation_rels = format!(
        r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/></Relationships>"###
    );
    let layout = format!(
        r###"{XML_DECL}<p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type="blank"><p:cSld name="Blank">{_BLANK_SP_TREE_XML}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"###
    );
    let master = format!(
        r###"{XML_DECL}<p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"><p:cSld>{_BLANK_SP_TREE_XML}</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>"###
    );
    let fill_styles = r###"<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>"###;
    let line_styles = [6350, 12700, 19050]
        .into_iter()
        .map(|width| format!(r#"<a:ln w="{width}">{fill_styles}<a:prstDash val="solid"/></a:ln>"#))
        .collect::<String>();
    let theme = format!(
        r###"{XML_DECL}<a:theme xmlns:a="{A_NS}" name="Office"><a:themeElements><a:clrScheme name="Office"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1><a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="44546A"/></a:dk2><a:lt2><a:srgbClr val="E7E6E6"/></a:lt2><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="ED7D31"/></a:accent2><a:accent3><a:srgbClr val="A5A5A5"/></a:accent3><a:accent4><a:srgbClr val="FFC000"/></a:accent4><a:accent5><a:srgbClr val="5B9BD5"/></a:accent5><a:accent6><a:srgbClr val="70AD47"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme><a:fontScheme name="Office"><a:majorFont><a:latin typeface="Aptos Display"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Aptos"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst>{fill_styles}{fill_styles}{fill_styles}</a:fillStyleLst><a:lnStyleLst>{line_styles}</a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst>{fill_styles}{fill_styles}{fill_styles}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"###
    );
    let mut entries = IndexMap::new();
    entries.insert("[Content_Types].xml".into(), content.into_bytes());
    entries.insert("_rels/.rels".into(), root_rels.into_bytes());
    entries.insert("ppt/presentation.xml".into(), presentation.into_bytes());
    entries.insert(
        "ppt/_rels/presentation.xml.rels".into(),
        presentation_rels.into_bytes(),
    );
    entries.insert(
        "ppt/slides/slide1.xml".into(),
        blank_slide_xml().into_bytes(),
    );
    entries.insert("ppt/slides/_rels/slide1.xml.rels".into(),format!(r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>"###).into_bytes());
    entries.insert(
        "ppt/slideLayouts/slideLayout1.xml".into(),
        layout.into_bytes(),
    );
    entries.insert("ppt/slideLayouts/_rels/slideLayout1.xml.rels".into(),format!(r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>"###).into_bytes());
    entries.insert(
        "ppt/slideMasters/slideMaster1.xml".into(),
        master.into_bytes(),
    );
    entries.insert("ppt/slideMasters/_rels/slideMaster1.xml.rels".into(),format!(r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/></Relationships>"###).into_bytes());
    entries.insert("ppt/theme/theme1.xml".into(), theme.into_bytes());
    entries
}
#[derive(Debug, Clone)]
pub struct PptxDocument {
    pub archive: PackageArchive,
    pub deck: Deck,
}
pub fn walk(elements: &[Element]) -> Vec<&Element> {
    fn collect<'a>(elements: &'a [Element], out: &mut Vec<&'a Element>) {
        for e in elements {
            out.push(e);
            collect(&e.children, out)
        }
    }
    let mut out = vec![];
    collect(elements, &mut out);
    out
}
impl PptxDocument {
    pub fn open_bytes(data: &[u8]) -> Result<Self, String> {
        let archive = PackageArchive::open(data)?;
        let deck = parse_deck(&archive)?;
        Ok(Self { archive, deck })
    }
    pub fn create_blank(width_emu: i64, height_emu: i64) -> Result<Self, String> {
        let archive = PackageArchive::new(blank_entries(width_emu, height_emu));
        let deck = parse_deck(&archive)?;
        Ok(Self { archive, deck })
    }
    pub fn to_model(&self) -> Value {
        serde_json::to_value(&self.deck).expect("serializable presentation model")
    }
    pub fn slide(&self, index: usize) -> Result<&Slide, String> {
        if self.deck.slides.is_empty() {
            return Err("presentation has no slides".into());
        }
        self.deck.slides.get(index).ok_or_else(|| {
            format!(
                "slide_index {index} is outside [0, {}]",
                self.deck.slides.len() - 1
            )
        })
    }
    pub fn require_element(&self, index: usize, id: &str) -> Result<&Element, String> {
        walk(&self.slide(index)?.elements)
            .into_iter()
            .find(|e| e.id == id)
            .ok_or_else(|| format!("element {id} was not found on slide {index}"))
    }
}
impl PptxDocument {
    pub fn set_speaker_notes(&mut self, slide_index: usize, text: &str) -> Result<(), String> {
        let path = self.slide(slide_index)?.path.clone();
        super::notes::write_notes(&mut self.archive, &path, text)
    }
}

use super::{
    constants::C_NS,
    models::{EmuRect, Paragraph, TextBody, TextRun, Transform},
    xmlutil::{close_start, parse_xml, xml_escape_attr as attr, xml_escape_text as esc},
};
use crate::core::model_mapper::value_text;
use serde_json::json;
const NS_DECL: &str = r#"xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships""#;
fn xfrm_xml(t: &Transform, children: Option<&EmuRect>) -> String {
    let mut attrs = String::new();
    if t.rot != 0 {
        attrs += &format!(r#" rot="{}""#, t.rot)
    }
    if t.flip_h {
        attrs += r#" flipH="1""#
    }
    if t.flip_v {
        attrs += r#" flipV="1""#
    }
    let r = &t.offset;
    let child = children
        .map(|r| {
            format!(
                r#"<a:chOff x="{}" y="{}"/><a:chExt cx="{}" cy="{}"/>"#,
                r.x, r.y, r.cx, r.cy
            )
        })
        .unwrap_or_default();
    format!(
        r#"<a:xfrm{attrs}><a:off x="{}" y="{}"/><a:ext cx="{}" cy="{}"/>{child}</a:xfrm>"#,
        r.x, r.y, r.cx, r.cy
    )
}
pub fn colour_xml(color: Option<&str>) -> Result<String, String> {
    let color = color.filter(|s| !s.is_empty()).unwrap_or("000000");
    let value = color.strip_prefix('#').unwrap_or(color);
    if !matches!(value.len(), 6 | 8) || !value.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err("color must be a six- or eight-digit hexadecimal value".into());
    }
    let rgb = value[..6].to_ascii_uppercase();
    if value.len() == 6 {
        return Ok(format!(r#"<a:srgbClr val="{rgb}"/>"#));
    }
    let alpha = (u8::from_str_radix(&value[6..], 16).unwrap() as f64 * 100000. / 255.)
        .round_ties_even() as i64;
    Ok(format!(
        r#"<a:srgbClr val="{rgb}"><a:alpha val="{alpha}"/></a:srgbClr>"#
    ))
}
pub fn fill_xml(fill: &Value) -> Result<String, String> {
    if fill.is_null() || fill.as_object().is_some_and(|o| o.is_empty()) {
        return Ok("<a:noFill/>".into());
    }
    Ok(match fill["type"].as_str().unwrap_or("") {
        "none" => "<a:noFill/>".into(),
        "solid" => format!(
            "<a:solidFill>{}</a:solidFill>",
            colour_xml(fill["color"].as_str())?
        ),
        "gradient" => {
            let mut stops = String::new();
            for stop in fill["stops"].as_array().into_iter().flatten() {
                let pos = (stop["pos"].as_f64().unwrap_or(0.).clamp(0., 1.) * 100000.)
                    .round_ties_even() as i64;
                stops += &format!(
                    r#"<a:gs pos="{pos}">{}</a:gs>"#,
                    colour_xml(stop["color"].as_str())?
                );
            }
            let angle = ((fill["angle"].as_f64().unwrap_or(0.) * 60000.).round_ties_even() as i64)
                .rem_euclid(21600000);
            let path = fill["path"]
                .as_str()
                .map(|p| format!(r#"<a:path path="{}"><a:fillToRect/></a:path>"#, attr(p)))
                .unwrap_or_else(|| format!(r#"<a:lin ang="{angle}" scaled="1"/>"#));
            format!(r#"<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst>{path}</a:gradFill>"#)
        }
        "pattern" => format!(
            r#"<a:pattFill prst="{}"><a:fgClr>{}</a:fgClr><a:bgClr>{}</a:bgClr></a:pattFill>"#,
            attr(fill["preset"].as_str().unwrap_or("pct5")),
            colour_xml(fill["fg"].as_str())?,
            colour_xml(fill["bg"].as_str())?
        ),
        "image" => format!(
            r#"<a:blipFill><a:blip r:embed="{}"/><a:stretch><a:fillRect/></a:stretch></a:blipFill>"#,
            attr(
                fill["rel_id"]
                    .as_str()
                    .ok_or("image fill relationship is missing")?
            )
        ),
        name => return Err(format!("unsupported fill type: {name}")),
    })
}
fn stroke_xml(stroke: &Value) -> Result<String, String> {
    if stroke.is_null() || stroke.as_object().is_some_and(|o| o.is_empty()) {
        return Ok("<a:ln><a:noFill/></a:ln>".into());
    }
    let width = stroke["width"].as_i64().unwrap_or(12700);
    let cap = stroke["cap"]
        .as_str()
        .map(|s| format!(r#" cap="{}""#, attr(s)))
        .unwrap_or_default();
    let dash = stroke["dash"]
        .as_str()
        .map(|s| format!(r#"<a:prstDash val="{}"/>"#, attr(s)))
        .unwrap_or_default();
    let mut ends = String::new();
    for (key, name) in [("head_end", "headEnd"), ("tail_end", "tailEnd")] {
        let end = &stroke[key];
        if !end.is_object() {
            continue;
        }
        ends += &format!(
            r#"<a:{name} type="{}""#,
            attr(end["type"].as_str().unwrap_or("none"))
        );
        for k in ["w", "len"] {
            if let Some(v) = end[k].as_str() {
                ends += &format!(r#" {k}="{}""#, attr(v))
            }
        }
        ends += "/>";
    }
    Ok(format!(
        r#"<a:ln w="{width}"{cap}>{}{dash}{ends}</a:ln>"#,
        fill_xml(&stroke["fill"])?
    ))
}
fn run_xml(r: &TextRun) -> Result<String, String> {
    let mut a = String::new();
    for (key, v, yes, no) in [
        ("b", r.bold, "1", "0"),
        ("i", r.italic, "1", "0"),
        ("u", r.underline, "sng", "none"),
        ("strike", r.strike, "sngStrike", "noStrike"),
    ] {
        if let Some(v) = v {
            a += &format!(r#" {key}="{}""#, if v { yes } else { no })
        }
    }
    for (key, v, f) in [
        ("sz", r.font_size, 100.),
        ("baseline", r.baseline, 100000.),
        ("spc", r.letter_spacing, 100.),
    ] {
        if let Some(v) = v {
            a += &format!(r#" {key}="{}""#, (v * f).round_ties_even() as i64)
        }
    }
    let mut props = String::new();
    if let Some(color) = r.color.as_deref() {
        props += &format!("<a:solidFill>{}</a:solidFill>", colour_xml(Some(color))?)
    }
    if let Some(font) = &r.font_family {
        props += &format!(r#"<a:latin typeface="{}"/>"#, attr(font))
    }
    if r.hyperlink.is_some() || r.hyperlink_action.is_some() {
        props += "<a:hlinkClick";
        for (k, v) in [("r:id", &r.hyperlink), ("action", &r.hyperlink_action)] {
            if let Some(s) = v {
                props += &format!(r#" {k}="{}""#, attr(s))
            }
        }
        props += "/>";
    }
    let pr = if a.is_empty() && props.is_empty() {
        "<a:rPr/>".into()
    } else {
        format!("<a:rPr{a}>{props}</a:rPr>")
    };
    if let Some(field) = &r.field {
        return Ok(format!(
            r#"<a:fld type="{}" id="{{00000000-0000-0000-0000-000000000000}}">{pr}<a:t>{}</a:t></a:fld>"#,
            attr(field),
            esc(&r.text)
        ));
    }
    Ok(r.text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|s| format!(r#"<a:r xmlns:a="{A_NS}">{pr}<a:t>{}</a:t></a:r>"#, esc(s)))
        .collect::<Vec<_>>()
        .join(&format!(r#"<a:br xmlns:a="{A_NS}">{pr}</a:br>"#)))
}
fn paragraph_xml(p: &Paragraph) -> Result<String, String> {
    let mut a = String::new();
    if let Some(s) = p.align.as_deref() {
        a += &format!(
            r#" algn="{}""#,
            attr(match s {
                "left" => "l",
                "center" => "ctr",
                "right" => "r",
                "justify" => "just",
                _ => s,
            })
        )
    }
    for (k, v) in [("lvl", p.level), ("marL", p.mar_l), ("indent", p.indent)] {
        if let Some(v) = v {
            a += &format!(r#" {k}="{v}""#)
        }
    }
    let mut extra = String::new();
    for (tag, unit, n, factor) in [
        ("lnSpc", "spcPct", p.line_height, 1000.),
        (
            "lnSpc",
            "spcPts",
            p.line_exact.filter(|_| p.line_height.is_none()),
            100.,
        ),
        ("spcBef", "spcPts", p.space_before, 100.),
        ("spcAft", "spcPts", p.space_after, 100.),
    ] {
        if let Some(n) = n {
            extra += &format!(
                r#"<a:{tag}><a:{unit} val="{}"/></a:{tag}>"#,
                (n * factor).round_ties_even() as i64
            )
        }
    }
    if let Some(b) = &p.bullet {
        extra += &match b.get("type").and_then(Value::as_str) {
            Some("none") => "<a:buNone/>".to_string(),
            Some("number") => format!(
                r#"<a:buAutoNum type="{}"/>"#,
                attr(
                    b.get("num_type")
                        .and_then(Value::as_str)
                        .unwrap_or("arabicPeriod")
                )
            ),
            _ => format!(
                r#"<a:buChar char="{}"/>"#,
                attr(b.get("char").and_then(Value::as_str).unwrap_or("•"))
            ),
        }
    }
    let pr = if a.is_empty() && extra.is_empty() {
        String::new()
    } else {
        format!("<a:pPr{a}>{extra}</a:pPr>")
    };
    let runs = p.runs.iter().map(run_xml).collect::<Result<String, _>>()?;
    Ok(format!("<a:p>{pr}{runs}<a:endParaRPr/></a:p>"))
}
fn single_text(text: &str) -> TextBody {
    TextBody {
        paragraphs: vec![Paragraph {
            runs: vec![TextRun {
                text: text.into(),
                ..Default::default()
            }],
            ..Default::default()
        }],
        ..Default::default()
    }
}
fn text_xml(body: Option<&TextBody>) -> Result<String, String> {
    let Some(b) = body else {
        return Ok(String::new());
    };
    let mut props = "<a:bodyPr".to_owned();
    for (k, n) in [("l", 91440), ("t", 45720), ("r", 91440), ("b", 45720)] {
        props += &format!(
            r#" {k}Ins="{}""#,
            b.insets
                .as_ref()
                .and_then(|v| v.get(k).copied())
                .unwrap_or(n)
        )
    }
    props += &format!(
        r#" anchor="{}""#,
        match b.anchor.as_deref() {
            Some("middle") => "ctr",
            Some("bottom") => "b",
            _ => "t",
        }
    );
    if let Some(w) = b.wrap {
        props += &format!(r#" wrap="{}""#, if w { "square" } else { "none" })
    }
    props += ">";
    props += &match b.autofit.as_deref() {
        Some("shrink") => format!(
            r#"<a:normAutofit fontScale="{}"/>"#,
            (b.font_scale.unwrap_or(1.) * 100000.).round_ties_even() as i64
        ),
        Some("resize") => "<a:spAutoFit/>".to_owned(),
        _ => "<a:noAutofit/>".to_owned(),
    };
    let paragraphs = if b.paragraphs.is_empty() {
        paragraph_xml(&single_text("").paragraphs[0])?
    } else {
        b.paragraphs
            .iter()
            .map(paragraph_xml)
            .collect::<Result<String, _>>()?
    };
    Ok(format!(
        "<p:txBody>{props}</a:bodyPr><a:lstStyle/>{paragraphs}</p:txBody>"
    ))
}
fn table_xml(e: &Element, nv: &str) -> Result<String, String> {
    let grid = e
        .col_widths
        .iter()
        .map(|w| format!(r#"<a:gridCol w="{}"/>"#, (*w).max(1)))
        .collect::<String>();
    let mut rows = String::new();
    let mut continuations = std::collections::BTreeMap::<(usize, usize), (bool, bool)>::new();
    for (ri, h) in e.row_heights.iter().enumerate() {
        rows += &format!(r#"<a:tr h="{}">"#, (*h).max(1));
        for ci in 0..e.col_widths.len() {
            let cell = json!(e.rows.get(ri).and_then(|r| r.get(ci)));
            let mut a = String::new();
            let span = cell["grid_span"].as_u64().unwrap_or(1) as usize;
            let height = cell["row_span"].as_u64().unwrap_or(1) as usize;
            if span > 1 {
                a += &format!(r#" gridSpan="{span}""#)
            }
            if height > 1 {
                a += &format!(r#" rowSpan="{height}""#)
            }
            if cell["h_merge"] != true && cell["v_merge"] != true {
                for y in ri..ri.saturating_add(height).min(e.row_heights.len()) {
                    for x in ci..ci.saturating_add(span).min(e.col_widths.len()) {
                        let c = continuations.entry((y, x)).or_default();
                        c.0 |= x != ci;
                        c.1 |= y != ri;
                    }
                }
            }
            let (hm, vm) = continuations.get(&(ri, ci)).copied().unwrap_or_default();
            if hm || cell["h_merge"] == true {
                a += r#" hMerge="1""#
            }
            if vm || cell["v_merge"] == true {
                a += r#" vMerge="1""#
            }
            let fill = if cell["fill"].is_null() {
                String::new()
            } else {
                fill_xml(&cell["fill"])?
            };
            let body = serde_json::from_value::<TextBody>(cell["text"].clone())
                .unwrap_or_else(|_| single_text(""));
            let x = text_xml(Some(&body))?.replace("p:txBody", "a:txBody");
            rows += &format!("<a:tc{a}>{x}<a:tcPr>{fill}</a:tcPr></a:tc>")
        }
        rows += "</a:tr>";
    }
    let xf = xfrm_xml(&e.transform, None).replace("a:xfrm", "p:xfrm");
    Ok(format!(
        r#"<p:graphicFrame {NS_DECL}><p:nvGraphicFramePr>{nv}<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>{xf}<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr/><a:tblGrid>{grid}</a:tblGrid>{rows}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"#
    ))
}
pub fn element_xml(e: &Element) -> Result<String, String> {
    if !e.is_dirty() && !e.anchor.original_xml.is_empty() {
        return Ok(e.anchor.original_xml.clone());
    }
    let id =
        e.id.parse::<u64>()
            .map_err(|_| format!("invalid drawing element id: {}", e.id))?;
    let name = attr(e.name.as_deref().unwrap_or(&e.r#type));
    let descr = e
        .descr
        .as_ref()
        .map(|s| format!(r#" descr="{}""#, attr(s)))
        .unwrap_or_default();
    let hyperlink = e
        .hyperlink_r_id
        .as_ref()
        .map(|id| format!(r#"<a:hlinkClick r:id="{}"/>"#, attr(id)))
        .unwrap_or_default();
    let nv = format!(r#"<p:cNvPr id="{id}" name="{name}"{descr}>{hyperlink}</p:cNvPr>"#);
    let xf = xfrm_xml(&e.transform, e.child_offset.as_ref());
    let geom = attr(e.preset_geometry.as_deref().unwrap_or("rect"));
    let fill = fill_xml(&json!(e.fill))?;
    let stroke = stroke_xml(&json!(e.stroke))?;
    Ok(match e.r#type.as_str() {
        "shape" | "text" => {
            let adjustments = e
                .adjust
                .iter()
                .map(|(k, n)| format!(r#"<a:gd name="{}" fmla="val {n}"/>"#, attr(k)))
                .collect::<String>();
            let placeholder = e
                .placeholder
                .as_ref()
                .map(|v| format!(r#"<p:ph type="{}"/>"#, attr(v)))
                .unwrap_or_default();
            let tx = u8::from(e.r#type == "text");
            let text = text_xml(e.text.as_ref())?;
            format!(
                r#"<p:sp {NS_DECL}><p:nvSpPr>{nv}<p:cNvSpPr txBox="{tx}"/><p:nvPr>{placeholder}</p:nvPr></p:nvSpPr><p:spPr>{xf}<a:prstGeom prst="{geom}"><a:avLst>{adjustments}</a:avLst></a:prstGeom>{fill}{stroke}</p:spPr>{text}</p:sp>"#
            )
        }
        "connector" => {
            let mut bindings = String::new();
            for (key, tag) in [("start", "stCxn"), ("end", "endCxn")] {
                if let Some(c) = e.connections.get(key) {
                    bindings += &format!(
                        r#"<a:{tag} id="{}" idx="{}"/>"#,
                        attr(
                            c.get("element_id")
                                .and_then(Value::as_str)
                                .ok_or("missing connector target")?
                        ),
                        c.get("site")
                            .and_then(Value::as_u64)
                            .ok_or("missing connector site")?
                    )
                }
            }
            format!(
                r#"<p:cxnSp {NS_DECL}><p:nvCxnSpPr>{nv}<p:cNvCxnSpPr>{bindings}</p:cNvCxnSpPr><p:nvPr/></p:nvCxnSpPr><p:spPr>{xf}<a:prstGeom prst="straightConnector1"><a:avLst/></a:prstGeom>{stroke}</p:spPr></p:cxnSp>"#
            )
        }
        "picture" => {
            let embed = attr(
                e.media_r_id
                    .as_deref()
                    .ok_or("picture relationship is missing")?,
            );
            let mut rect = String::new();
            if let Some(src) = &e.src_rect {
                rect += "<a:srcRect";
                for (key, v) in src {
                    if !matches!(key.as_str(), "l" | "t" | "r" | "b") {
                        return Err("invalid picture crop".into());
                    }
                    rect += &format!(r#" {key}="{}""#, (v * 100000.).round_ties_even() as i64)
                }
                rect += "/>"
            }
            let alpha = e
                .opacity
                .filter(|v| *v < 1.)
                .map(|v| {
                    format!(
                        r#"<a:alphaModFix amt="{}"/>"#,
                        (v.clamp(0., 1.) * 100000.).round_ties_even() as i64
                    )
                })
                .unwrap_or_default();
            format!(
                r#"<p:pic {NS_DECL}><p:nvPicPr>{nv}<p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="{embed}">{alpha}</a:blip>{rect}<a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr>{xf}<a:prstGeom prst="{geom}"><a:avLst/></a:prstGeom>{fill}{stroke}</p:spPr></p:pic>"#
            )
        }
        "group" => {
            let mut children = e
                .changes
                .get("leading_gap")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            for child in &e.children {
                children += &element_xml(child)?;
                children += &child.anchor.gap_after
            }
            format!(
                r#"<p:grpSp {NS_DECL}><p:nvGrpSpPr>{nv}<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr>{xf}</p:grpSpPr>{children}</p:grpSp>"#
            )
        }
        "chart" => {
            let id = attr(
                e.chart_r_id
                    .as_deref()
                    .ok_or("missing chart relationship")?,
            );
            let xf = xf.replace("a:xfrm", "p:xfrm");
            format!(
                r#"<p:graphicFrame {NS_DECL}><p:nvGraphicFramePr>{nv}<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>{xf}<a:graphic><a:graphicData uri="{C_NS}"><c:chart xmlns:c="{C_NS}" r:id="{id}"/></a:graphicData></a:graphic></p:graphicFrame>"#
            )
        }
        "table" => table_xml(e, &nv)?,
        _ if !e.anchor.original_xml.is_empty() => e.anchor.original_xml.clone(),
        ty => return Err(format!("element type {ty} cannot be serialized")),
    })
}
pub(super) fn attributes(opening: &str, values: &[(&str, Option<&str>)]) -> String {
    let mut out = opening.to_owned();
    for (key, value) in values {
        let re = regex::Regex::new(&format!(
            r#"\s+{}\s*=\s*(?:"[^"]*"|'[^']*')"#,
            regex::escape(key)
        ))
        .unwrap();
        let replacement = value
            .map(|s| format!(r#" {key}="{}""#, attr(s)))
            .unwrap_or_default();
        if let Some(m) = re.find(&out) {
            out.replace_range(m.range(), &replacement)
        } else if !replacement.is_empty() {
            let end = if out.ends_with("/>") {
                out.len() - 2
            } else {
                out.len() - 1
            };
            out.insert_str(end, &replacement)
        }
    }
    out
}
fn new_element(
    slide: &Slide,
    ty: &str,
    op: &Value,
    width: i64,
    height: i64,
) -> Result<Element, String> {
    let n = walk(&slide.elements)
        .iter()
        .filter_map(|e| e.id.parse::<u64>().ok())
        .max()
        .unwrap_or(1)
        .checked_add(1)
        .ok_or("too many shapes")?;
    let t = &op["transform"];
    let transform = Transform {
        offset: EmuRect {
            x: t["x"].as_i64().unwrap_or(0),
            y: t["y"].as_i64().unwrap_or(0),
            cx: t["cx"].as_i64().unwrap_or(width),
            cy: t["cy"].as_i64().unwrap_or(height),
        },
        rot: t["rot"].as_i64().unwrap_or(0),
        flip_h: t["flip_h"] == true,
        flip_v: t["flip_v"] == true,
    };
    let name = op["name"]
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| format!("{}{} {n}", ty[..1].to_uppercase(), &ty[1..]));
    Ok(Element {
        id: n.to_string(),
        r#type: ty.into(),
        name: Some(name),
        transform,
        dirty: true,
        ..Default::default()
    })
}
const PRESENTATION: &str = "ppt/presentation.xml";
impl PptxDocument {
    pub fn to_bytes(&self) -> Result<Vec<u8>, String> {
        self.archive.to_bytes()
    }
    fn update_slide(&mut self, index: usize, xml: &str) -> Result<(), String> {
        let path = self.slide(index)?.path.clone();
        self.archive.write_text(&path, xml);
        self.deck.slides[index] = super::parser::parse_slide_part(&self.archive, &path)?.0;
        Ok(())
    }
    fn slide_xml(&self, index: usize) -> Result<String, String> {
        Ok(self
            .archive
            .read_text(&self.slide(index)?.path)?
            .ok_or("slide is missing")?
            .to_owned())
    }
    fn append_element(&mut self, index: usize, e: Element) -> Result<Element, String> {
        let mut xml = self.slide_xml(index)?;
        let root = parse_xml(&xml)?;
        let tree = root
            .path("p:cSld/p:spTree")
            .ok_or("slide spTree element is missing")?;
        let at = tree
            .child("p:extLst")
            .map(|n| n.start)
            .unwrap_or_else(|| close_start(&xml, tree));
        xml.insert_str(at, &element_xml(&e)?);
        self.update_slide(index, &xml)?;
        self.require_element(index, &e.id).cloned()
    }
    pub fn add_shape(&mut self, index: usize, op: &Value) -> Result<Element, String> {
        let mut e = new_element(
            self.slide(index)?,
            "shape",
            op,
            self.deck.size.cx / 4,
            self.deck.size.cy / 4,
        )?;
        e.preset_geometry = Some(op["shape"].as_str().unwrap_or("rect").into());
        e.fill = op["fill"].as_object().cloned().or_else(|| {
            json!({"type":"solid","color":"#FFFFFF"})
                .as_object()
                .cloned()
        });
        e.stroke = op["stroke"].as_object().cloned();
        e.text = op["text"].as_str().map(single_text);
        self.append_element(index, e)
    }
    pub fn add_text(&mut self, index: usize, op: &Value) -> Result<Element, String> {
        let mut e = new_element(
            self.slide(index)?,
            "text",
            op,
            self.deck.size.cx / 2,
            self.deck.size.cy / 4,
        )?;
        let paragraphs = if op["paragraphs"].is_array() {
            serde_json::from_value(op["paragraphs"].clone()).map_err(|e| e.to_string())?
        } else {
            let mut style = op["style"].clone();
            if style.is_null() {
                style = json!({})
            }
            if !style.is_object() {
                return Err("style must be an object".into());
            }
            style["text"] = json!(op["text"].as_str().unwrap_or(""));
            let run = serde_json::from_value(style.clone()).map_err(|e| e.to_string())?;
            vec![Paragraph {
                runs: vec![run],
                align: style["align"].as_str().map(str::to_owned),
                ..Default::default()
            }]
        };
        e.text = Some(TextBody {
            paragraphs,
            ..Default::default()
        });
        e.fill = json!({"type":"none"}).as_object().cloned();
        self.append_element(index, e)
    }
    pub fn add_connector(&mut self, index: usize, op: &Value) -> Result<Element, String> {
        let slide = self.slide(index)?;
        let mut e = new_element(slide, "connector", op, 0, 0)?;
        for key in ["start", "end"] {
            if let Some(c) = op[key].as_object() {
                let id = c
                    .get("element_id")
                    .and_then(Value::as_str)
                    .ok_or("missing connector target")?;
                if !slide.elements.iter().any(|e| {
                    e.id == id && matches!(e.r#type.as_str(), "shape" | "text" | "picture")
                }) {
                    return Err(format!(
                        "connector binding requires a top-level shape or picture: {id}"
                    ));
                }
                e.connections.insert(key.into(), c.clone());
            }
        }
        e.stroke = op["stroke"].as_object().cloned().or_else(|| {
            json!({"width":25400,"fill":{"type":"solid","color":"#333333"}})
                .as_object()
                .cloned()
        });
        self.append_element(index, e)
    }
    pub fn add_table(&mut self, index: usize, op: &Value) -> Result<Element, String> {
        let rows = op["rows"].as_array().map(Vec::as_slice).unwrap_or_default();
        let nr = rows.len().max(1);
        let nc = rows
            .iter()
            .filter_map(Value::as_array)
            .map(Vec::len)
            .max()
            .unwrap_or(0)
            .max(1);
        if rows
            .iter()
            .any(|r| r.as_array().is_none_or(|r| r.len() != nc))
        {
            return Err("table rows must all contain the same number of columns".into());
        }
        let width = op["transform"]["cx"]
            .as_i64()
            .unwrap_or(self.deck.size.cx / 2);
        let height = op["transform"]["cy"]
            .as_i64()
            .unwrap_or(self.deck.size.cy / 4);
        let widths = if op["col_widths"].is_null() {
            vec![width / nc as i64; nc]
        } else {
            serde_json::from_value(op["col_widths"].clone()).map_err(|e| e.to_string())?
        };
        let heights = if op["row_heights"].is_null() {
            vec![height / nr as i64; nr]
        } else {
            serde_json::from_value(op["row_heights"].clone()).map_err(|e| e.to_string())?
        };
        if widths.len() != nc {
            return Err("table column widths must match the number of columns".into());
        }
        if heights.len() != nr {
            return Err("table row heights must match the number of rows".into());
        }
        let sum = |ns: &Vec<i64>| {
            ns.iter()
                .try_fold(0i64, |acc, n| acc.checked_add(*n))
                .ok_or("invalid table dimensions")
        };
        let mut e = new_element(
            self.slide(index)?,
            "table",
            op,
            sum(&widths)?,
            sum(&heights)?,
        )?;
        e.col_widths = widths;
        e.row_heights = heights;
        e.rows = rows
            .iter()
            .map(|r| {
                r.as_array()
                    .unwrap()
                    .iter()
                    .map(|v| {
                        json!({"text":single_text(&value_text(v))})
                            .as_object()
                            .unwrap()
                            .clone()
                    })
                    .collect()
            })
            .collect();
        self.append_element(index, e)
    }
    fn add_media(
        &mut self,
        index: usize,
        data: &[u8],
        ext: &str,
    ) -> Result<(String, String), String> {
        let owner = self.slide(index)?.path.clone();
        let ext = ext.strip_prefix('.').unwrap_or(ext).to_ascii_lowercase();
        let ext = if ext.is_empty() { "png" } else { ext.as_str() };
        if !ext.bytes().all(|c| c.is_ascii_alphanumeric()) {
            return Err("invalid image extension".into());
        }
        let path = self
            .archive
            .entries
            .iter()
            .find(|(path, b)| {
                path.starts_with("ppt/media/")
                    && path.to_ascii_lowercase().ends_with(&format!(".{ext}"))
                    && b.as_slice() == data
            })
            .map(|(p, _)| p.clone())
            .unwrap_or_else(|| self.archive.next_part("ppt/media/image", ext));
        let mime = match ext {
            "jpg" | "jpe" => "image/jpeg".into(),
            "svg" => "image/svg+xml".into(),
            "tif" => "image/tiff".into(),
            _ => format!("image/{ext}"),
        };
        let mut types = self
            .archive
            .read_text("[Content_Types].xml")?
            .ok_or("[Content_Types].xml is missing")?
            .to_string();
        let root = parse_xml(&types)?;
        if !root.tags().any(|n| {
            n.attr("Extension")
                .is_some_and(|e| e.eq_ignore_ascii_case(ext))
        }) {
            types.insert_str(close_start(&types,&root),&format!(r#"<Default xmlns="http://schemas.openxmlformats.org/package/2006/content-types" Extension="{ext}" ContentType="{mime}"/>"#));
            self.archive.write_text("[Content_Types].xml", types);
        }
        self.archive.entries.insert(path.clone(), data.to_vec());
        let rel = self.archive.relate(&owner, "image", &path, false)?;
        Ok((path, rel.id))
    }
    pub fn add_picture(
        &mut self,
        index: usize,
        data: &[u8],
        ext: &str,
        op: &Value,
    ) -> Result<Element, String> {
        let mut e = new_element(
            self.slide(index)?,
            "picture",
            op,
            self.deck.size.cx / 4,
            self.deck.size.cy / 4,
        )?;
        let (path, id) = self.add_media(index, data, ext)?;
        e.media_ref = Some(path);
        e.media_r_id = Some(id);
        e.fill = json!({"type":"none"}).as_object().cloned();
        self.append_element(index, e)
    }
    pub fn set_slide_background(
        &mut self,
        index: usize,
        color: Option<&str>,
        fill: &Value,
    ) -> Result<(), String> {
        let mut xml = self.slide_xml(index)?;
        let root = parse_xml(&xml)?;
        let slide = root
            .child("p:cSld")
            .ok_or("slide cSld element is missing")?;
        let fill = color
            .map(|v| json!({"type":"solid","color":v}))
            .unwrap_or_else(|| fill.clone());
        let bg = if fill.is_null() {
            String::new()
        } else {
            format!(
                r#"<p:bg xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:bgPr>{}<a:effectLst/></p:bgPr></p:bg>"#,
                fill_xml(&fill)?
            )
        };
        let span = slide
            .child("p:bg")
            .map(|n| n.start..n.end)
            .unwrap_or(slide.open_end..slide.open_end);
        xml.replace_range(span, &bg);
        self.update_slide(index, &xml)
    }
    pub fn set_slide_layout(&mut self, index: usize, layout: &str) -> Result<(), String> {
        let path = self.slide(index)?.path.clone();
        if !self.archive.slide_layouts()?.contains_key(layout) {
            return Err(format!("slide layout not found: {layout}"));
        }
        let mut rels = self.archive.read_rels(&path)?;
        if let Some(current) = rels
            .values_mut()
            .find(|r| r.r#type.ends_with("/slideLayout"))
        {
            current.target = super::archive::relative_target(&path, layout);
            self.archive.write_rels(&path, &rels);
        } else {
            self.archive.relate(&path, "slideLayout", layout, false)?;
        }
        self.deck.slides[index] = super::parser::parse_slide_part(&self.archive, &path)?.0;
        Ok(())
    }
    pub fn set_slide_name(&mut self, index: usize, name: &str) -> Result<(), String> {
        let mut xml = self.slide_xml(index)?;
        let root = parse_xml(&xml)?;
        let n = root
            .child("p:cSld")
            .ok_or("slide cSld element is missing")?;
        let tag = attributes(&xml[n.start..n.open_end], &[("name", Some(name))]);
        xml.replace_range(n.start..n.open_end, &tag);
        self.update_slide(index, &xml)
    }
    pub fn set_slide_hidden(&mut self, index: usize, hidden: bool) -> Result<(), String> {
        let mut xml = self.slide_xml(index)?;
        let n = parse_xml(&xml)?;
        let tag = attributes(
            &xml[n.start..n.open_end],
            &[("show", hidden.then_some("0"))],
        );
        xml.replace_range(n.start..n.open_end, &tag);
        self.update_slide(index, &xml)
    }
    pub fn set_slide_transition(
        &mut self,
        index: usize,
        effect: &str,
        speed: &str,
        direction: Option<&str>,
    ) -> Result<(), String> {
        if effect.is_empty() || !effect.bytes().all(|b| b.is_ascii_alphanumeric()) {
            return Err("invalid transition effect".into());
        }
        let mut xml = self.slide_xml(index)?;
        let root = parse_xml(&xml)?;
        let dir = direction
            .map(|v| format!(r#" dir="{}""#, attr(v)))
            .unwrap_or_default();
        let transition = if effect == "none" {
            String::new()
        } else {
            format!(
                r#"<p:transition xmlns:p="{P_NS}" spd="{}"><p:{effect}{dir}/></p:transition>"#,
                attr(speed)
            )
        };
        let start = root
            .tags()
            .find(|n| matches!(n.name.as_str(), "p:timing" | "p:extLst"))
            .map(|n| n.start)
            .unwrap_or_else(|| close_start(&xml, &root));
        let span = root
            .child("p:transition")
            .map(|n| n.start..n.end)
            .unwrap_or(start..start);
        xml.replace_range(span, &transition);
        self.update_slide(index, &xml)
    }
    pub fn set_slide_size(&mut self, cx: i64, cy: i64) -> Result<(), String> {
        if cx <= 0 || cy <= 0 {
            return Err("slide dimensions must be positive".into());
        }
        let mut xml = self
            .archive
            .read_text(PRESENTATION)?
            .ok_or("presentation.xml is missing")?
            .to_string();
        let root = parse_xml(&xml)?;
        let size = root
            .child("p:sldSz")
            .ok_or("presentation slide size is missing")?;
        let tag = attributes(
            &xml[size.start..size.open_end],
            &[("cx", Some(&cx.to_string())), ("cy", Some(&cy.to_string()))],
        );
        xml.replace_range(size.start..size.open_end, &tag);
        self.archive.write_text(PRESENTATION, xml);
        self.deck.size.cx = cx;
        self.deck.size.cy = cy;
        Ok(())
    }
}
impl PptxDocument {
    pub fn add_chart(&mut self, index: usize, op: &Value) -> Result<Element, String> {
        let slide = self.slide(index)?.path.clone();
        let path = super::charts::create_chart(&mut self.archive, op)?;
        let relation = self.archive.relate(&slide, "chart", &path, false)?;
        let mut e = new_element(
            self.slide(index)?,
            "chart",
            op,
            self.deck.size.cx / 2,
            self.deck.size.cy / 2,
        )?;
        e.chart_r_id = Some(relation.id);
        e.chart = Some(super::parser::parse_chart(self.archive.read_text(&path)?)?);
        self.append_element(index, e)
    }
    pub fn set_chart_data(
        &mut self,
        index: usize,
        id: &str,
        categories: &[Value],
        series: &[Value],
    ) -> Result<Element, String> {
        let slide = self.slide(index)?.path.clone();
        let target = self.require_element(index, id)?;
        let rid = target
            .chart_r_id
            .clone()
            .filter(|_| target.r#type == "chart")
            .ok_or_else(|| format!("element {id} is not an editable chart"))?;
        let anchor = target.anchor.clone();
        let new = super::charts::update_chart(&mut self.archive, &slide, &rid, categories, series)?;
        let mut xml = self.slide_xml(index)?;
        if rid != new {
            let start = xml
                .find(&anchor.original_xml)
                .ok_or("chart drawing was not found")?;
            let fragment =
                super::xmlutil::parse_fragment(&anchor.original_xml, &anchor.namespaces)?;
            let tag = fragment.deep("c:chart").ok_or("missing chart drawing")?;
            let open = &anchor.original_xml[tag.start..tag.open_end];
            let key = tag
                .attrs
                .keys()
                .find(|k| k.ends_with(":id"))
                .map(String::as_str)
                .unwrap_or("r:id");
            let updated = attributes(open, &[(key, Some(&new))]);
            xml.replace_range(start + tag.start..start + tag.open_end, &updated);
        }
        self.update_slide(index, &xml)?;
        self.require_element(index, id).cloned()
    }
}

use super::super::docx::xml_utils::XNode;
use super::archive::{rels_path_for, resolve_target, Relationship};
use std::collections::{HashMap, HashSet};
/// Collect slide-owned dependencies, then subtract anything still reachable
/// from a surviving part. Notes can refer back to their slide, so walk each
/// graph with a visited set rather than recursively deleting relationship trees.
fn orphan_parts(archive: &PackageArchive, removed: &str) -> Result<HashSet<String>, String> {
    let mut links = HashMap::new();
    for path in archive.entries.keys().filter(|p| p.ends_with(".rels")) {
        let owner = if path == "_rels/.rels" {
            String::new()
        } else if let Some((dir, base)) = path.rsplit_once("/_rels/") {
            format!("{dir}/{}", base.trim_end_matches(".rels"))
        } else {
            continue;
        };
        if !owner.is_empty() && !archive.entries.contains_key(&owner) {
            continue;
        }
        let edges = archive
            .read_rels(&owner)?
            .into_values()
            .filter(|r| !r.external())
            .map(|r| resolve_target(&owner, &r.target))
            .collect::<Vec<_>>();
        links.insert(owner, edges);
    }
    let protected = [
        "ppt/slides/",
        "ppt/slideLayouts/",
        "ppt/slideMasters/",
        "ppt/notesMasters/",
        "ppt/handoutMasters/",
        "ppt/theme/",
    ];
    let mut candidates = HashSet::new();
    let mut pending = links.get(removed).cloned().unwrap_or_default();
    while let Some(path) = pending.pop() {
        if path == removed
            || path == PRESENTATION
            || protected.iter().any(|s| path.starts_with(s))
            || !candidates.insert(path.clone())
        {
            continue;
        }
        if let Some(children) = links.get(&path) {
            pending.extend(children.iter().cloned())
        }
    }
    for (owner, targets) in &links {
        if owner != removed && !candidates.contains(owner) {
            pending.extend(targets.iter().filter(|t| candidates.contains(*t)).cloned())
        }
    }
    let mut retained = HashSet::new();
    while let Some(path) = pending.pop() {
        if !retained.insert(path.clone()) {
            continue;
        }
        if let Some(children) = links.get(&path) {
            pending.extend(children.iter().filter(|s| candidates.contains(*s)).cloned())
        }
    }
    candidates.retain(|p| !retained.contains(p));
    Ok(candidates)
}
fn apply_spans(mut xml: String, mut edits: Vec<(usize, usize, String)>) -> Result<String, String> {
    edits.sort_by_key(|(a, b, _)| std::cmp::Reverse((*a, *b)));
    let mut limit = xml.len();
    for (a, b, text) in edits {
        if a > b || b > limit || !xml.is_char_boundary(a) || !xml.is_char_boundary(b) {
            return Err("invalid or overlapping XML edits".into());
        }
        xml.replace_range(a..b, &text);
        limit = a;
    }
    Ok(xml)
}
fn presentation_entries(archive: &PackageArchive) -> Result<(String, Vec<XNode>), String> {
    let xml = archive
        .read_text(PRESENTATION)?
        .ok_or("presentation.xml is missing")?
        .to_owned();
    let root = parse_xml(&xml)?;
    let ids = root
        .child("p:sldIdLst")
        .ok_or("presentation slide id list is missing")?;
    let rels = archive.read_rels(PRESENTATION)?;
    let mut entries = vec![];
    for n in ids.named("p:sldId") {
        let reference = n.attr("r:id").ok_or("slide id relationship is missing")?;
        if rels
            .get(reference)
            .is_none_or(|r| r.external() || !r.r#type.ends_with("/slide"))
        {
            return Err("slide relationship is missing".into());
        }
        if n.num("id").is_none() {
            return Err("invalid presentation slide id".into());
        }
        entries.push(n.clone())
    }
    Ok((xml, entries))
}
impl PptxDocument {
    fn next_slide_path(&self) -> Result<String, String> {
        let number = self
            .archive
            .entries
            .keys()
            .filter_map(|p| {
                p.strip_prefix("ppt/slides/slide")?
                    .strip_suffix(".xml")?
                    .parse::<u64>()
                    .ok()
            })
            .max()
            .unwrap_or(0)
            .checked_add(1)
            .ok_or("too many slides")?;
        Ok(format!("ppt/slides/slide{number}.xml"))
    }
    fn register_slide(&mut self, after: usize, path: &str) -> Result<Slide, String> {
        let (mut xml, entries) = presentation_entries(&self.archive)?;
        let anchor = &self.slide(after)?.path;
        let rels = self.archive.read_rels(PRESENTATION)?;
        let rid = &rels
            .values()
            .find(|r| !r.external() && resolve_target(PRESENTATION, &r.target) == *anchor)
            .ok_or("anchor slide relationship is missing")?
            .id;
        let at = entries
            .iter()
            .find(|n| n.attr("r:id") == Some(rid.as_str()))
            .ok_or("anchor slide id entry is missing")?
            .end;
        let number = entries
            .iter()
            .filter_map(|n| n.num("id"))
            .max()
            .unwrap_or(255)
            .checked_add(1)
            .ok_or("too many slide IDs")?;
        let rel = self.archive.relate(PRESENTATION, "slide", path, false)?;
        xml.insert_str(
            at,
            &format!(
                r#"<p:sldId xmlns:p="{P_NS}" xmlns:r="{R_NS}" id="{number}" r:id="{}"/>"#,
                attr(&rel.id)
            ),
        );
        self.archive.set_content_type(
            path,
            "application/vnd.openxmlformats-officedocument.presentationml.slide+xml",
        )?;
        self.archive.write_text(PRESENTATION, xml);
        let slide = super::parser::parse_slide_part(&self.archive, path)?.0;
        self.deck.slides.insert(after + 1, slide.clone());
        Ok(slide)
    }
    pub fn move_slide(&mut self, from_index: usize, to_index: usize) -> Result<(), String> {
        if from_index >= self.deck.slides.len() {
            return Err("source slide index is out of range".into());
        }
        if to_index >= self.deck.slides.len() {
            return Err("target slide index is out of range".into());
        }
        let (xml, entries) = presentation_entries(&self.archive)?;
        if entries.len() != self.deck.slides.len() {
            return Err("presentation slide list does not match the deck".into());
        }
        let mut order = entries.iter().collect::<Vec<_>>();
        let moved = order.remove(from_index);
        order.insert(to_index, moved);
        let edits = entries
            .iter()
            .zip(order)
            .map(|(to, from)| (to.start, to.end, from.raw(&xml).to_owned()))
            .collect();
        self.archive
            .write_text(PRESENTATION, apply_spans(xml, edits)?);
        let slide = self.deck.slides.remove(from_index);
        self.deck.slides.insert(to_index, slide);
        Ok(())
    }
    pub fn duplicate_slide(
        &mut self,
        source_index: usize,
        clear_text: bool,
        copy_notes: bool,
    ) -> Result<Slide, String> {
        let source = self.slide(source_index)?.path.clone();
        let mut xml = self.slide_xml(source_index)?;
        if clear_text {
            let root = parse_xml(&xml)?;
            let mut edits = vec![];
            if let Some(tree) = root.path("p:cSld/p:spTree") {
                for body in tree.all("p:txBody").into_iter().chain(tree.all("a:txBody")) {
                    for t in body.all("a:t").into_iter().filter(|n| n.end > n.open_end) {
                        edits.push((t.open_end, close_start(&xml, t), String::new()))
                    }
                }
            }
            xml = apply_spans(xml, edits)?;
        }
        let path = self.next_slide_path()?;
        let mut rels = self.archive.read_rels(&source)?;
        rels.retain(|_, r| !r.r#type.ends_with("/notesSlide"));
        let before = self.clone();
        let result = (|| {
            self.archive.write_text(&path, xml);
            self.archive.write_rels(&path, &rels);
            let slide = self.register_slide(source_index, &path)?;
            if copy_notes {
                super::notes::duplicate_notes(&mut self.archive, &source, &path)?
            }
            Ok(slide)
        })();
        if result.is_err() {
            *self = before
        }
        result
    }
    pub fn insert_blank_slide(&mut self, index: usize) -> Result<Slide, String> {
        let count = self.deck.slides.len();
        if index > count {
            return Err(format!("insert_blank_slide slide_index {index} is outside insertion range [0, {count}] (use {count} to append)"));
        }
        let after = index.saturating_sub(1);
        let source = &self.slide(after)?.path;
        let path = self.next_slide_path()?;
        let mut rels = IndexMap::new();
        if let Some(layout) = self
            .archive
            .read_rels(source)?
            .into_values()
            .find(|r| r.r#type.ends_with("/slideLayout"))
        {
            rels.insert(
                "rId1".into(),
                Relationship {
                    id: "rId1".into(),
                    target_mode: None,
                    ..layout
                },
            );
        }
        let before = self.clone();
        let result = (|| {
            self.archive.write_text(&path, blank_slide_xml());
            self.archive.write_rels(&path, &rels);
            let slide = self.register_slide(after, &path)?;
            if index == 0 {
                self.move_slide(1, 0)?
            }
            Ok(slide)
        })();
        if result.is_err() {
            *self = before
        }
        result
    }
    pub fn delete_slide(&mut self, index: usize) -> Result<Slide, String> {
        if self.deck.slides.len() <= 1 {
            return Err("cannot delete the last slide".into());
        }
        let slide = self.slide(index)?.clone();
        let mut rels = self.archive.read_rels(PRESENTATION)?;
        let rid = rels
            .values()
            .find(|r| !r.external() && resolve_target(PRESENTATION, &r.target) == slide.path)
            .ok_or("slide relationship is missing")?
            .id
            .clone();
        let (mut pres, entries) = presentation_entries(&self.archive)?;
        let entry = entries
            .iter()
            .find(|n| n.attr("r:id") == Some(rid.as_str()))
            .ok_or("slide id entry is missing")?;
        pres.replace_range(entry.start..entry.end, "");
        let mut removed = orphan_parts(&self.archive, &slide.path)?;
        removed.insert(slide.path.clone());
        let content = self
            .archive
            .read_text("[Content_Types].xml")?
            .ok_or("[Content_Types].xml is missing")?
            .to_owned();
        let root = parse_xml(&content)?;
        let mut found = false;
        let mut overrides = vec![];
        for n in root
            .tags()
            .filter(|n| super::xmlutil::local(&n.name) == "Override")
        {
            let path = n.attr("PartName").unwrap_or("").trim_start_matches('/');
            if removed.contains(path) {
                found |= path == slide.path;
                overrides.push((n.start, n.end, String::new()))
            }
        }
        if !found {
            return Err("slide content type entry is missing".into());
        }
        rels.shift_remove(&rid);
        let mut staged = self.archive.clone();
        staged.write_text(PRESENTATION, pres);
        staged.write_rels(PRESENTATION, &rels);
        staged.write_text("[Content_Types].xml", apply_spans(content, overrides)?);
        for remaining in self.deck.slides.iter().filter(|s| s.path != slide.path) {
            let path = &remaining.path;
            let mut rels = staged.read_rels(path)?;
            let links = rels
                .values()
                .filter(|r| {
                    !r.external()
                        && r.r#type.ends_with("/slide")
                        && resolve_target(path, &r.target) == slide.path
                })
                .map(|r| r.id.clone())
                .collect::<HashSet<_>>();
            if links.is_empty() {
                continue;
            }
            rels.retain(|id, _| !links.contains(id));
            staged.write_rels(path, &rels);
            let xml = staged
                .read_text(path)?
                .ok_or("slide is missing")?
                .to_owned();
            let root = parse_xml(&xml)?;
            let edits = root
                .all("a:hlinkClick")
                .into_iter()
                .filter(|n| n.attr("r:id").is_some_and(|id| links.contains(id)))
                .map(|n| (n.start, n.end, String::new()))
                .collect();
            staged.write_text(path, apply_spans(xml, edits)?);
        }
        for part in removed {
            staged.entries.shift_remove(&part);
            staged.entries.shift_remove(&rels_path_for(&part));
        }
        self.deck = parse_deck(&staged)?;
        self.archive = staged;
        Ok(slide)
    }
    fn edit_element(
        &mut self,
        index: usize,
        id: &str,
        modify: impl FnOnce(&str, &XNode) -> Result<String, String>,
    ) -> Result<Element, String> {
        let anchor = self.require_element(index, id)?.anchor.clone();
        let mut xml = self.slide_xml(index)?;
        let raw = &anchor.original_xml;
        let pos = xml.find(raw).ok_or("element source is missing")?;
        let root = super::xmlutil::parse_fragment(raw, &anchor.namespaces)?;
        let replacement = modify(raw, &root)?;
        xml.replace_range(pos..pos + raw.len(), &replacement);
        self.update_slide(index, &xml)?;
        self.require_element(index, id).cloned()
    }
    pub fn set_alt_text(&mut self, index: usize, id: &str, text: &str) -> Result<Element, String> {
        if !matches!(
            self.require_element(index, id)?.r#type.as_str(),
            "text" | "shape" | "picture" | "table" | "chart" | "group"
        ) {
            return Err(format!("element {id} cannot carry alternative text"));
        }
        self.edit_element(index, id, |raw, node| {
            let prop = node.deep("p:cNvPr").ok_or("missing drawing properties")?;
            let open = attributes(
                &raw[prop.start..prop.open_end],
                &[("descr", (!text.is_empty()).then_some(text))],
            );
            let mut xml = raw.to_owned();
            xml.replace_range(prop.start..prop.open_end, &open);
            Ok(xml)
        })
    }
    pub fn set_hyperlink(
        &mut self,
        index: usize,
        id: &str,
        url: Option<&str>,
        target: Option<usize>,
    ) -> Result<Element, String> {
        if !matches!(
            self.require_element(index, id)?.r#type.as_str(),
            "text" | "shape" | "picture" | "table" | "chart" | "group"
        ) {
            return Err(format!("element {id} cannot carry a hyperlink"));
        }
        let path = self.slide(index)?.path.clone();
        let rel = if let Some(url) = url {
            let parsed = url::Url::parse(url)
                .map_err(|_| "hyperlink must be a valid http, https or mailto URL")?;
            if !matches!(parsed.scheme(), "http" | "https" | "mailto")
                || !(parsed.host_str().is_some()
                    || parsed.scheme() == "mailto" && !parsed.path().is_empty())
            {
                return Err("hyperlink must be a valid http, https or mailto URL".into());
            }
            Some(self.archive.relate(&path, "hyperlink", url, true)?)
        } else if let Some(slide) = target {
            let other = self.slide(slide)?.path.clone();
            Some(self.archive.relate(&path, "slide", &other, false)?)
        } else {
            None
        };
        let tag = if let Some(rel) = rel {
            let action = if rel.external() {
                ""
            } else {
                r#" action="ppaction://hlinksldjump""#
            };
            format!(
                r#"<a:hlinkClick xmlns:a="{A_NS}" xmlns:r="{R_NS}" r:id="{}"{action}/>"#,
                attr(&rel.id)
            )
        } else {
            String::new()
        };
        self.edit_element(index, id, |raw, node| {
            let prop = node.deep("p:cNvPr").ok_or("missing drawing properties")?;
            let mut xml = raw.to_owned();
            if let Some(old) = prop.child("a:hlinkClick") {
                xml.replace_range(old.start..old.end, &tag)
            } else if !tag.is_empty() {
                if prop.open_end == prop.end {
                    let opening = prop.raw(raw).trim_end_matches("/>");
                    let name = opening
                        .trim_start_matches('<')
                        .split_whitespace()
                        .next()
                        .unwrap_or("p:cNvPr");
                    xml.replace_range(prop.start..prop.end, &format!("{opening}>{tag}</{name}>"));
                } else {
                    xml.insert_str(prop.open_end, &tag)
                }
            }
            Ok(xml)
        })
    }
}

// Edits use the byte locations of the actual source tags. Keep all unmodified
// attributes, extensions, runs and surrounding parts byte-for-byte intact.
type Edit = (usize, usize, String);
const FILL_TAGS: &[&str] = &[
    "a:noFill",
    "a:solidFill",
    "a:gradFill",
    "a:pattFill",
    "a:blipFill",
    "a:grpFill",
];
fn xml_name(open: &str) -> &str {
    open.trim_start_matches('<')
        .split(|c: char| c.is_whitespace() || c == '/' || c == '>')
        .next()
        .unwrap_or("")
}
fn wrap_inner(open: &str, inner: &str) -> String {
    let opening = open.trim_end_matches("/>").trim_end_matches('>');
    format!("{opening}>{inner}</{}>", xml_name(open))
}
/// Return one rewritten element, including its opening and closing tags.
fn patch_node(
    raw: &str,
    node: &XNode,
    attrs: &[(&str, Option<String>)],
    children: &[(&[&str], String)],
) -> Result<String, String> {
    let pairs = attrs
        .iter()
        .map(|(key, value)| (*key, value.as_deref()))
        .collect::<Vec<_>>();
    let open = attributes(&raw[node.start..node.open_end], &pairs);
    let mut additions = String::new();
    let mut edits = vec![];
    for (names, xml) in children {
        let mut seen = false;
        for item in node.tags().filter(|n| names.contains(&n.name.as_str())) {
            edits.push((
                item.start - node.start,
                item.end - node.start,
                if seen { String::new() } else { xml.clone() },
            ));
            seen = true;
        }
        if !seen {
            additions.push_str(xml);
        }
    }
    if node.open_end == node.end {
        return Ok(if additions.is_empty() {
            open
        } else {
            wrap_inner(&open, &additions)
        });
    }
    if !additions.is_empty() {
        let pos = node
            .child("a:extLst")
            .or_else(|| node.child("p:extLst"))
            .map(|v| v.start)
            .unwrap_or_else(|| close_start(raw, node))
            - node.start;
        edits.push((pos, pos, additions));
    }
    edits.push((0, node.open_end - node.start, open));
    apply_spans(node.raw(raw).to_owned(), edits)
}
fn insert_inside(raw: &str, node: &XNode, xml: String, at: Option<usize>) -> Edit {
    if node.open_end == node.end {
        return (node.start, node.end, wrap_inner(node.raw(raw), &xml));
    }
    let pos = at.unwrap_or_else(|| close_start(raw, node));
    (pos, pos, xml)
}
fn run_nodes(p: &XNode) -> Vec<&XNode> {
    p.tags()
        .filter(|r| matches!(r.name.as_str(), "a:r" | "a:fld" | "a:br"))
        .collect()
}
fn put_run_text(raw: &str, run: &XNode, text: &str) -> Edit {
    if run.name != "a:fld" && text.contains(['\r', '\n']) {
        let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
        let mut lines = normalized.split('\n');
        let (start, end, first) = put_run_text(raw, run, lines.next().unwrap_or_default());
        // Preserve the original run markup for the first segment. Additional
        // lines inherit the run style, without copying fields or extensions.
        let mut output = format!("{}{first}{}", &raw[run.start..start], &raw[end..run.end]);
        let properties = run.child("a:rPr").map_or("<a:rPr/>", |node| node.raw(raw));
        for line in lines {
            output.push_str(&format!(
                r#"<a:br xmlns:a="{A_NS}">{properties}</a:br><a:r xmlns:a="{A_NS}">{properties}<a:t>{}</a:t></a:r>"#,
                esc(line)
            ));
        }
        return (run.start, run.end, output);
    }
    if run.name == "a:br" {
        return (
            run.start,
            run.end,
            if text.is_empty() {
                String::new()
            } else {
                format!(r#"<a:r xmlns:a="{A_NS}"><a:t>{}</a:t></a:r>"#, esc(text))
            },
        );
    }
    if let Some(t) = run.child("a:t") {
        let open = &raw[t.start..t.open_end];
        return (t.start, t.end, wrap_inner(open, &esc(text)));
    }
    insert_inside(
        raw,
        run,
        format!(r#"<a:t xmlns:a="{A_NS}">{}</a:t>"#, esc(text)),
        None,
    )
}
fn patch_body_text(raw: &str, body: &XNode, text: &str, all: bool) -> Result<Vec<Edit>, String> {
    let mut edits = vec![];
    let mut first = true;
    let run = run_xml(&TextRun {
        text: text.into(),
        ..Default::default()
    })?;
    for p in body.named("a:p") {
        let nodes = run_nodes(p);
        if first && nodes.is_empty() {
            edits.push(insert_inside(
                raw,
                p,
                run.clone(),
                p.child("a:endParaRPr").map(|v| v.start),
            ));
            first = false;
        }
        for node in nodes {
            if !first && !all {
                return Ok(edits);
            }
            edits.push(put_run_text(raw, node, if first { text } else { "" }));
            first = false;
        }
    }
    if first {
        edits.push(insert_inside(
            raw,
            body,
            format!(r#"<a:p xmlns:a="{A_NS}">{run}</a:p>"#),
            None,
        ));
    }
    Ok(edits)
}
fn replace_body_runs(
    raw: &str,
    body: &XNode,
    pattern: &regex::Regex,
    replacement: &str,
    edits: &mut Vec<Edit>,
) -> usize {
    let mut count = 0;
    for p in body.named("a:p") {
        let runs = run_nodes(p);
        let mut values = runs
            .iter()
            .map(|run| {
                run.child("a:t").map(XNode::text).unwrap_or_else(|| {
                    if run.name == "a:br" {
                        "\n".into()
                    } else {
                        String::new()
                    }
                })
            })
            .collect::<Vec<_>>();
        let original = values.clone();
        let mut ends = vec![0usize];
        let mut text = String::new();
        for part in &values {
            text.push_str(part);
            ends.push(text.len());
        }
        // rust-regex reports byte offsets. Text and segment boundaries use
        // UTF-8 byte lengths too, including when the run contains non-ASCII.
        for m in pattern
            .find_iter(&text)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
        {
            let first = ends.partition_point(|&end| end <= m.start()) - 1;
            let last = ends.partition_point(|&end| end < m.end()) - 1;
            let left = m.start() - ends[first];
            let right = m.end() - ends[last];
            if first == last {
                values[first].replace_range(left..right, replacement);
            } else {
                values[first].replace_range(left.., replacement);
                for part in &mut values[first + 1..last] {
                    part.clear();
                }
                values[last].replace_range(..right, "");
            }
            count += 1;
        }
        for ((node, value), before) in runs.iter().zip(values).zip(original) {
            if value != before {
                edits.push(put_run_text(raw, node, &value));
            }
        }
    }
    count
}
fn unsupported_keys(patch: &Value, allowed: &[&str], name: &str) -> Result<(), String> {
    let mut unknown = patch
        .as_object()
        .into_iter()
        .flat_map(|v| v.keys())
        .map(String::as_str)
        .filter(|k| !allowed.contains(k))
        .collect::<Vec<_>>();
    unknown.sort_unstable();
    if unknown.is_empty() {
        Ok(())
    } else {
        Err(format!("unknown {name} properties: {}", unknown.join(", ")))
    }
}
fn font_edits(raw: &str, body: &XNode, patch: &Value) -> Result<Vec<Edit>, String> {
    unsupported_keys(
        patch,
        &[
            "font_size",
            "font_family",
            "color",
            "bold",
            "italic",
            "underline",
            "strike",
        ],
        "font",
    )?;
    let mut edits = vec![];
    let mut attrs = vec![];
    for (key, xml, yes, no) in [
        ("bold", "b", "1", "0"),
        ("italic", "i", "1", "0"),
        ("underline", "u", "sng", "none"),
        ("strike", "strike", "sngStrike", "noStrike"),
    ] {
        if let Some(v) = patch.get(key) {
            attrs.push((
                xml,
                v.as_bool()
                    .map(|ok| if ok { yes.to_owned() } else { no.to_owned() }),
            ));
        }
    }
    if let Some(size) = patch.get("font_size") {
        attrs.push((
            "sz",
            size.as_f64()
                .map(|n| ((n * 100.).round_ties_even() as i64).to_string()),
        ));
    }
    let mut children: Vec<(&[&str], String)> = vec![];
    if let Some(color) = patch.get("color") {
        children.push((
            FILL_TAGS,
            if color.is_null() {
                String::new()
            } else {
                format!("<a:solidFill>{}</a:solidFill>", colour_xml(color.as_str())?)
            },
        ));
    }
    if let Some(font) = patch.get("font_family") {
        children.push((
            &["a:latin"],
            font.as_str()
                .map(|name| format!(r#"<a:latin typeface="{}"/>"#, attr(name)))
                .unwrap_or_default(),
        ));
    }
    for paragraph in body.named("a:p") {
        for run in run_nodes(paragraph) {
            if let Some(props) = run.child("a:rPr") {
                edits.push((
                    props.start,
                    props.end,
                    patch_node(raw, props, &attrs, &children)?,
                ));
            } else {
                let stub = format!(r#"<a:rPr xmlns:a="{A_NS}"/>"#);
                let prop = patch_node(&stub, &parse_xml(&stub)?, &attrs, &children)?;
                edits.push(insert_inside(raw, run, prop, Some(run.open_end)));
            }
        }
    }
    Ok(edits)
}
fn cell_fill(raw: &str, cell: &XNode, fill: &Value) -> Result<Edit, String> {
    let xml = fill_xml(fill)?;
    if let Some(props) = cell.child("a:tcPr") {
        Ok((
            props.start,
            props.end,
            patch_node(raw, props, &[], &[(FILL_TAGS, xml)])?,
        ))
    } else {
        Ok(insert_inside(
            raw,
            cell,
            format!(r#"<a:tcPr xmlns:a="{A_NS}">{xml}</a:tcPr>"#),
            None,
        ))
    }
}
impl PptxDocument {
    pub fn set_text(
        &mut self,
        index: usize,
        id: &str,
        text: &str,
        replace_all: bool,
    ) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        if e.text.is_none() && !matches!(e.r#type.as_str(), "shape" | "text") {
            return Err(format!("element {id} does not carry editable text"));
        }
        self.edit_element(index, id, |raw, node| {
            let edits = if let Some(body) = node.child("p:txBody") {
                patch_body_text(raw, body, text, replace_all)?
            } else {
                vec![insert_inside(
                    raw,
                    node,
                    text_xml(Some(&single_text(text)))?,
                    node.child("p:extLst").map(|e| e.start),
                )]
            };
            apply_spans(raw.to_owned(), edits)
        })
    }
    pub fn replace_all(
        &mut self,
        search: &str,
        replacement: &str,
        case_sensitive: bool,
    ) -> Result<usize, String> {
        if search.is_empty() {
            return Err("search must not be empty".into());
        }
        let pattern = regex::RegexBuilder::new(&regex::escape(search))
            .case_insensitive(!case_sensitive)
            .build()
            .map_err(|e| e.to_string())?;
        let mut count = 0;
        for index in 0..self.deck.slides.len() {
            let raw = self.slide_xml(index)?;
            let root = parse_xml(&raw)?;
            let mut edits = vec![];
            for body in root.all("p:txBody").into_iter().chain(
                root.all("a:tc")
                    .into_iter()
                    .filter_map(|tc| tc.child("a:txBody")),
            ) {
                count += replace_body_runs(&raw, body, &pattern, replacement, &mut edits);
            }
            if !edits.is_empty() {
                self.update_slide(index, &apply_spans(raw, edits)?)?;
            }
        }
        Ok(count)
    }
    pub fn set_font(&mut self, index: usize, id: &str, patch: &Value) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        let table = e.r#type == "table";
        if !table && e.text.is_none() {
            return Err(format!("element {id} does not carry editable text"));
        }
        self.edit_element(index, id, |raw, node| {
            let mut edits = vec![];
            if table {
                for body in node
                    .all("a:tc")
                    .into_iter()
                    .filter_map(|cell| cell.child("a:txBody"))
                {
                    edits.extend(font_edits(raw, body, patch)?);
                }
            } else if let Some(body) = node.child("p:txBody") {
                edits.extend(font_edits(raw, body, patch)?);
            }
            if edits.is_empty() {
                return Err(format!("element {id} has no text runs"));
            }
            apply_spans(raw.to_owned(), edits)
        })
    }
    pub fn set_fill(&mut self, index: usize, id: &str, fill: &Value) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        let table = e.r#type == "table";
        if !table && !matches!(e.r#type.as_str(), "shape" | "text" | "picture") {
            return Err(format!("element {id} does not support fill edits"));
        }
        self.edit_element(index, id, |raw, node| {
            let mut edits = vec![];
            if table {
                for cell in node.all("a:tc") {
                    edits.push(cell_fill(raw, cell, fill)?);
                }
            } else {
                let sp = node.child("p:spPr").ok_or("shape properties are missing")?;
                edits.push((
                    sp.start,
                    sp.end,
                    patch_node(raw, sp, &[], &[(FILL_TAGS, fill_xml(fill)?)])?,
                ));
            }
            apply_spans(raw.to_owned(), edits)
        })
    }
    pub fn set_stroke(
        &mut self,
        index: usize,
        id: &str,
        stroke: &Value,
    ) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        if !matches!(
            e.r#type.as_str(),
            "shape" | "text" | "picture" | "connector"
        ) {
            return Err(format!("element {id} does not support stroke edits"));
        }
        self.edit_element(index, id, |raw, node| {
            let sp = node.child("p:spPr").ok_or("shape properties are missing")?;
            apply_spans(
                raw.to_owned(),
                vec![(
                    sp.start,
                    sp.end,
                    patch_node(raw, sp, &[], &[(&["a:ln"], stroke_xml(stroke)?)])?,
                )],
            )
        })
    }
    pub fn transform(&mut self, index: usize, id: &str, patch: &Value) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        if !matches!(
            e.r#type.as_str(),
            "shape" | "text" | "picture" | "group" | "table" | "chart" | "connector"
        ) {
            return Err(format!("element {id} does not support transforms"));
        }
        unsupported_keys(
            patch,
            &["x", "y", "cx", "cy", "rot", "flip_h", "flip_v"],
            "transform",
        )?;
        let mut t = e.transform.clone();
        if let Some(n) = patch["x"].as_i64() {
            t.offset.x = n;
        }
        if let Some(n) = patch["y"].as_i64() {
            t.offset.y = n;
        }
        if let Some(n) = patch["cx"].as_i64() {
            t.offset.cx = n;
        }
        if let Some(n) = patch["cy"].as_i64() {
            t.offset.cy = n;
        }
        if let Some(n) = patch["rot"].as_i64() {
            t.rot = n;
        }
        if let Some(n) = patch["flip_h"].as_bool() {
            t.flip_h = n;
        }
        if let Some(n) = patch["flip_v"].as_bool() {
            t.flip_v = n;
        }
        let child = e.child_offset.clone();
        self.edit_element(index, id, |raw, node| {
            let parent = node
                .child("p:spPr")
                .or_else(|| node.child("p:grpSpPr"))
                .unwrap_or(node);
            let edit = if let Some(x) = parent.child("a:xfrm").or_else(|| parent.child("p:xfrm")) {
                let mut attrs = vec![];
                if patch.get("rot").is_some() {
                    attrs.push(("rot", Some(t.rot.to_string())));
                }
                if patch.get("flip_h").is_some() {
                    attrs.push(("flipH", Some(u8::from(t.flip_h).to_string())));
                }
                if patch.get("flip_v").is_some() {
                    attrs.push(("flipV", Some(u8::from(t.flip_v).to_string())));
                }
                let o = &t.offset;
                let mut children: Vec<(&[&str], String)> = vec![];
                if patch.get("x").is_some() || patch.get("y").is_some() {
                    children.push((&["a:off"], format!(r#"<a:off x="{}" y="{}"/>"#, o.x, o.y)));
                }
                if patch.get("cx").is_some() || patch.get("cy").is_some() {
                    children.push((
                        &["a:ext"],
                        format!(r#"<a:ext cx="{}" cy="{}"/>"#, o.cx, o.cy),
                    ));
                }
                (x.start, x.end, patch_node(raw, x, &attrs, &children)?)
            } else {
                let xml = xfrm_xml(&t, child.as_ref());
                insert_inside(
                    raw,
                    parent,
                    if node.name == "p:graphicFrame" {
                        xml.replace("a:xfrm", "p:xfrm")
                    } else {
                        xml
                    },
                    Some(parent.open_end),
                )
            };
            apply_spans(raw.to_owned(), vec![edit])
        })
    }
    pub fn delete_element(&mut self, index: usize, id: &str) -> Result<bool, String> {
        let Some(e) = walk(&self.slide(index)?.elements)
            .into_iter()
            .find(|e| e.id == id)
        else {
            return Ok(false);
        };
        let mut raw = self.slide_xml(index)?;
        let original = &e.anchor.original_xml;
        let pos = raw.find(original).ok_or("element source is missing")?;
        raw.replace_range(pos..pos + original.len(), "");
        self.update_slide(index, &raw)?;
        Ok(true)
    }
}

/// Textual OOXML validation and package errors.
pub type PptxError = String;

/// Mutations operate on the original XML anchors. Unmodeled extension tags,
/// field metadata and drawing identifiers therefore stay untouched.
impl PptxDocument {
    pub fn replace_picture(
        &mut self,
        index: usize,
        id: &str,
        image: &[u8],
        extension: &str,
    ) -> Result<Element, String> {
        if self.require_element(index, id)?.r#type != "picture" {
            return Err(format!("element {id} is not a picture"));
        }
        let (_, rid) = self.add_media(index, image, extension)?;
        self.edit_element(index, id, |raw, node| {
            let b = node
                .path("p:blipFill/a:blip")
                .ok_or("picture is missing its image reference")?;
            let replaced = patch_node(raw, b, &[("r:embed", Some(rid)), ("r:link", None)], &[])?;
            apply_spans(raw.to_owned(), vec![(b.start, b.end, replaced)])
        })
    }
    pub fn set_picture_crop(
        &mut self,
        index: usize,
        id: &str,
        crop: &Value,
    ) -> Result<Element, String> {
        if self.require_element(index, id)?.r#type != "picture" {
            return Err("set_picture_crop applies only to pictures".into());
        }
        let mut rect = "<a:srcRect".to_string();
        let fields = crop
            .as_object()
            .ok_or("crop values must be finite numbers")?;
        for (k, value) in fields {
            if !matches!(k.as_str(), "l" | "r" | "t" | "b") {
                return Err("invalid picture crop".into());
            }
            let pct = value
                .as_f64()
                .filter(|v| v.is_finite())
                .ok_or("crop values must be finite numbers")?;
            rect += &format!(r#" {k}="{}""#, (pct * 100000.).round_ties_even() as i64);
        }
        let side = |k: &str| crop[k].as_f64().unwrap_or_default();
        if side("l") + side("r") >= 1. || side("t") + side("b") >= 1. {
            return Err("opposing crop values must sum to less than 1".into());
        }
        rect += "/>";
        self.edit_element(index, id, |raw, node| {
            let parent = node.child("p:blipFill").ok_or("picture has no blipFill")?;
            let edit = if let Some(old) = parent.child("a:srcRect") {
                (old.start, old.end, rect)
            } else {
                insert_inside(
                    raw,
                    parent,
                    rect,
                    parent
                        .tags()
                        .find(|n| matches!(n.name.as_str(), "a:tile" | "a:stretch"))
                        .map(|n| n.start),
                )
            };
            apply_spans(raw.to_owned(), vec![edit])
        })
    }
    pub fn set_picture_opacity(
        &mut self,
        index: usize,
        id: &str,
        opacity: f64,
    ) -> Result<Element, String> {
        if self.require_element(index, id)?.r#type != "picture" {
            return Err("set_picture_opacity applies only to pictures".into());
        }
        if !opacity.is_finite() {
            return Err("opacity must be a finite number".into());
        }
        let xml = if opacity < 1. {
            format!(
                r#"<a:alphaModFix amt="{}"/>"#,
                (opacity.clamp(0., 1.) * 100000.).round_ties_even() as i64
            )
        } else {
            String::new()
        };
        self.edit_element(index, id, |raw, node| {
            let b = node
                .path("p:blipFill/a:blip")
                .ok_or("picture has no blip")?;
            let replacement = patch_node(raw, b, &[], &[(&["a:alphaModFix"], xml)])?;
            apply_spans(raw.to_owned(), vec![(b.start, b.end, replacement)])
        })
    }
    pub fn set_text_frame(
        &mut self,
        index: usize,
        id: &str,
        patch: &Value,
    ) -> Result<Element, String> {
        if self.require_element(index, id)?.text.is_none() {
            return Err(format!("element {id} has no text frame"));
        }
        let mut attrs = vec![];
        if let Some(v) = patch.get("anchor") {
            attrs.push((
                "anchor",
                v.as_str().map(|s| {
                    match s {
                        "middle" => "ctr",
                        "bottom" => "b",
                        _ => "t",
                    }
                    .to_owned()
                }),
            ));
        }
        if let Some(v) = patch.get("wrap") {
            attrs.push((
                "wrap",
                v.as_bool()
                    .map(|b| if b { "square" } else { "none" }.to_owned()),
            ))
        }
        for (k, s) in [("l", "lIns"), ("r", "rIns"), ("b", "bIns"), ("t", "tIns")] {
            if let Some(i) = patch["insets"].get(k) {
                attrs.push((s, i.as_i64().map(|n| n.to_string())))
            }
        }
        let mut kids: Vec<(&[&str], String)> = vec![];
        if let Some(kind) = patch.get("autofit") {
            let tag = match kind.as_str() {
                Some("shrink") => "<a:normAutofit/>",
                Some("resize") => "<a:spAutoFit/>",
                _ => "<a:noAutofit/>",
            };
            kids.push((&["a:noAutofit", "a:spAutoFit", "a:normAutofit"], tag.into()));
        }
        self.edit_element(index, id, |raw, node| {
            let body = node.child("p:txBody").ok_or("missing text body")?;
            let edit = property_edit(raw, body, "a:bodyPr", &attrs, &kids)?;
            apply_spans(raw.to_owned(), vec![edit])
        })
    }
    pub fn set_paragraph_format(
        &mut self,
        index: usize,
        id: &str,
        patch: &Value,
        indices: Option<&[Value]>,
    ) -> Result<Element, String> {
        let body = self
            .require_element(index, id)?
            .text
            .as_ref()
            .ok_or_else(|| format!("element {id} does not carry editable text"))?;
        let mut selected = HashSet::new();
        if let Some(indices) = indices {
            for v in indices {
                let i = v
                    .as_u64()
                    .and_then(|n| usize::try_from(n).ok())
                    .filter(|&i| i < body.paragraphs.len())
                    .ok_or_else(|| format!("paragraph index {v} is out of range"))?;
                selected.insert(i);
            }
        } else {
            selected.extend(0..body.paragraphs.len())
        }
        unsupported_keys(
            patch,
            &[
                "align",
                "level",
                "line_height",
                "line_exact",
                "space_before",
                "space_after",
                "mar_l",
                "indent",
                "bullet",
            ],
            "paragraph",
        )?;
        if !patch["line_height"].is_null() && !patch["line_exact"].is_null() {
            return Err("line height and exact line spacing are mutually exclusive".into());
        }
        let mut attrs = vec![];
        if let Some(a) = patch.get("align") {
            attrs.push((
                "algn",
                a.as_str().map(|s| {
                    match s {
                        "left" => "l",
                        "right" => "r",
                        "center" => "ctr",
                        "justify" => "just",
                        _ => s,
                    }
                    .to_string()
                }),
            ))
        }
        for (k, tag) in [("level", "lvl"), ("mar_l", "marL"), ("indent", "indent")] {
            if let Some(v) = patch.get(k) {
                attrs.push((tag, v.as_i64().map(|n| n.to_string())))
            }
        }
        let mut kids: Vec<(&[&str], String)> = vec![];
        for (key, tag, unit, factor) in [
            ("line_height", "a:lnSpc", "spcPct", 1000.),
            ("line_exact", "a:lnSpc", "spcPts", 100.),
            ("space_before", "a:spcBef", "spcPts", 100.),
            ("space_after", "a:spcAft", "spcPts", 100.),
        ] {
            if patch.get(key).is_none() {
                continue;
            }
            if (key == "line_height" && !patch["line_exact"].is_null())
                || (key == "line_exact"
                    && patch.get("line_height").is_some()
                    && patch[key].is_null())
            {
                continue;
            }
            let child = patch[key]
                .as_f64()
                .map(|v| {
                    format!(
                        r#"<{tag}><a:{unit} val="{}"/></{tag}>"#,
                        (factor * v).round_ties_even() as i64
                    )
                })
                .unwrap_or_default();
            let tags: &[&str] = match tag {
                "a:lnSpc" => &["a:lnSpc"],
                "a:spcBef" => &["a:spcBef"],
                _ => &["a:spcAft"],
            };
            kids.push((tags, child));
        }
        if let Some(b) = patch.get("bullet") {
            let tag = match b["type"].as_str() {
                Some("char") => format!(
                    r#"<a:buChar char="{}"/>"#,
                    attr(b["char"].as_str().unwrap_or("•"))
                ),
                Some("number") => format!(
                    r#"<a:buAutoNum type="{}"/>"#,
                    attr(b["num_type"].as_str().unwrap_or("arabicPeriod"))
                ),
                Some("none") => "<a:buNone/>".into(),
                _ => String::new(),
            };
            kids.push((&["a:buNone", "a:buAutoNum", "a:buChar", "a:buBlip"], tag));
        }
        self.edit_element(index, id, |raw, node| {
            let mut edits = vec![];
            for (i, p) in node
                .child("p:txBody")
                .ok_or("missing text body")?
                .named("a:p")
                .enumerate()
            {
                if selected.contains(&i) {
                    edits.push(property_edit(raw, p, "a:pPr", &attrs, &kids)?)
                }
            }
            apply_spans(raw.to_owned(), edits)
        })
    }
}
fn property_edit(
    raw: &str,
    parent: &XNode,
    tag: &str,
    attrs: &[(&str, Option<String>)],
    children: &[(&[&str], String)],
) -> Result<Edit, String> {
    if let Some(n) = parent.child(tag) {
        return Ok((n.start, n.end, patch_node(raw, n, attrs, children)?));
    }
    let blank = format!(r#"<{tag} xmlns:a="{A_NS}"/>"#);
    let fresh = patch_node(&blank, &parse_xml(&blank)?, attrs, children)?;
    Ok(insert_inside(raw, parent, fresh, Some(parent.open_end)))
}
fn span_value(cell: &crate::core::models::primitives::JsonMap, name: &str) -> usize {
    cell.get(name)
        .and_then(Value::as_u64)
        .and_then(|n| usize::try_from(n).ok())
        .unwrap_or(1)
}
fn add_band(
    raw: &str,
    parent: &XNode,
    name: &str,
    pos: usize,
    insert: Option<String>,
) -> Result<Edit, String> {
    let parts = parent.named(name).collect::<Vec<_>>();
    if let Some(text) = insert {
        let at = parts
            .get(pos)
            .map(|n| n.start)
            .or_else(|| parts.last().map(|n| n.end));
        Ok(insert_inside(raw, parent, text, at))
    } else {
        let n = parts.get(pos).ok_or("table grid is not rectangular")?;
        Ok((n.start, n.end, String::new()))
    }
}
fn total(values: &[i64]) -> Result<i64, String> {
    values.iter().try_fold(0i64, |a, &b| {
        a.checked_add(b)
            .ok_or_else(|| "table dimensions overflow".to_string())
    })
}

impl PptxDocument {
    fn table_element(&self, index: usize, id: &str) -> Result<&Element, String> {
        let e = self.require_element(index, id)?;
        if e.r#type != "table" {
            return Err(format!("element {id} is not a table"));
        }
        Ok(e)
    }
    pub fn edit_table_cell(
        &mut self,
        index: usize,
        id: &str,
        row: usize,
        col: usize,
        changes: &Value,
    ) -> Result<Element, String> {
        let e = self.table_element(index, id)?;
        if row >= e.row_heights.len() {
            return Err(format!("table row {row} is out of range"));
        }
        if col >= e.col_widths.len() {
            return Err(format!("table column {col} is out of range"));
        }
        let cell = e
            .rows
            .get(row)
            .and_then(|r| r.get(col))
            .ok_or("table cell is missing")?;
        if cell["merged"] == true {
            return Err("target the top-left cell of the merged range".into());
        }
        let text = changes["text"].as_str();
        let font = changes["font"].as_object().filter(|o| !o.is_empty());
        let empty = cell
            .get("text")
            .is_none_or(|t| t["paragraphs"][0]["runs"][0].is_null());
        let namespaces = e.anchor.namespaces.clone();
        self.edit_element(index, id, |raw, node| {
            let tc = node
                .deep("a:tbl")
                .and_then(|n| n.named("a:tr").nth(row))
                .and_then(|r| r.named("a:tc").nth(col))
                .ok_or("table cell is missing")?;
            let mut edits = vec![];
            if !changes["fill"].is_null() {
                edits.push(cell_fill(raw, tc, &changes["fill"])?)
            }
            if text.is_some() || font.is_some() {
                let fresh = || {
                    text_xml(Some(&single_text(text.unwrap_or(""))))
                        .map(|s| s.replace("p:txBody", "a:txBody"))
                };
                let old = tc.child("a:txBody");
                let mut body = if let Some(prev) = old.filter(|_| !empty) {
                    let source = prev.raw(raw);
                    let b = super::xmlutil::parse_fragment(source, &namespaces)?;
                    if let Some(text) = text {
                        apply_spans(source.to_owned(), patch_body_text(source, &b, text, true)?)?
                    } else if b.all("a:r").is_empty() {
                        fresh()?
                    } else {
                        source.to_owned()
                    }
                } else {
                    fresh()?
                };
                if let Some(font) = font {
                    let b = super::xmlutil::parse_fragment(&body, &namespaces)?;
                    let styles = font_edits(&body, &b, &Value::Object(font.clone()))?;
                    body = apply_spans(body, styles)?;
                }
                if let Some(n) = old {
                    edits.push((n.start, n.end, body))
                } else {
                    edits.push(insert_inside(raw, tc, body, Some(tc.open_end)))
                }
            }
            apply_spans(raw.to_owned(), edits)
        })
    }
    pub fn set_table_dimensions(
        &mut self,
        index: usize,
        id: &str,
        cols: Option<Vec<i64>>,
        rows: Option<Vec<i64>>,
    ) -> Result<Element, String> {
        let e = self.table_element(index, id)?;
        if cols.as_ref().is_some_and(|v| v.len() != e.col_widths.len()) {
            return Err("table column widths must match the number of columns".into());
        }
        if rows
            .as_ref()
            .is_some_and(|v| v.len() != e.row_heights.len())
        {
            return Err("table row heights must match the number of rows".into());
        }
        let mut patch = json!({});
        if let Some(values) = &cols {
            patch["cx"] = json!(total(values)?)
        }
        if let Some(values) = &rows {
            patch["cy"] = json!(total(values)?)
        }
        self.edit_element(index, id, |raw, node| {
            let table = node.deep("a:tbl").ok_or("table grid is missing")?;
            let mut edits = vec![];
            let mut resize = |n: &XNode, key: &str, v: i64| {
                let tag = attributes(&raw[n.start..n.open_end], &[(key, Some(&v.to_string()))]);
                edits.push((n.start, n.open_end, tag))
            };
            if let Some(cols) = cols {
                let grid = table.child("a:tblGrid").ok_or("table grid is missing")?;
                for (n, v) in grid.named("a:gridCol").zip(cols) {
                    resize(n, "w", v)
                }
            }
            if let Some(rows) = rows {
                for (n, v) in table.named("a:tr").zip(rows) {
                    resize(n, "h", v)
                }
            }
            apply_spans(raw.to_owned(), edits)
        })?;
        self.transform(index, id, &patch)
    }
    pub fn change_table_grid(
        &mut self,
        index: usize,
        id: &str,
        axis: &str,
        position: usize,
        size: Option<i64>,
    ) -> Result<Element, String> {
        let e = self.table_element(index, id)?;
        let rows = axis == "row";
        let mut widths = e.col_widths.clone();
        let mut heights = e.row_heights.clone();
        let dims = if rows { &mut heights } else { &mut widths };
        if size.is_none() && dims.len() <= 1 {
            return Err(format!("cannot delete the last table {axis}"));
        }
        if position > dims.len() - usize::from(size.is_none()) {
            return Err(format!("table {axis} {position} is out of range"));
        }
        for (y, row) in e.rows.iter().enumerate() {
            for (x, cell) in row.iter().enumerate() {
                let (start, span) = if rows {
                    (y, span_value(cell, "row_span"))
                } else {
                    (x, span_value(cell, "grid_span"))
                };
                if span > 1
                    && start <= position
                    && position < start.saturating_add(span)
                    && (size.is_none() || position > start)
                {
                    return Err(format!("table {axis} edit intersects a merged range"));
                }
            }
            if row.len() != e.col_widths.len() {
                return Err("table grid is not rectangular".into());
            }
        }
        if let Some(v) = size {
            dims.insert(position, v)
        } else {
            dims.remove(position);
        }
        let patch = json!({"cx":total(&widths)?,"cy":total(&heights)?});
        self.edit_element(index,id,|raw,node|{
            let table=node.deep("a:tbl").ok_or("table grid is missing")?;
            let cell=format!(r#"<a:tc xmlns:a="{A_NS}"><a:txBody><a:bodyPr/><a:lstStyle/><a:p/></a:txBody><a:tcPr/></a:tc>"#);
            let mut edits=vec![];
            if rows{
                let inserted=size.map(|v|format!(r#"<a:tr xmlns:a="{A_NS}" h="{v}">{}</a:tr>"#,cell.repeat(widths.len())));
                edits.push(add_band(raw,table,"a:tr",position,inserted)?);
            }else{
                let grid=table.child("a:tblGrid").ok_or("table grid is missing")?;
                let inserted=size.map(|v|format!(r#"<a:gridCol xmlns:a="{A_NS}" w="{v}"/>"#));
                edits.push(add_band(raw,grid,"a:gridCol",position,inserted)?);
                for row in table.named("a:tr"){edits.push(add_band(raw,row,"a:tc",position,size.map(|_|cell.clone()))?)}
            }
            apply_spans(raw.to_owned(),edits)
        })?;
        self.transform(index, id, &patch)
    }
    pub fn merge_table_cells(
        &mut self,
        index: usize,
        id: &str,
        row: usize,
        col: usize,
        op: &Value,
        unmerge: bool,
    ) -> Result<Element, String> {
        let e = self.require_element(index, id)?;
        let anchor = e
            .rows
            .get(row)
            .and_then(|r| r.get(col))
            .ok_or("table cell is missing")?;
        if anchor["merged"] == true {
            return Err("target the top-left cell of the merged range".into());
        }
        let height = if unmerge {
            span_value(anchor, "row_span")
        } else {
            op["row_span"].as_u64().unwrap_or(1) as usize
        };
        let width = if unmerge {
            span_value(anchor, "grid_span")
        } else {
            op["col_span"].as_u64().unwrap_or(1) as usize
        };
        if height.saturating_mul(width) < 2 {
            return Err("merged range must cover at least two cells".into());
        }
        let bottom = row.saturating_add(height);
        let right = col.saturating_add(width);
        if bottom > e.rows.len() || e.rows[row..bottom].iter().any(|r| r.len() < right) {
            return Err("merged range exceeds the table grid".into());
        }
        if !unmerge
            && e.rows[row..bottom]
                .iter()
                .flat_map(|r| &r[col..right])
                .any(|c| {
                    c["merged"] == true
                        || span_value(c, "row_span") > 1
                        || span_value(c, "grid_span") > 1
                })
        {
            return Err("merged range overlaps an existing merge".into());
        }
        self.edit_element(index, id, |raw, node| {
            let mut edits = vec![];
            let table = node.deep("a:tbl").ok_or("table grid is missing")?;
            for (dy, tr) in table.named("a:tr").skip(row).take(height).enumerate() {
                for (dx, tc) in tr.named("a:tc").skip(col).take(width).enumerate() {
                    let attrs = [
                        (
                            "gridSpan",
                            (!unmerge && dx == 0 && width > 1).then(|| width.to_string()),
                        ),
                        (
                            "rowSpan",
                            (!unmerge && dy == 0 && height > 1).then(|| height.to_string()),
                        ),
                        ("hMerge", (!unmerge && dx > 0).then(|| "1".to_owned())),
                        ("vMerge", (!unmerge && dy > 0).then(|| "1".to_owned())),
                    ];
                    edits.push((tc.start, tc.end, patch_node(raw, tc, &attrs, &[])?));
                }
            }
            apply_spans(raw.to_owned(), edits)
        })
    }
}

fn anchored_xml(element: &Element) -> Result<String, String> {
    let raw = &element.anchor.original_xml;
    if raw.is_empty() {
        return element_xml(element);
    }
    let n = super::xmlutil::parse_fragment(raw, &element.anchor.namespaces)?;
    let mut opening = raw[n.start..n.open_end].to_owned();
    for (prefix, value) in &element.anchor.namespaces {
        let k = if prefix.is_empty() {
            "xmlns".to_owned()
        } else {
            format!("xmlns:{prefix}")
        };
        if !n.attrs.contains_key(&k) && prefix != "xml" && prefix != "xmlns" {
            opening = attributes(&opening, &[(&k, Some(value))])
        }
    }
    Ok(opening + &raw[n.open_end..])
}
fn siblings<'a>(elements: &'a [Element], id: &str) -> Option<&'a [Element]> {
    if elements.iter().any(|e| e.id == id) {
        return Some(elements);
    }
    elements.iter().find_map(|e| siblings(&e.children, id))
}
fn checked_i64(n: i128) -> Result<i64, String> {
    i64::try_from(n).map_err(|_| "drawing coordinate overflow".into())
}
impl PptxDocument {
    pub fn reorder_element(
        &mut self,
        index: usize,
        id: &str,
        to: usize,
    ) -> Result<Element, String> {
        let siblings = siblings(&self.slide(index)?.elements, id)
            .ok_or_else(|| format!("element not found: {id}"))?;
        if to >= siblings.len() {
            return Err(format!("stacking index out of range: {to}"));
        }
        let from = siblings.iter().position(|e| e.id == id).unwrap();
        if from == to {
            return Ok(siblings[from].clone());
        }
        let mut reordered = siblings.iter().collect::<Vec<_>>();
        let item = reordered.remove(from);
        reordered.insert(to, item);
        let raw = self.slide_xml(index)?;
        let mut edits = vec![];
        for (before, after) in siblings.iter().zip(reordered) {
            if before.id == after.id {
                continue;
            }
            let source = &before.anchor.original_xml;
            let offset = raw.find(source).ok_or("element source is missing")?;
            edits.push((
                offset,
                offset + source.len(),
                after.anchor.original_xml.clone(),
            ));
        }
        self.update_slide(index, &apply_spans(raw, edits)?)?;
        self.require_element(index, id).cloned()
    }
    pub fn arrange_elements(
        &mut self,
        index: usize,
        ids: &[String],
        mode: &str,
        reference: &str,
    ) -> Result<Vec<Element>, String> {
        let slide = self.slide(index)?;
        let vertical = matches!(mode, "top" | "middle" | "bottom" | "vertical");
        let axis = if vertical { "y" } else { "x" };
        let mut boxes = vec![];
        for id in ids {
            let e = slide
                .elements
                .iter()
                .find(|e| {
                    &e.id == id
                        && matches!(
                            e.r#type.as_str(),
                            "shape"
                                | "text"
                                | "picture"
                                | "group"
                                | "table"
                                | "chart"
                                | "connector"
                        )
                })
                .ok_or_else(|| {
                    format!("arrangement requires an editable top-level element: {id}")
                })?;
            let r = &e.transform.offset;
            let (pos, size) = if vertical { (r.y, r.cy) } else { (r.x, r.cx) };
            boxes.push((pos as i128, size as i128, id));
        }
        if boxes.is_empty() {
            return Err("arrangement requires at least one element".into());
        }
        let (start, end) = if reference == "slide" {
            (
                0,
                if vertical {
                    self.deck.size.cy as i128
                } else {
                    self.deck.size.cx as i128
                },
            )
        } else {
            (
                boxes.iter().map(|b| b.0).min().unwrap(),
                boxes.iter().map(|b| b.0 + b.1).max().unwrap(),
            )
        };
        if matches!(mode, "horizontal" | "vertical") {
            if boxes.len() < 2 {
                return Err("distribution requires at least two elements".into());
            }
            boxes.sort_by_key(|b| (b.0, b.1));
            let gap = (end - start - boxes.iter().map(|b| b.1).sum::<i128>()) as f64
                / (boxes.len() - 1) as f64;
            let mut pos = start as f64;
            for (_, size, id) in boxes {
                self.transform(index, id, &json!({(axis):pos.round_ties_even() as i64}))?;
                pos += size as f64 + gap;
            }
        } else {
            for (_, size, id) in boxes {
                let pos = match mode {
                    "right" | "bottom" => end - size,
                    "center" | "middle" => (start + end - size).div_euclid(2),
                    _ => start,
                };
                self.transform(index, id, &json!({(axis):checked_i64(pos)?}))?;
            }
        }
        ids.iter()
            .map(|id| self.require_element(index, id).cloned())
            .collect()
    }
    pub fn group(
        &mut self,
        index: usize,
        ids: &[String],
        name: Option<&str>,
    ) -> Result<Element, String> {
        let slide = self.slide(index)?;
        let set = ids.iter().collect::<HashSet<_>>();
        if set.len() != ids.len() {
            return Err("group element ids must be unique".into());
        }
        let mut members = Vec::new();
        let mut positions = Vec::new();
        for (i, e) in slide.elements.iter().enumerate() {
            if set.contains(&e.id) {
                members.push(e.clone());
                positions.push(i)
            }
        }
        if members.len() != ids.len() {
            return Err("group element was not found or is not top-level".into());
        }
        if members.len() < 2 {
            return Err("group requires at least two top-level elements".into());
        }
        if positions.last().unwrap() - positions[0] + 1 != members.len() {
            return Err("group elements must be contiguous to preserve z-order".into());
        }
        for m in members.iter().take(members.len() - 1) {
            let gap = &m.anchor.gap_after;
            if !gap.is_empty()
                && parse_xml(&format!("<root>{gap}</root>"))?
                    .tags()
                    .next()
                    .is_some()
            {
                return Err("cannot group across opaque container elements".into());
            }
        }
        let x = members.iter().map(|m| m.transform.offset.x).min().unwrap();
        let y = members.iter().map(|m| m.transform.offset.y).min().unwrap();
        let width = checked_i64(
            members
                .iter()
                .map(|m| m.transform.offset.x as i128 + m.transform.offset.cx as i128 - x as i128)
                .max()
                .unwrap(),
        )?;
        let height = checked_i64(
            members
                .iter()
                .map(|m| m.transform.offset.y as i128 + m.transform.offset.cy as i128 - y as i128)
                .max()
                .unwrap(),
        )?;
        let mut group = new_element(
            slide,
            "group",
            &json!({"name":name,"transform":{"x":x,"y":y,"cx":width,"cy":height}}),
            width,
            height,
        )?;
        group.child_offset = Some(group.transform.offset.clone());
        let raw = self.slide_xml(index)?;
        let mut edits = vec![];
        for m in &mut members {
            let source = &m.anchor.original_xml;
            let offset = raw.find(source).ok_or("element source is missing")?;
            edits.push((offset, offset + source.len(), String::new()));
            m.anchor.original_xml = anchored_xml(m)?;
            m.anchor.gap_after.clear();
        }
        group.children = members;
        edits[0].2 = element_xml(&group)?;
        self.update_slide(index, &apply_spans(raw, edits)?)?;
        self.require_element(index, &group.id).cloned()
    }
    pub fn ungroup(&mut self, index: usize, id: &str) -> Result<Vec<Element>, String> {
        let group = self
            .slide(index)?
            .elements
            .iter()
            .find(|g| g.id == id && g.r#type == "group")
            .ok_or_else(|| format!("group {id} was not found"))?
            .clone();
        let t = &group.transform;
        let mut transforms = vec![];
        if let Some(space) = group
            .child_offset
            .as_ref()
            .filter(|r| r.cx != 0 && r.cy != 0)
        {
            let sx = t.offset.cx as f64 / space.cx as f64;
            let sy = t.offset.cy as f64 / space.cy as f64;
            let (sin, cos) = (t.rot as f64 / 60000.).to_radians().sin_cos();
            let cx = t.offset.x as f64 + t.offset.cx as f64 / 2.;
            let cy = t.offset.y as f64 + t.offset.cy as f64 / 2.;
            for c in &group.children {
                let quarter = c.transform.rot.rem_euclid(10_800_000);
                if (sx - sy).abs() > 1e-9 * sx.abs().max(sy.abs())
                    && !matches!(quarter, 0 | 5_400_000)
                {
                    return Err("cannot ungroup a rotated child under nonuniform scaling".into());
                }
                let r = &c.transform.offset;
                let mut dx =
                    t.offset.x as f64 + (r.x as f64 + r.cx as f64 / 2. - space.x as f64) * sx - cx;
                let mut dy =
                    t.offset.y as f64 + (r.y as f64 + r.cy as f64 / 2. - space.y as f64) * sy - cy;
                if t.flip_h {
                    dx = -dx
                }
                if t.flip_v {
                    dy = -dy
                }
                let (sx, sy) = if quarter == 5_400_000 {
                    (sy, sx)
                } else {
                    (sx, sy)
                };
                let w = (r.cx as f64 * sx).round_ties_even() as i64;
                let h = (r.cy as f64 * sy).round_ties_even() as i64;
                let x = (cx + dx * cos - dy * sin - w as f64 / 2.).round_ties_even() as i64;
                let y = (cy + dx * sin + dy * cos - h as f64 / 2.).round_ties_even() as i64;
                let sign = if t.flip_h != t.flip_v { -1i128 } else { 1 };
                let angle =
                    (sign * c.transform.rot as i128 + t.rot as i128).rem_euclid(21_600_000) as i64;
                transforms.push((c.id.clone(),json!({"x":x,"y":y,"cx":w,"cy":h,"rot":angle,"flip_h":t.flip_h^c.transform.flip_h,"flip_v":t.flip_v^c.transform.flip_v})));
            }
        }
        let raw = self.slide_xml(index)?;
        let source = &group.anchor.original_xml;
        let offset = raw.find(source).ok_or("group source is missing")?;
        let mut replacement = group
            .changes
            .get("leading_gap")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        for c in &group.children {
            replacement += &anchored_xml(c)?;
            replacement += &c.anchor.gap_after
        }
        self.update_slide(
            index,
            &apply_spans(raw, vec![(offset, offset + source.len(), replacement)])?,
        )?;
        for (id, patch) in transforms {
            self.transform(index, &id, &patch)?;
        }
        group
            .children
            .iter()
            .map(|c| self.require_element(index, &c.id).cloned())
            .collect()
    }
}
