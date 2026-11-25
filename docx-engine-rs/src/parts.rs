use base64::Engine;
use regex::Regex;
use serde_json::Value;

use crate::archive::{REL_NS, W_NS, XML_DECL};
use crate::edit::Editor;
use crate::generate::run_xml;
use crate::notes::{build_comments, build_notes};
use crate::xml::{self, escape_attr, escape_text};

fn remove_self_closing(xml: &str, tag: &str) -> Result<String, String> {
    let regex = Regex::new(&format!(r"<w:{tag}\b[^>]*/>")).map_err(|e| e.to_string())?;
    Ok(regex.replace_all(xml, "").into_owned())
}

fn append_root(xml: &str, root: &str, addition: &str) -> Result<String, String> {
    xml::insert_into_root(xml, &format!("</w:{root}>"), addition)
}

fn settings_from(editor: &Editor) -> String {
    editor
        .archive
        .optional_xml("word/settings.xml")
        .unwrap_or_else(|| format!("{XML_DECL}<w:settings xmlns:w=\"{W_NS}\"></w:settings>"))
}

fn str_field<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value.get(key).and_then(Value::as_str)
}

fn build_settings(editor: &mut Editor, options: &Value) -> Result<(), String> {
    let keys = ["protection", "evenAndOddHeaders", "pageColor"];
    let needs_settings = keys
        .iter()
        .any(|key| options.get(*key).is_some_and(|v| !v.is_null()));

    if !needs_settings {
        return Ok(());
    }

    let exists = editor.archive.entries.contains_key("word/settings.xml");
    let mut settings = settings_from(editor);

    if let Some(enabled) = options["evenAndOddHeaders"].as_bool() {
        settings = remove_self_closing(&settings, "evenAndOddHeaders")?;

        if enabled {
            settings = append_root(&settings, "settings", "<w:evenAndOddHeaders/>")?;
        }
    }

    if options.get("protection").is_some_and(|v| !v.is_null()) {
        settings = remove_self_closing(&settings, "documentProtection")?;
        let protection = &options["protection"];

        if protection.is_object() {
            let edit = str_field(protection, "edit").unwrap_or("readOnly");

            if !matches!(edit, "readOnly" | "comments" | "trackedChanges" | "forms") {
                return Err("invalid protection edit type".into());
            }

            let enforced = if protection["enforced"] == true {
                " w:enforcement=\"1\""
            } else {
                ""
            };
            let mut attributes = format!(" w:edit=\"{}\"{enforced}", escape_attr(edit));

            if let Some(hash) = str_field(protection, "hash") {
                base64::engine::general_purpose::STANDARD
                    .decode(hash)
                    .map_err(|_| "invalid protection hash")?;
                let spin = protection["spinCount"].as_i64().unwrap_or(100_000);
                let algorithm = protection["algorithmSid"].as_i64().unwrap_or(14);

                if !(0..=10_000_000).contains(&spin) || algorithm < 0 {
                    return Err("invalid protection algorithm settings".into());
                }

                attributes.push_str(&format!(" w:cryptProviderType=\"rsaAES\" w:cryptAlgorithmClass=\"hash\" w:cryptAlgorithmType=\"typeAny\" w:cryptAlgorithmSid=\"{algorithm}\" w:cryptSpinCount=\"{spin}\" w:hash=\"{}\"", escape_attr(hash)));

                if let Some(salt) = str_field(protection, "salt") {
                    base64::engine::general_purpose::STANDARD
                        .decode(salt)
                        .map_err(|_| "invalid protection salt")?;
                    attributes.push_str(&format!(" w:salt=\"{}\"", escape_attr(salt)));
                }
            }

            settings = append_root(
                &settings,
                "settings",
                &format!("<w:documentProtection{attributes}/>"),
            )?;
        }
    }

    if options.get("pageColor").is_some_and(|v| !v.is_null()) {
        if !settings.contains("<w:displayBackgroundShape") {
            settings = append_root(&settings, "settings", "<w:displayBackgroundShape/>")?;
        }
    }

    if !exists {
        editor.alloc_rel("settings", "settings.xml", false);
        editor.ensure_part(
            "word/settings.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml",
        );
    }

    editor.archive.set_xml("word/settings.xml", settings);
    Ok(())
}

