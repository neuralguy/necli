use super::{
    models::SourceInfo,
    xml_utils::{escape_xml_text, root, XNode},
};
use crate::core::model_mapper::string_repr;
use std::collections::{HashMap, HashSet};
pub const SOURCES_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/bibliography";
pub const CUSTOM_XML_REL_TYPE: &str =
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/customXml";
fn parse_one(n: &XNode) -> Result<SourceInfo, String> {
    let field = |tag: &str| {
        n.deep(&format!("b:{tag}"))
            .map(|c| c.text().trim().to_owned())
    };
    let tag = field("Tag")
        .filter(|s| !s.is_empty())
        .ok_or("source is missing a tag")?;
    let corporate = field("Corporate");
    let author = corporate
        .clone()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            [field("Last"), field("First")]
                .into_iter()
                .flatten()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(", ")
        });
    Ok(SourceInfo {
        tag,
        r#type: field("SourceType")
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "Misc".into()),
        author,
        title: field("Title").unwrap_or_default(),
        year: field("Year").unwrap_or_default(),
        publisher: ["Publisher", "JournalName", "InternetSiteTitle"]
            .into_iter()
            .find_map(|k| field(k).filter(|s| !s.is_empty())),
        url: field("URL"),
        corporate_author: corporate.is_some(),
    })
}
pub fn parse_sources_xml(xml: &str) -> Result<Vec<SourceInfo>, String> {
    let n = root(xml)?;
    if n.name == "b:Source" {
        return Ok(vec![parse_one(&n)?]);
    }
    n.all("b:Source").into_iter().map(parse_one).collect()
}
fn source_xml(s: &SourceInfo) -> Result<String, String> {
    let tag = |key: &str, v: &str| -> Result<String, String> {
        if v.is_empty() {
            return Ok(String::new());
        }
        Ok(format!("<b:{key}>{}</b:{key}>", escape_xml_text(v)?))
    };
    let mut out = format!(
        "<b:Source>{}{}",
        tag("Tag", &s.tag)?,
        tag("SourceType", &s.r#type)?
    );
    if !s.author.is_empty() {
        out.push_str("<b:Author><b:Author>");
        if s.corporate_author {
            out.push_str(&tag("Corporate", &s.author)?)
        } else {
            let (last, first) = s
                .author
                .split_once(',')
                .map(|(a, b)| (a.trim(), b.trim()))
                .unwrap_or((&s.author, ""));
            out.push_str(&format!(
                "<b:NameList><b:Person>{}{}</b:Person></b:NameList>",
                tag("Last", last)?,
                tag("First", first)?
            ))
        }
        out.push_str("</b:Author></b:Author>")
    }
    let publisher = match s.r#type.as_str() {
        "JournalArticle" => "JournalName",
        "InternetSite" => "InternetSiteTitle",
        _ => "Publisher",
    };
    Ok(format!(
        "{out}{}{}{}{}</b:Source>",
        tag("Title", &s.title)?,
        tag("Year", &s.year)?,
        tag(publisher, s.publisher.as_deref().unwrap_or(""))?,
        tag("URL", s.url.as_deref().unwrap_or(""))?
    ))
}
pub fn build_sources_xml(sources: &[SourceInfo], original: Option<&str>) -> Result<String, String> {
    let mut out = format!(
        r#"<b:Sources SelectedStyle="\APASixthEditionOfficeOnline.xsl" StyleName="APA" Version="6" xmlns:b="{SOURCES_NS}" xmlns="{SOURCES_NS}">"#
    );
    let mut old = HashMap::new();
    if let Some(xml) = original {
        let n = root(xml)?;
        if n.name == "b:Sources" {
            out = xml[n.start..n.open_end]
                .trim_end_matches('>')
                .trim_end_matches('/')
                .to_owned()
                + ">"
        }
        for c in n.all("b:Source") {
            let parsed = parse_one(c)?;
            let key = parsed.tag.clone();
            if old.insert(key.clone(), (c.raw(xml), parsed)).is_some() {
                return Err(format!("duplicate source tag: {key}"));
            }
        }
    }
    let mut seen = HashSet::new();
    for s in sources {
        if s.tag.is_empty() || !seen.insert(&s.tag) {
            return Err(format!(
                "missing or duplicate source tag: {}",
                string_repr(&s.tag)
            ));
        }
        let mut generated = source_xml(s)?;
        if let Some((raw, prev)) = old.get(&s.tag) {
            if prev == s {
                out.push_str(raw);
                continue;
            }
            if prev.author == s.author && s.corporate_author && raw.contains("<b:Corporate>") {
                if let (Some(old), Some(new)) = (
                    root(raw)?.child("b:Author"),
                    root(&generated)?.child("b:Author"),
                ) {
                    generated.replace_range(new.start..new.end, old.raw(raw));
                }
            }
        }
        out.push_str(&generated)
    }
    Ok(out + "</b:Sources>")
}
pub fn build_sources_item_props_xml() -> String {
    format!("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n<ds:datastoreItem ds:itemID=\"{{{}}}\" xmlns:ds=\"http://schemas.openxmlformats.org/officeDocument/2006/customXml\"><ds:schemaRefs><ds:schemaRef ds:uri=\"{SOURCES_NS}\"/></ds:schemaRefs></ds:datastoreItem>",uuid::Uuid::new_v4().to_string().to_uppercase())
}
