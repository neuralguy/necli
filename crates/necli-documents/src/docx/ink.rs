use super::xml_utils::{escape_xml_attr, root, XNode, EMU_PER_PX};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
pub const INK_NAME_PREFIX: &str = "necli-ink";
pub const INK_MEDIA_PREFIX: &str = "necliink";
pub const A_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/main";
pub const PIC_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/picture";
pub const WP_NS: &str = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing";
pub const R_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
fn ink_runs(n: &XNode) -> Vec<&XNode> {
    let mut out = if n.name == "w:r" {
        vec![n]
    } else {
        n.all("w:r")
    };
    out.retain(|n| {
        n.path("w:drawing/wp:anchor/wp:docPr")
            .and_then(|d| d.attr("name"))
            .is_some_and(|s| s.split_whitespace().next() == Some(INK_NAME_PREFIX))
    });
    out
}
pub fn strip_ink_runs(xml: &str) -> String {
    let mut out = xml.to_owned();
    if !xml.contains(INK_NAME_PREFIX) {
        return out;
    }
    if let Ok(n) = root(xml) {
        for run in ink_runs(&n).iter().rev() {
            out.replace_range(run.start..run.end, "")
        }
    }
    out
}
pub fn find_ink_runs(xml: &str) -> Vec<JsonMap> {
    if !xml.contains(INK_NAME_PREFIX) {
        return vec![];
    }
    let Ok(node) = root(xml) else { return vec![] };
    ink_runs(&node).into_iter().map(|run|{
        let offset=|k:&str|run.deep(k).and_then(|e|e.child("wp:posOffset")).and_then(|n|n.text().parse::<i64>().ok()).unwrap_or(0) as f64/EMU_PER_PX as f64;
        let size=|k:&str|run.deep("wp:extent").and_then(|n|n.num(k)).unwrap_or(0) as f64/EMU_PER_PX as f64;
        json!({"xml":run.raw(xml),"offsetXPx":offset("wp:positionH"),"offsetYPx":offset("wp:positionV"),"widthPx":size("cx"),"heightPx":size("cy"),"payload":run.deep("wp:docPr").and_then(|n|n.attr("descr")),"embedRId":run.deep("a:blip").and_then(|n|n.attr("r:embed"))}).as_object().unwrap().clone()
    }).collect()
}
pub fn inject_ink_runs_into_paragraph(xml: &str, runs: &str) -> Option<String> {
    let n = root(xml).ok()?;
    if n.name != "w:p" {
        return None;
    }
    if n.open_end == n.end {
        return Some(format!("{}>{runs}</w:p>", &xml[..n.end - 2]));
    }
    let i = xml.rfind("</w:p>")?;
    Some(format!("{}{runs}{}", &xml[..i], &xml[i..]))
}
pub fn anchored_ink_run_xml(ink: &Value, r_id: &str, doc_pr_id: i64) -> Result<String, String> {
    let number = |k: &str, default: Option<f64>| {
        ink.get(k)
            .map(|v| v.as_f64().or_else(|| v.as_str()?.parse().ok()))
            .unwrap_or(default)
            .ok_or("ink dimensions/offsets/id must be numeric")
    };
    let width = number("widthPx", None)?;
    let height = number("heightPx", None)?;
    let ox = number("offsetXPx", Some(0.))?;
    let oy = number("offsetYPx", Some(0.))?;
    if ![width, height, ox, oy].into_iter().all(f64::is_finite)
        || width <= 0.
        || height <= 0.
        || doc_pr_id < 0
    {
        return Err("ink dimensions must be finite positive values and id non-negative".into());
    }
    let emu = |v: f64| (v * EMU_PER_PX as f64).round_ties_even() as i64;
    let (cx, cy, x, y) = (emu(width).max(1), emu(height).max(1), emu(ox), emu(oy));
    let name = format!("{INK_NAME_PREFIX} {doc_pr_id}");
    let descr = if let Some(s) = ink["payload"].as_str().filter(|s| !s.is_empty()) {
        format!(" descr=\"{}\"", escape_xml_attr(s)?)
    } else {
        String::new()
    };
    let rel_height = 251658240i128 + doc_pr_id as i128;
    let r_id = escape_xml_attr(r_id)?;
    Ok(format!(
        r###"<w:r><w:drawing><wp:anchor xmlns:wp="{WP_NS}" distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{rel_height}" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="column"><wp:posOffset>{x}</wp:posOffset></wp:positionH><wp:positionV relativeFrom="paragraph"><wp:posOffset>{y}</wp:posOffset></wp:positionV><wp:extent cx="{cx}" cy="{cy}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/><wp:docPr id="{doc_pr_id}" name="{name}"{descr}/><wp:cNvGraphicFramePr/><a:graphic xmlns:a="{A_NS}"><a:graphicData uri="{PIC_NS}"><pic:pic xmlns:pic="{PIC_NS}"><pic:nvPicPr><pic:cNvPr id="{doc_pr_id}" name="{name}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip xmlns:r="{R_NS}" r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>"###
    ))
}