fn number_levels(kind: &str, levels: Option<&Value>) -> Result<String, String> {
    let mut output = String::new();

    for index in 0..levels
        .and_then(Value::as_array)
        .map(Vec::len)
        .unwrap_or(5)
        .min(9)
    {
        let level = levels
            .and_then(Value::as_array)
            .and_then(|arr| arr.get(index));
        let fmt = level
            .and_then(|l| str_field(l, "numFmt"))
            .unwrap_or(if kind == "bullet" {
                "bullet"
            } else {
                "decimal"
            });
        let marker = level
            .and_then(|l| str_field(l, "lvlText"))
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| {
                if kind == "bullet" {
                    "".to_string()
                } else {
                    format!("%{}.", index + 1)
                }
            });
        let start = level.and_then(|l| l["start"].as_i64()).unwrap_or(1);
        let indent = level
            .and_then(|l| l["indentLeft"].as_i64())
            .unwrap_or(720 * (index as i64 + 1));
        let hanging = level.and_then(|l| l["hanging"].as_i64()).unwrap_or(360);

        if start < 0 || indent < 0 || hanging < 0 {
            return Err("numbering levels require nonnegative values".into());
        }

        output.push_str(&format!("<w:lvl w:ilvl=\"{index}\"><w:start w:val=\"{start}\"/><w:numFmt w:val=\"{}\"/><w:lvlText w:val=\"{}\"/><w:lvlJc w:val=\"left\"/><w:pPr><w:ind w:left=\"{indent}\" w:hanging=\"{hanging}\"/></w:pPr></w:lvl>", escape_attr(fmt), escape_attr(&marker)));
    }

    Ok(output)
}

fn update_numbering(editor: &mut Editor, options: &Value) -> Result<(), String> {
    let Some(numbering) = options.get("numbering").filter(|v| !v.is_null()) else {
        return Ok(());
    };
    let new_defs = numbering["newDefs"].as_array().cloned().unwrap_or_default();
    let restart = numbering["restartNums"]
        .as_array()
        .cloned()
        .unwrap_or_default();

    if new_defs.is_empty() && restart.is_empty() {
        return Ok(());
    }

    let exists = editor.archive.entries.contains_key("word/numbering.xml");
    let mut xml = editor
        .archive
        .optional_xml("word/numbering.xml")
        .unwrap_or_else(|| format!("{XML_DECL}<w:numbering xmlns:w=\"{W_NS}\"></w:numbering>"));
    let mut max_abs: i64 = -1;

    {
        let root = xml::parse(&xml)?;

        for node in root
            .root_element()
            .children()
            .filter(|n| n.is_element() && n.tag_name().name() == "abstractNum")
        {
            if let Some(id) = node
                .attribute((W_NS, "abstractNumId"))
                .and_then(|s| s.parse::<i64>().ok())
            {
                max_abs = max_abs.max(id);
            }
        }
    }

    for def in new_defs {
        let id = def["numId"]
            .as_i64()
            .ok_or("numbering.newDefs[].numId required")?;
        let kind = def["kind"].as_str().unwrap_or("ordered");

        if id < 0 || !matches!(kind, "ordered" | "decimal" | "bullet") {
            return Err("invalid numbering definition".into());
        }

        max_abs += 1;
        let levels = number_levels(kind, def.get("levels"))?;
        let item = format!("<w:abstractNum w:abstractNumId=\"{max_abs}\">{levels}</w:abstractNum>");
        let idx = xml
            .find("<w:num ")
            .or_else(|| xml.find("<w:num>"))
            .unwrap_or_else(|| xml.rfind("</w:numbering>").unwrap_or(xml.len()));
        xml.insert_str(idx, &item);
        xml = append_root(
            &xml,
            "numbering",
            &format!("<w:num w:numId=\"{id}\"><w:abstractNumId w:val=\"{max_abs}\"/></w:num>"),
        )?;
    }

    for restart in restart {
        let id = restart["numId"]
            .as_i64()
            .ok_or("numbering.restartNums[].numId required")?;
        let abs = restart["abstractNumId"]
            .as_i64()
            .ok_or("numbering.restartNums[].abstractNumId required")?;

        if id < 0 || abs < 0 {
            return Err("numbering identifiers must be nonnegative".into());
        }

        let mut override_xml = String::new();

        if let Some(overrides) = restart["startOverrides"].as_object() {
            for (level, value) in overrides {
                let level = level
                    .parse::<i64>()
                    .map_err(|_| "invalid numbering level")?;
                let start = value.as_i64().ok_or("invalid numbering restart value")?;

                if !(0..=8).contains(&level) || start < 0 {
                    return Err("numbering restart out of range".into());
                }

                override_xml.push_str(&format!("<w:lvlOverride w:ilvl=\"{level}\"><w:startOverride w:val=\"{start}\"/></w:lvlOverride>"));
            }
        }

        xml = append_root(
            &xml,
            "numbering",
            &format!(
                "<w:num w:numId=\"{id}\"><w:abstractNumId w:val=\"{abs}\"/>{override_xml}</w:num>"
            ),
        )?;
    }

    if !exists {
        editor.alloc_rel("numbering", "numbering.xml", false);
        editor.ensure_part(
            "word/numbering.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml",
        );
    }

    editor.archive.set_xml("word/numbering.xml", xml);
    Ok(())
}

