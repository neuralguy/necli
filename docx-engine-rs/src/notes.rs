use crate::archive::{REL_NS, W_NS, XML_DECL};
use crate::xml::{self, escape_attr, escape_text, is_w, text};
use serde_json::Value;

fn structural_notes(kind: &str) -> String {
    let reference = format!("w:{kind}");
    format!(
        "<{reference} w:type=\"separator\" w:id=\"-1\"><w:p><w:pPr><w:spacing w:after=\"0\" w:line=\"240\" w:lineRule=\"auto\"/></w:pPr><w:r><w:separator/></w:r></w:p></{reference}><{reference} w:type=\"continuationSeparator\" w:id=\"0\"><w:p><w:pPr><w:spacing w:after=\"0\" w:line=\"240\" w:lineRule=\"auto\"/></w:pPr><w:r><w:continuationSeparator/></w:r></w:p></{reference}>"
    )
}

fn note_xml(kind: &str, note: &Value) -> Result<String, String> {
    let id = note["id"].as_str().ok_or("note.id required")?;
    let content = note["text"].as_str().ok_or("note.text required")?;
    let reference = if kind == "footnote" {
        "footnoteRef"
    } else {
        "endnoteRef"
    };
    let mut xml = format!("<w:{kind} w:id=\"{}\">", escape_attr(id));

    for (index, line) in content.split('\n').enumerate() {
        xml.push_str("<w:p>");

        if index == 0 {
            xml.push_str(&format!("<w:r><w:rPr><w:vertAlign w:val=\"superscript\"/></w:rPr><w:{reference}/></w:r><w:r><w:t xml:space=\"preserve\"> </w:t></w:r>"));
        }

        if !line.is_empty() {
            xml.push_str(&format!(
                "<w:r><w:t xml:space=\"preserve\">{}</w:t></w:r>",
                escape_text(line)
            ));
        }

        xml.push_str("</w:p>");
    }

    xml.push_str(&format!("</w:{kind}>"));
    Ok(xml)
}

pub fn build_notes(kind: &str, notes: &[Value], existing: Option<&str>) -> Result<String, String> {
    if !matches!(kind, "footnote" | "endnote") {
        return Err(format!("unsupported note kind: {kind}"));
    }

    let mut structural = String::new();
    let mut original_notes = std::collections::HashMap::new();

    if let Some(xml) = existing {
        let doc = xml::parse(xml)?;

        for node in doc.root_element().children().filter(|n| is_w(*n, kind)) {
            let raw = xml::raw(xml, node);

            if node.attribute((W_NS, "type")).is_some() {
                structural.push_str(raw);
            } else if let Some(id) = node.attribute((W_NS, "id")) {
                let paras = node
                    .children()
                    .filter(|n| is_w(*n, "p"))
                    .map(text)
                    .collect::<Vec<_>>();
                let visible = paras.join("\n");
                original_notes.insert(
                    id.to_string(),
                    (visible.trim_start().to_string(), raw.to_owned()),
                );
            }
        }
    }

    if structural.is_empty() {
        structural = structural_notes(kind);
    }

    let mut body = String::new();

    for note in notes {
        let id = note["id"].as_str().ok_or("note.id required")?;
        let text = note["text"].as_str().ok_or("note.text required")?;

        if let Some((previous, original)) = original_notes.get(id) {
            if previous == text {
                body.push_str(original);
                continue;
            }
        }

        body.push_str(&note_xml(kind, note)?);
    }

    Ok(format!("{XML_DECL}<w:{kind}s xmlns:w=\"{W_NS}\" xmlns:r=\"{REL_NS}\">{structural}{body}</w:{kind}s>"))
}

