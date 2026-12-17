use super::xml_utils::{root, XNode};
use serde::Serialize;
#[derive(Clone, Debug, Serialize)]
pub struct BodyElement {
    pub name: String,
    pub start: usize,
    pub end: usize,
}
#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BodyScan {
    pub elements: Vec<BodyElement>,
    pub inner_start: usize,
    pub inner_end: usize,
}
pub fn scan_node(body: &XNode) -> BodyScan {
    let elements: Vec<_> = body
        .tags()
        .map(|n| BodyElement {
            name: n.name.clone(),
            start: n.start,
            end: n.end,
        })
        .collect();
    BodyScan {
        inner_start: elements.first().map_or(body.open_end, |n| n.start),
        inner_end: elements.last().map_or(body.open_end, |n| n.end),
        elements,
    }
}
pub fn scan_body(document_xml: &str) -> Result<BodyScan, String> {
    let n = root(document_xml)?;
    let body = if n.name == "w:body" {
        &n
    } else {
        n.deep("w:body")
            .ok_or("document.xml has no <w:body> element")?
    };
    Ok(scan_node(body))
}
