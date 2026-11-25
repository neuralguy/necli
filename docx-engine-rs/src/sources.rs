use crate::archive::XML_DECL;
use crate::edit::Editor;
use crate::xml::{self, escape_text};
use serde_json::{json, Value};

const BIB_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/bibliography";

fn field(source: roxmltree::Node<'_, '_>, name: &str) -> Option<String> {
    source
        .descendants()
        .find(|n| n.is_element() && n.tag_name().name() == name)
        .map(|n| {
            n.descendants()
                .filter(|c| c.is_text())
                .filter_map(|c| c.text())
                .collect::<Vec<_>>()
                .join("")
        })
}

pub fn parse_sources(xml: &str) -> Vec<Value> {
    let Ok(doc) = xml::parse(xml) else {
        return Vec::new();
    };
    let mut sources = Vec::new();

    for source in doc
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "Source")
    {
        let Some(tag) = field(source, "Tag").filter(|v| !v.is_empty()) else {
            continue;
        };
        let type_name = field(source, "SourceType").unwrap_or_else(|| "Misc".into());
        let author = field(source, "Corporate")
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| {
                [field(source, "Last"), field(source, "First")]
                    .into_iter()
                    .flatten()
                    .filter(|v| !v.is_empty())
                    .collect::<Vec<_>>()
                    .join(", ")
            });
        let mut entry = json!({
            "tag": tag,
            "type": type_name,
            "author": author,
            "title": field(source, "Title").unwrap_or_default(),
            "year": field(source, "Year").unwrap_or_default()
        });

        if let Some(publisher) = field(source, "Publisher")
            .or_else(|| field(source, "JournalName"))
            .or_else(|| field(source, "InternetSiteTitle"))
        {
            entry["publisher"] = json!(publisher);
        }

        if let Some(url) = field(source, "URL") {
            entry["url"] = json!(url);
        }

        sources.push(entry);
    }

    sources
}

fn tag_value(name: &str, value: Option<&str>) -> String {
    value
        .filter(|v| !v.is_empty())
        .map(|v| format!("<b:{name}>{}</b:{name}>", escape_text(v)))
        .unwrap_or_default()
}

fn source_xml(source: &Value) -> Result<String, String> {
    let tag = source["tag"].as_str().ok_or("source.tag required")?;
    let kind = source["type"].as_str().unwrap_or("Misc");
    let author = source["author"].as_str().unwrap_or("");
    let publisher_key = match kind {
        "JournalArticle" => "JournalName",
        "InternetSite" => "InternetSiteTitle",
        _ => "Publisher",
    };
    let author_xml = if author.is_empty() {
        String::new()
    } else {
        let (last, first) = author.split_once(',').unwrap_or((author, ""));
        format!("<b:Author><b:Author><b:NameList><b:Person>{}{}</b:Person></b:NameList></b:Author></b:Author>",
            tag_value("Last", Some(last.trim())), tag_value("First", Some(first.trim())))
    };

    Ok(format!(
        "<b:Source>{}{}{author_xml}{}{}{}{}</b:Source>",
        tag_value("Tag", Some(tag)),
        tag_value("SourceType", Some(kind)),
        tag_value("Title", source["title"].as_str()),
        tag_value("Year", source["year"].as_str()),
        tag_value(publisher_key, source["publisher"].as_str()),
        tag_value("URL", source["url"].as_str())
    ))
}

pub fn update_sources(editor: &mut Editor, sources: &[Value]) -> Result<(), String> {
    let existing = editor
        .archive
        .entries
        .keys()
        .find(|name| {
            name.starts_with("customXml/item")
                && name.ends_with(".xml")
                && !name.contains("Props")
                && editor
                    .archive
                    .optional_xml(name)
                    .is_some_and(|xml| xml.contains("<b:Sources"))
        })
        .cloned();
    let old_xml = existing
        .as_ref()
        .and_then(|name| editor.archive.optional_xml(name));
    let mut originals = std::collections::HashMap::new();

    if let Some(xml) = &old_xml {
        if let Ok(doc) = xml::parse(xml) {
            for node in doc
                .descendants()
                .filter(|n| n.is_element() && n.tag_name().name() == "Source")
            {
                let source = xml::raw(xml, node);
                let parsed = parse_sources(&format!(
                    "<b:Sources xmlns:b=\"{BIB_NS}\">{source}</b:Sources>"
                ));

                if let Some(first) = parsed.first() {
                    if let Some(tag) = first["tag"].as_str() {
                        originals.insert(tag.to_string(), (first.clone(), source.to_string()));
                    }
                }
            }
        }
    }

    let mut body = String::new();

    for source in sources {
        let tag = source["tag"].as_str().ok_or("source.tag required")?;

        if let Some((old, raw)) = originals.get(tag) {
            let check = ["type", "author", "title", "year", "publisher", "url"];
            if check.iter().all(|key| old[*key] == source[*key]) {
                body.push_str(raw);
                continue;
            }
        }

        body.push_str(&source_xml(source)?);
    }

    let root_open = if let Some(existing) = old_xml.as_deref() {
        let doc = xml::parse(existing)?;
        let root = doc.root_element();
        existing[root.range().start..root.range().end].find('>').map(|n| existing[root.range().start..root.range().start + n + 1].to_string())
    } else {
        None
    }.unwrap_or_else(|| format!("<b:Sources SelectedStyle=\"\\APASixthEditionOfficeOnline.xsl\" StyleName=\"APA\" Version=\"6\" xmlns:b=\"{BIB_NS}\" xmlns=\"{BIB_NS}\">"));

    let xml = format!("{XML_DECL}{root_open}{body}</b:Sources>");
    let path = if let Some(existing) = existing {
        existing
    } else {
        let mut index = 1;

        while editor
            .archive
            .entries
            .contains_key(&format!("customXml/item{index}.xml"))
        {
            index += 1;
        }

        let props_path = format!("customXml/itemProps{index}.xml");
        let props = format!("{XML_DECL}<ds:datastoreItem ds:itemID=\"{{4A8D2934-D5B1-4C15-A6F4-7A1B2C3D4E5F}}\" xmlns:ds=\"http://schemas.openxmlformats.org/officeDocument/2006/customXml\"><ds:schemaRefs><ds:schemaRef ds:uri=\"{BIB_NS}\"/></ds:schemaRefs></ds:datastoreItem>");
        editor.archive.set_xml(&props_path, props);
        editor.ensure_part(
            &props_path,
            "application/vnd.openxmlformats-officedocument.customXmlProperties+xml",
        );
        editor.archive.set_xml(&format!("customXml/_rels/item{index}.xml.rels"), format!("{XML_DECL}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/customXmlProps\" Target=\"itemProps{index}.xml\"/></Relationships>"));
        editor.alloc_rel("customXml", &format!("../customXml/item{index}.xml"), false);
        format!("customXml/item{index}.xml")
    };

    editor.archive.set_xml(&path, xml);
    Ok(())
}
