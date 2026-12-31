use lopdf::{dictionary, Document, Object, Stream};
use serde_json::{json, Value};

const DC: &str = "http://purl.org/dc/elements/1.1/";
const RDF: &str = "http://www.w3.org/1999/02/22-rdf-syntax-ns#";
const PDF: &str = "http://ns.adobe.com/pdf/1.3/";
const XMP: &str = "http://ns.adobe.com/xap/1.0/";
const FIELDS: [(&str, &str, &str); 6] = [
    ("title", DC, "title"),
    ("author", DC, "creator"),
    ("subject", DC, "description"),
    ("keywords", PDF, "Keywords"),
    ("creator", XMP, "CreatorTool"),
    ("producer", PDF, "Producer"),
];

fn packet(doc: &Document) -> Result<Option<String>, String> {
    let cat = doc.catalog().map_err(|e| e.to_string())?;
    if !cat.has(b"Metadata") {
        return Ok(None);
    }
    let stream = cat
        .get_deref(b"Metadata", doc)
        .and_then(Object::as_stream)
        .map_err(|e| e.to_string())?;
    let bytes = super::streams::decode(stream)?;
    String::from_utf8(bytes)
        .map(Some)
        .map_err(|e| format!("Unsupported XMP encoding: {e}"))
}

pub(super) fn read(doc: &Document) -> Result<Value, String> {
    let mut result = json!({});
    let Some(xml) = packet(doc)? else {
        return Ok(result);
    };
    let tree = roxmltree::Document::parse(&xml).map_err(|e| format!("Invalid XMP: {e}"))?;
    for (field, ns, key) in FIELDS {
        for n in tree.descendants().filter(|n| n.is_element()) {
            if let Some(s) = n.attribute((ns, key)) {
                result[field] = s.into();
                break;
            }
            if n.has_tag_name((ns, key)) {
                if let Some(s) = n
                    .descendants()
                    .find(|c| c.is_text() && !c.text().unwrap_or_default().trim().is_empty())
                    .and_then(|c| c.text())
                {
                    result[field] = s.into();
                    break;
                }
            }
        }
    }
    Ok(result)
}

pub(super) fn update(
    doc: &mut Document,
    values: &serde_json::Map<String, Value>,
) -> Result<(), String> {
    let mut xml=packet(doc)?.unwrap_or_else(||format!("<x:xmpmeta xmlns:x=\"adobe:ns:meta/\"><rdf:RDF xmlns:rdf=\"{RDF}\"></rdf:RDF></x:xmpmeta>"));
    let tree =
        roxmltree::Document::parse(&xml).map_err(|e| format!("Cannot update invalid XMP: {e}"))?;
    let rdf = tree
        .descendants()
        .find(|n| n.has_tag_name((RDF, "RDF")))
        .ok_or("Missing XMP RDF container")?;
    let range = rdf.range();
    let end = xml[range.clone()]
        .rfind("</")
        .ok_or("Invalid XMP RDF container")?
        + range.start;
    let mut description=format!("<rdf:Description xmlns:rdf=\"{RDF}\" xmlns:dc=\"{DC}\" xmlns:pdf=\"{PDF}\" xmlns:xmp=\"{XMP}\" rdf:about=\"\">");
    let mut remove = Vec::new();
    for (field, ns, key) in FIELDS {
        let Some(value) = values.get(field).and_then(Value::as_str) else {
            continue;
        };
        if value
            .chars()
            .any(|c| c < ' ' && !matches!(c, '\n' | '\r' | '\t'))
        {
            return Err(format!("Invalid XML character in {field}"));
        }
        let s = quick_xml::escape::escape(value);
        for node in rdf.descendants().filter(|n| n.is_element()) {
            if node.has_tag_name((ns, key)) {
                remove.push(node.range());
            }
            if let Some(a) = node.attribute_node((ns, key)) {
                remove.push(a.range());
            }
        }
        let tag = match ns {
            DC => "dc",
            PDF => "pdf",
            _ => "xmp",
        };
        let content = match field {
            "author" => format!("<rdf:Seq><rdf:li>{s}</rdf:li></rdf:Seq>"),
            "title" | "subject" => {
                format!("<rdf:Alt><rdf:li xml:lang=\"x-default\">{s}</rdf:li></rdf:Alt>")
            }
            _ => s.into_owned(),
        };
        description.push_str(&format!("<{tag}:{key}>{content}</{tag}:{key}>"));
    }
    description.push_str("</rdf:Description>");
    remove.sort_by_key(|r| r.start);
    xml.insert_str(end, &description);
    let mut last = end;
    for r in remove.into_iter().rev() {
        if r.end > last {
            return Err("Overlapping XMP fields".into());
        }
        last = r.start;
        xml.replace_range(r, "");
    }
    roxmltree::Document::parse(&xml).map_err(|e| e.to_string())?;
    let id = doc.add_object(Stream::new(
        dictionary! {"Type"=>"Metadata","Subtype"=>"XML"},
        xml.into_bytes(),
    ));
    doc.catalog_mut()
        .map_err(|e| e.to_string())?
        .set("Metadata", id);
    Ok(())
}