pub fn build_comments(
    comments: &[Value],
    existing: Option<&str>,
) -> Result<(String, Option<String>), String> {
    let mut originals = std::collections::HashMap::new();

    if let Some(xml) = existing {
        let doc = xml::parse(xml)?;

        for node in doc
            .root_element()
            .children()
            .filter(|n| is_w(*n, "comment"))
        {
            let Some(id) = node.attribute((W_NS, "id")) else {
                continue;
            };
            let content = node
                .children()
                .filter(|n| is_w(*n, "p"))
                .map(text)
                .collect::<Vec<_>>()
                .join("\n");
            originals.insert(id.to_owned(), (content, xml::raw(xml, node).to_owned()));
        }
    }

    let mut xml = String::new();
    let mut extended = String::new();
    let mut parent_ids = std::collections::HashMap::new();

    for (i, comment) in comments.iter().enumerate() {
        let id = comment["id"].as_str().ok_or("comment.id required")?;
        let id_num = id
            .parse::<u64>()
            .map_err(|_| "comment.id must be numeric")?;
        let para_id = comment["paraId"]
            .as_str()
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("{:08X}", 0x10000000u64 + (i as u64 + 1) * 0x1111 + id_num));
        parent_ids.insert(id.to_owned(), para_id);
    }

    for comment in comments {
        let id = comment["id"].as_str().ok_or("comment.id required")?;
        let author = comment["author"]
            .as_str()
            .ok_or("comment.author required")?;
        let content = comment["text"].as_str().ok_or("comment.text required")?;

        if let Some((previous, original)) = originals.get(id) {
            if previous == content {
                xml.push_str(original);
                continue;
            }
        }

        let para_id = &parent_ids[id];
        let initials = comment["initials"]
            .as_str()
            .map(|s| format!(" w:initials=\"{}\"", escape_attr(s)))
            .unwrap_or_default();
        let date = comment["date"]
            .as_str()
            .map(|s| format!(" w:date=\"{}\"", escape_attr(s)))
            .unwrap_or_default();
        xml.push_str(&format!(
            "<w:comment w:id=\"{}\" w:author=\"{}\"{initials}{date}>",
            escape_attr(id),
            escape_attr(author)
        ));
        let paragraphs: Vec<&str> = content.split('\n').collect();

        for (index, p) in paragraphs.iter().enumerate() {
            let marker = if index + 1 == paragraphs.len() {
                format!(" w14:paraId=\"{}\"", escape_attr(para_id))
            } else {
                String::new()
            };
            xml.push_str(&format!(
                "<w:p{marker}><w:r><w:t xml:space=\"preserve\">{}</w:t></w:r></w:p>",
                escape_text(p)
            ));
        }

        xml.push_str("</w:comment>");
    }

    let needs_extended = comments
        .iter()
        .any(|c| c["done"] == true || !c["parentId"].is_null());

    if needs_extended {
        for comment in comments {
            let id = comment["id"].as_str().ok_or("comment.id required")?;
            let para_id = &parent_ids[id];
            let done = if comment["done"] == true { "1" } else { "0" };
            let parent = comment["parentId"]
                .as_str()
                .and_then(|p| parent_ids.get(p))
                .map(|p| format!(" w15:paraIdParent=\"{}\"", escape_attr(p)))
                .unwrap_or_default();
            extended.push_str(&format!(
                "<w15:commentEx w15:paraId=\"{}\" w15:done=\"{done}\"{parent}/>",
                escape_attr(para_id)
            ));
        }
    }

    let xml = format!("{XML_DECL}<w:comments xmlns:w=\"{W_NS}\" xmlns:w14=\"http://schemas.microsoft.com/office/word/2010/wordml\">{xml}</w:comments>");
    let extended = if needs_extended {
        Some(format!("{XML_DECL}<w15:commentsEx xmlns:w15=\"http://schemas.microsoft.com/office/word/2012/wordml\">{extended}</w15:commentsEx>"))
    } else {
        None
    };
    Ok((xml, extended))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notes_serialize_preserving_basic_structure() {
        let xml = build_notes(
            "footnote",
            &[serde_json::json!({"id": "1", "text": "Alpha\nBeta"})],
            None,
        )
        .unwrap();
        assert!(xml.contains("footnoteRef"));
        assert!(xml.contains("Alpha"));
        assert!(crate::xml::parse(&xml).is_ok());
    }

    #[test]
    fn comment_threads_have_extended_metadata() {
        let comments = vec![
            serde_json::json!({"id":"1","author":"A","text":"First","done": false}),
            serde_json::json!({"id":"2","author":"B","text":"Reply","parentId":"1","done":true}),
        ];
        let (xml, ext) = build_comments(&comments, None).unwrap();
        assert!(crate::xml::parse(&xml).is_ok());
        assert!(ext.unwrap().contains("paraIdParent"));
    }
}