fn update_notes(editor: &mut Editor, options: &Value) -> Result<(), String> {
    for (kind, key, path, mime) in [
        (
            "footnote",
            "footnotes",
            "word/footnotes.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        ),
        (
            "endnote",
            "endnotes",
            "word/endnotes.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
        ),
    ] {
        let Some(items) = options[key].as_array() else {
            continue;
        };
        let exists = editor.archive.entries.contains_key(path);
        let original = editor.archive.optional_xml(path);
        let xml = build_notes(kind, items, original.as_deref())?;
        editor.archive.set_xml(path, xml);

        if !exists {
            editor.alloc_rel(key, &format!("{key}.xml"), false);
            editor.ensure_part(path, mime);
        }
    }

    Ok(())
}

fn update_comments(editor: &mut Editor, options: &Value) -> Result<(), String> {
    let Some(items) = options["comments"].as_array() else {
        return Ok(());
    };
    let exists = editor.archive.entries.contains_key("word/comments.xml");
    let exists_ext = editor
        .archive
        .entries
        .contains_key("word/commentsExtended.xml");
    let existing = editor.archive.optional_xml("word/comments.xml");
    let (xml, extended) = build_comments(items, existing.as_deref())?;
    editor.archive.set_xml("word/comments.xml", xml);

    if !exists {
        editor.alloc_rel("comments", "comments.xml", false);
        editor.ensure_part(
            "word/comments.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
        );
    }

    if let Some(ext) = extended {
        editor.archive.set_xml("word/commentsExtended.xml", ext);

        if !exists_ext {
            editor.alloc_rel("commentsExtended", "commentsExtended.xml", false);
            editor.ensure_part("word/commentsExtended.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.commentsExtended+xml");
        }
    }

    Ok(())
}

fn page_field(total: bool) -> String {
    let field = if total { " NUMPAGES " } else { " PAGE " };
    format!("<w:r><w:fldChar w:fldCharType=\"begin\"/></w:r><w:r><w:instrText xml:space=\"preserve\">{field}</w:instrText></w:r><w:r><w:fldChar w:fldCharType=\"separate\"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType=\"end\"/></w:r>")
}

fn field_text(text: &str, page_number: bool) -> String {
    let mut body = String::new();
    let mut emitted = false;

    for (index, fragment) in text.split('\u{e000}').enumerate() {
        if index > 0 {
            body.push_str(&page_field(true));
        }

        if page_number && !emitted && fragment.contains('#') {
            let (before, after) = fragment.split_once('#').unwrap_or(("", ""));
            body.push_str(&format!(
                "<w:r><w:t xml:space=\"preserve\">{}</w:t></w:r>",
                escape_text(before)
            ));
            body.push_str(&page_field(false));
            body.push_str(&format!(
                "<w:r><w:t xml:space=\"preserve\">{}</w:t></w:r>",
                escape_text(after)
            ));
            emitted = true;
        } else if !fragment.is_empty() {
            body.push_str(&format!(
                "<w:r><w:t xml:space=\"preserve\">{}</w:t></w:r>",
                escape_text(fragment)
            ));
        }
    }

    if page_number && !emitted {
        body.push_str(&page_field(false));
    }

    body
}

fn watermark_shape(watermark: &str) -> String {
    let value = escape_attr(watermark);
    format!("<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr><w:r><w:pict><v:shape id=\"PowerPlusWaterMarkObject1\" o:spid=\"_x0000_s2049\" type=\"#_x0000_t136\" style=\"position:absolute;left:0;text-align:left;margin-left:0;margin-top:0;width:412.4pt;height:247.45pt;rotation:315;z-index:-251656192;mso-position-horizontal:center;mso-position-horizontal-relative:margin;mso-position-vertical:center;mso-position-vertical-relative:margin\" o:allowincell=\"f\" fillcolor=\"silver\" stroked=\"f\"><v:fill opacity=\".5\"/><v:textpath on=\"t\" fitshape=\"t\" style=\"font-family:&quot;DengXian&quot;;font-size:1pt\" string=\"{value}\"/></v:shape></w:pict></w:r></w:p>")
}

fn header_footer_xml(
    kind: &str,
    model: &Value,
    watermark: Option<&str>,
    link: &mut dyn FnMut(&str) -> String,
) -> Result<String, String> {
    let root = if kind == "header" { "hdr" } else { "ftr" };
    let mut body = String::new();

    if kind == "header" {
        if let Some(watermark) = watermark.filter(|t| !t.is_empty()) {
            body.push_str(&watermark_shape(watermark));
        }
    }

    if let Some(paragraphs) = model["paras"].as_array().filter(|p| !p.is_empty()) {
        for paragraph in paragraphs {
            let align = paragraph["align"].as_str().unwrap_or("center");
            let align = if align == "justify" { "both" } else { align };
            body.push_str(&format!(
                "<w:p><w:pPr><w:jc w:val=\"{}\"/></w:pPr>",
                escape_attr(align)
            ));

            for run in paragraph["runs"].as_array().into_iter().flatten() {
                if let Some(text) = run.as_str().or_else(|| run["text"].as_str()) {
                    if text.contains('\u{e000}')
                        || (model["pageNumber"] == true && text.contains('#'))
                    {
                        body.push_str(&field_text(text, model["pageNumber"] == true));
                        continue;
                    }
                }

                body.push_str(&run_xml(run, link)?);
            }

            body.push_str("</w:p>");
        }
    } else {
        let text = model["text"].as_str().unwrap_or("");
        body.push_str(&format!(
            "<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr>{}</w:p>",
            field_text(text, model["pageNumber"] == true)
        ));
    }

    Ok(format!("{XML_DECL}<w:{root} xmlns:w=\"{W_NS}\" xmlns:r=\"{REL_NS}\" xmlns:v=\"urn:schemas-microsoft-com:vml\" xmlns:o=\"urn:schemas-microsoft-com:office:office\">{body}</w:{root}>"))
}

fn find_existing_hf(editor: &Editor, kind: &str, hf_type: &str) -> Option<(String, String)> {
    let document_xml = editor.archive.optional_xml("word/document.xml")?;
    let doc = xml::parse(&document_xml).ok()?;

    for ref_node in doc
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == format!("{kind}Reference"))
    {
        if ref_node.attribute((W_NS, "type")).unwrap_or("default") != hf_type {
            continue;
        }

        let id = ref_node.attribute((REL_NS, "id"))?;
        let rel = xml::parse(&editor.rels).ok()?;
        let target = rel
            .descendants()
            .find(|n| n.is_element() && n.attribute("Id") == Some(id))?
            .attribute("Target")?;
        let path = format!("word/{}", target.trim_start_matches('/'));
        return Some((path, id.to_owned()));
    }

    None
}

fn patch_header_watermark(header: &str, watermark: Option<&str>) -> Result<String, String> {
    let document = xml::parse(header)?;
    let mut paragraphs = Vec::new();

    for shape in document.descendants().filter(|n| {
        n.is_element()
            && n.tag_name().name() == "shape"
            && n.attribute("id") == Some("PowerPlusWaterMarkObject1")
    }) {
        if let Some(paragraph) = shape.ancestors().find(|n| {
            n.is_element() && n.tag_name().name() == "p" && n.tag_name().namespace() == Some(W_NS)
        }) {
            paragraphs.push((paragraph.range(), String::new()));
        }
    }

    let mut result = xml::replace_in_document(header, &paragraphs);
    let root = result.find("<w:hdr").ok_or("missing header root")?;
    let end = result[root..].find('>').ok_or("invalid header root")? + root;

    if !result[root..end].contains("xmlns:v=") {
        result.insert_str(end, " xmlns:v=\"urn:schemas-microsoft-com:vml\"");
    }

    let end = result[root..].find('>').ok_or("invalid header root")? + root;

    if !result[root..end].contains("xmlns:o=") {
        result.insert_str(end, " xmlns:o=\"urn:schemas-microsoft-com:office:office\"");
    }

    if let Some(text) = watermark.filter(|s| !s.is_empty()) {
        let end = result[root..].find('>').ok_or("invalid header root")? + root;
        result.insert_str(end + 1, &watermark_shape(text));
    }

    Ok(result)
}

fn update_header_footers(editor: &mut Editor, options: &Value) -> Result<Vec<String>, String> {
    let mut references = Vec::new();

    for (key, kind, hf_type) in [
        ("header", "header", "default"),
        ("footer", "footer", "default"),
        ("headerFirst", "header", "first"),
        ("footerFirst", "footer", "first"),
        ("headerEven", "header", "even"),
        ("footerEven", "footer", "even"),
    ] {
        let watermark = if kind == "header" && hf_type == "default" {
            options["watermark"].as_str()
        } else {
            None
        };
        let model = &options[key];

        if model.is_null() && watermark.is_none() {
            continue;
        }

        let existing = find_existing_hf(editor, kind, hf_type);

        if model.is_null() && watermark.is_some() {
            if let Some((path, _)) = &existing {
                let original = editor.archive.xml(path)?;
                let updated = patch_header_watermark(&original, watermark)?;
                editor.archive.set_xml(path, updated);
                continue;
            }
        }

        let path = if let Some((path, _)) = &existing {
            path.clone()
        } else {
            let mut index = 1;

            while editor
                .archive
                .entries
                .contains_key(&format!("word/{kind}{index}.xml"))
            {
                index += 1;
            }

            format!("word/{kind}{index}.xml")
        };

        let leaf = path
            .rsplit('/')
            .next()
            .ok_or("invalid header/footer path")?;
        let rels_path = format!("word/_rels/{leaf}.rels");
        let original_rels = editor.archive.optional_xml(&rels_path).unwrap_or_else(|| format!(
            "{XML_DECL}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"></Relationships>"
        ));
        let rel_doc = xml::parse(&original_rels)?;
        let mut known_links = Vec::new();
        let mut next_id = 1;

        for rel in rel_doc
            .root_element()
            .children()
            .filter(|n| n.is_element() && n.tag_name().name() == "Relationship")
        {
            if let Some(id) = rel.attribute("Id") {
                if let Some(index) = id.strip_prefix("rId").and_then(|v| v.parse::<u64>().ok()) {
                    next_id = next_id.max(index + 1);
                }

                if rel
                    .attribute("Type")
                    .is_some_and(|t| t.ends_with("/hyperlink"))
                {
                    if let Some(target) = rel.attribute("Target") {
                        known_links.push((target.to_owned(), id.to_owned()));
                    }
                }
            }
        }

        let mut additional = String::new();
        let generated = {
            let mut allocate = |href: &str| {
                if let Some((_, id)) = known_links.iter().find(|(target, _)| target == href) {
                    return id.clone();
                }

                let id = format!("rId{next_id}");
                next_id += 1;
                additional.push_str(&format!(
                    "<Relationship Id=\"{id}\" Type=\"{REL_NS}/hyperlink\" Target=\"{}\" TargetMode=\"External\"/>",
                    escape_attr(href)
                ));
                known_links.push((href.to_owned(), id.clone()));
                id
            };

            header_footer_xml(kind, model, watermark, &mut allocate)?
        };

        if !additional.is_empty() {
            let updated = xml::insert_into_root(&original_rels, "</Relationships>", &additional)?;
            editor.archive.set_xml(&rels_path, updated);
            editor.ensure_extension(
                "rels",
                "application/vnd.openxmlformats-package.relationships+xml",
            );
        }

        editor.archive.set_xml(&path, generated);

        if existing.is_none() {
            let id = editor.alloc_rel(kind, &path["word/".len()..], false);
            let part_type = format!(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml"
            );
            editor.ensure_part(&path, &part_type);
            references.push(format!(
                "<w:{kind}Reference w:type=\"{hf_type}\" r:id=\"{id}\"/>"
            ));
        }
    }

    Ok(references)
}

impl Editor {
    pub fn apply_package_options(&mut self, options: &Value) -> Result<Vec<String>, String> {
        build_settings(self, options)?;
        update_notes(self, options)?;
        update_comments(self, options)?;
        update_numbering(self, options)?;

        if let Some(upserts) = options["styleUpserts"].as_array() {
            crate::styles::update_styles(self, upserts)?;
        }

        if !options["themeFonts"].is_null() || !options["themeColors"].is_null() {
            crate::theme::update_theme(self, &options["themeFonts"], &options["themeColors"])?;
        }

        if let Some(sources) = options["sources"].as_array() {
            crate::sources::update_sources(self, sources)?;
        }

        update_header_footers(self, options)
    }
}
