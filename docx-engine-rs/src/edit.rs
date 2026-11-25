use base64::Engine;
use regex::Regex;
use serde_json::Value;
use std::collections::HashMap;

use crate::archive::{DocxArchive, CT_NS, PKG_REL_NS, REL_NS, XML_DECL};
use crate::generate::{paragraph_xml, table_model_xml};
use crate::xml::{self, escape_attr, get_number, is_w};

pub struct Editor {
    pub archive: DocxArchive,
    pub(crate) rels: String,
    next_rel: usize,
    next_media: usize,
    types: String,
    touched_rels: bool,
    touched_types: bool,
    hyperlinks: HashMap<String, String>,
}

impl Editor {
    pub fn new(archive: DocxArchive) -> Result<Self, String> {
        let rels = archive
            .optional_xml("word/_rels/document.xml.rels")
            .unwrap_or_else(|| {
                format!("{XML_DECL}<Relationships xmlns=\"{PKG_REL_NS}\"></Relationships>")
            });
        let re = Regex::new(r#"Id="rId(\d+)""#).map_err(|e| e.to_string())?;
        let next_rel = re
            .captures_iter(&rels)
            .filter_map(|c| c.get(1)?.as_str().parse::<usize>().ok())
            .max()
            .unwrap_or(0)
            + 1;
        let mut next_media = 1;

        while archive
            .entries
            .keys()
            .any(|name| name.starts_with(&format!("word/media/necli{next_media}.")))
        {
            next_media += 1;
        }

        let types = archive
            .optional_xml("[Content_Types].xml")
            .unwrap_or_else(|| format!("{XML_DECL}<Types xmlns=\"{CT_NS}\"></Types>"));

        Ok(Self {
            archive,
            rels,
            next_rel,
            next_media,
            types,
            touched_rels: false,
            touched_types: false,
            hyperlinks: HashMap::new(),
        })
    }

    pub fn alloc_rel(&mut self, typ: &str, target: &str, external: bool) -> String {
        let id = format!("rId{}", self.next_rel);
        self.next_rel += 1;
        let extra = if external {
            " TargetMode=\"External\""
        } else {
            ""
        };
        let relation = format!(
            "<Relationship Id=\"{id}\" Type=\"{REL_NS}/{typ}\" Target=\"{}\"{extra}/>",
            escape_attr(target)
        );
        self.rels = self
            .rels
            .replace("</Relationships>", &format!("{relation}</Relationships>"));
        self.touched_rels = true;
        id
    }

    pub fn hyperlink(&mut self, href: &str) -> String {
        if let Some(id) = self.hyperlinks.get(href) {
            return id.to_owned();
        }

        let id = self.alloc_rel("hyperlink", href, true);
        self.hyperlinks.insert(href.to_owned(), id.clone());
        id
    }

    pub fn ensure_extension(&mut self, extension: &str, mime: &str) {
        if !self.types.contains(&format!("Extension=\"{extension}\"")) {
            let addition = format!("<Default Extension=\"{extension}\" ContentType=\"{mime}\"/>");
            self.types = self
                .types
                .replace("</Types>", &format!("{addition}</Types>"));
            self.touched_types = true;
        }
    }

    pub fn ensure_part(&mut self, path: &str, mime: &str) {
        let target = format!("/{path}");

        if !self.types.contains(&format!("PartName=\"{target}\"")) {
            let addition = format!(
                "<Override PartName=\"{}\" ContentType=\"{}\"/>",
                escape_attr(&target),
                escape_attr(mime)
            );
            self.types = self
                .types
                .replace("</Types>", &format!("{addition}</Types>"));
            self.touched_types = true;
        }
    }

    pub fn image_xml(&mut self, image: &Value) -> Result<String, String> {
        let mime = image["mime"].as_str().ok_or("image.mime required")?;
        let (ext, content_type) = match mime {
            "image/png" => ("png", mime),
            "image/jpeg" => ("jpg", mime),
            "image/jpg" => ("jpg", "image/jpeg"),
            "image/gif" => ("gif", mime),
            "image/bmp" => ("bmp", mime),
            "image/tiff" => ("tiff", mime),
            "image/emf" => ("emf", mime),
            "image/wmf" => ("wmf", mime),
            "image/svg+xml" => ("svg", mime),
            "image/webp" => ("webp", mime),
            _ => return Err(format!("unsupported image MIME type: {mime}")),
        };
        let width = image["widthPx"].as_f64().ok_or("image.widthPx required")?;
        let height = image["heightPx"]
            .as_f64()
            .ok_or("image.heightPx required")?;

        if !width.is_finite() || !height.is_finite() || width <= 0.0 || height <= 0.0 {
            return Err("image widthPx/heightPx must be finite positive numbers".into());
        }

        let data = image["base64"].as_str().ok_or("image.base64 required")?;
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(data)
            .map_err(|e| format!("invalid image base64: {e}"))?;
        let path = format!("word/media/necli{}.{}", self.next_media, ext);
        let picture = 9000 + self.next_media;
        self.next_media += 1;
        let id = self.alloc_rel("image", &path["word/".len()..], false);
        self.archive.entries.insert(path, bytes);
        self.ensure_extension(ext, content_type);
        let cx = (width * 9525.0).round() as u64;
        let cy = (height * 9525.0).round() as u64;
        let align = image["align"].as_str().unwrap_or("left");

        if !matches!(align, "left" | "right" | "center") {
            return Err("image align must be left, center or right".into());
        }

        let ppr = if align == "left" {
            String::new()
        } else {
            format!("<w:pPr><w:jc w:val=\"{align}\"/></w:pPr>")
        };
        let wrap = image["wrap"].as_str().unwrap_or("inline");

        if !matches!(
            wrap,
            "inline"
                | "square"
                | "tight"
                | "behind"
                | "front"
                | "square-left"
                | "square-right"
                | "tight-left"
                | "tight-right"
                | "through-left"
                | "through-right"
                | "topBottom"
        ) {
            return Err(format!("unsupported image.wrap: {wrap}"));
        }

        let drawing = format!(
            "<wp:extent cx=\"{cx}\" cy=\"{cy}\"/><wp:docPr id=\"{picture}\" name=\"Picture {picture}\"/><a:graphic xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\"><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\"><pic:pic xmlns:pic=\"http://schemas.openxmlformats.org/drawingml/2006/picture\"><pic:nvPicPr><pic:cNvPr id=\"{picture}\" name=\"Picture {picture}\"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed=\"{id}\"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"{cx}\" cy=\"{cy}\"/></a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>"
        );

        let placement = if wrap == "inline" {
            format!(
                "<wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\">{drawing}</wp:inline>"
            )
        } else {
            let polygon = "<wp:wrapPolygon edited=\"0\"><wp:start x=\"0\" y=\"0\"/><wp:lineTo x=\"21600\" y=\"0\"/><wp:lineTo x=\"21600\" y=\"21600\"/><wp:lineTo x=\"0\" y=\"21600\"/><wp:lineTo x=\"0\" y=\"0\"/></wp:wrapPolygon>";
            let wrap_xml = match wrap {
                "square" | "square-left" | "square-right" => {
                    "<wp:wrapSquare wrapText=\"bothSides\"/>".to_owned()
                }
                "tight" | "tight-left" | "tight-right" => {
                    format!("<wp:wrapTight wrapText=\"bothSides\">{polygon}</wp:wrapTight>")
                }
                "through-left" | "through-right" => {
                    format!("<wp:wrapThrough wrapText=\"bothSides\">{polygon}</wp:wrapThrough>")
                }
                "topBottom" => "<wp:wrapTopAndBottom/>".to_owned(),
                _ => "<wp:wrapNone/>".to_owned(),
            };
            let behind = if wrap == "behind" { 1 } else { 0 };
            let side = if wrap.ends_with("-right") {
                "right"
            } else if wrap == "topBottom" {
                "center"
            } else {
                "left"
            };
            // The wrap element is required before wp:docPr and a:graphic.
            let anchored_drawing =
                drawing.replacen("<wp:docPr", &format!("{wrap_xml}<wp:docPr"), 1);
            format!(
                "<wp:anchor distT=\"0\" distB=\"0\" distL=\"114300\" distR=\"114300\" simplePos=\"0\" relativeHeight=\"251658240\" behindDoc=\"{behind}\" locked=\"0\" layoutInCell=\"1\" allowOverlap=\"1\"><wp:simplePos x=\"0\" y=\"0\"/><wp:positionH relativeFrom=\"column\"><wp:align>{side}</wp:align></wp:positionH><wp:positionV relativeFrom=\"paragraph\"><wp:posOffset>0</wp:posOffset></wp:positionV>{anchored_drawing}</wp:anchor>"
            )
        };

        Ok(format!(
            "<w:p>{ppr}<w:r><w:drawing>{placement}</w:drawing></w:r></w:p>"
        ))
    }

    pub fn chart_xml(&mut self, chart: &Value) -> Result<String, String> {
        let mut number = 1;

        while self
            .archive
            .entries
            .contains_key(&format!("word/charts/chart{number}.xml"))
        {
            number += 1;
        }

        let part = format!("word/charts/chart{number}.xml");
        let workbook_path = format!("word/charts/embeddings/workbook{number}.xlsx");
        let relationship_path = format!("word/charts/_rels/chart{number}.xml.rels");
        let workbook = crate::workbook::chart_workbook(chart)?;
        let chart_xml = crate::chart::build_chart(chart, Some("rId1"))?;
        let chart_relationship = format!(
            "{XML_DECL}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"{REL_NS}/package\" Target=\"embeddings/workbook{number}.xlsx\"/></Relationships>"
        );
        self.archive.set_xml(&part, chart_xml);
        self.archive.set_xml(&relationship_path, chart_relationship);
        self.archive.entries.insert(workbook_path.clone(), workbook);
        self.ensure_part(
            &part,
            "application/vnd.openxmlformats-officedocument.drawingml.chart+xml",
        );
        self.ensure_part(
            &workbook_path,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        );
        let id = self.alloc_rel("chart", &format!("charts/chart{number}.xml"), false);
        let picture = number + 8000;

        Ok(format!(
            "<w:p><w:r><w:drawing><wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\"><wp:extent cx=\"5486400\" cy=\"3200400\"/><wp:docPr id=\"{picture}\" name=\"Chart {picture}\"/><a:graphic xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\"><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/chart\"><c:chart xmlns:c=\"http://schemas.openxmlformats.org/drawingml/2006/chart\" r:id=\"{id}\"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        ))
    }

    pub fn finish(mut self) -> Result<Vec<u8>, String> {
        if self.touched_rels {
            self.archive
                .set_xml("word/_rels/document.xml.rels", self.rels);
        }

        if self.touched_types {
            self.archive.set_xml("[Content_Types].xml", self.types);
        }

        self.archive.to_bytes()
    }

    pub(crate) fn mark_rels_changed(&mut self) {
        self.touched_rels = true;
    }

    pub fn flush(&mut self) {
        if self.touched_rels {
            self.archive
                .set_xml("word/_rels/document.xml.rels", self.rels.clone());
        }

        if self.touched_types {
            self.archive
                .set_xml("[Content_Types].xml", self.types.clone());
        }
    }

    fn finish_parts(&mut self, options: &Value) -> Result<(), String> {
        if let Some(parts) = options["partXml"].as_object() {
            for (name, value) in parts {
                if !self.archive.entries.contains_key(name) {
                    return Err(format!("partXml references missing part: {name}"));
                }

                let xml = value.as_str().ok_or("partXml values must be strings")?;
                xml::parse(xml)?;
                self.archive.set_xml(name, xml);
            }
        }

        if let Some(parts) = options["partBinary"].as_object() {
            for (name, value) in parts {
                if !self.archive.entries.contains_key(name) {
                    return Err(format!("partBinary references missing part: {name}"));
                }

                let data = base64::engine::general_purpose::STANDARD
                    .decode(
                        value
                            .as_str()
                            .ok_or("partBinary values must be base64 strings")?,
                    )
                    .map_err(|e| e.to_string())?;
                self.archive.entries.insert(name.to_owned(), data);
            }
        }

        Ok(())
    }
}

fn format_revision(xml: &str, revision: &Value) -> Result<String, String> {
    let kind = revision["kind"].as_str().ok_or("revision.kind required")?;

    if !matches!(kind, "ins" | "del" | "moveFrom" | "moveTo") {
        return Err("revision.kind must be ins, del, moveFrom or moveTo".into());
    }

    let id = escape_attr(revision["id"].as_str().unwrap_or("0"));
    let author = escape_attr(revision["author"].as_str().unwrap_or(""));
    let date = revision["date"]
        .as_str()
        .map(|s| format!(" w:date=\"{}\"", escape_attr(s)))
        .unwrap_or_default();
    Ok(format!(
        "<w:{kind} w:id=\"{id}\" w:author=\"{author}\"{date}>{xml}</w:{kind}>"
    ))
}

fn edit_section(original: &str, options: &Value, references: &[String]) -> Result<String, String> {
    let mut section = original.to_owned();

    if let Some(settings) = options["section"].as_object() {
        let width = settings
            .get("pageWidth")
            .and_then(Value::as_i64)
            .unwrap_or(11906);
        let height = settings
            .get("pageHeight")
            .and_then(Value::as_i64)
            .unwrap_or(16838);
        let orient = settings
            .get("orientation")
            .and_then(Value::as_str)
            .unwrap_or("portrait");

        if !matches!(orient, "portrait" | "landscape") {
            return Err("invalid section orientation".into());
        }

        let (width, height) = if (orient == "landscape" && width < height)
            || (orient == "portrait" && width > height)
        {
            (height, width)
        } else {
            (width, height)
        };
        let orient_attr = if orient == "landscape" {
            " w:orient=\"landscape\""
        } else {
            ""
        };
        let size = format!("<w:pgSz w:w=\"{width}\" w:h=\"{height}\"{orient_attr}/>");
        let size_re = Regex::new(r"<w:pgSz\b[^>]*/>").map_err(|e| e.to_string())?;

        if size_re.is_match(&section) {
            section = size_re.replace(&section, size).to_string();
        } else {
            section = section.replacen("<w:sectPr>", &format!("<w:sectPr>{size}"), 1);
        }

        let def = |key: &str, default: i64| -> i64 {
            settings.get(key).and_then(Value::as_i64).unwrap_or(default)
        };
        let margin = format!(
            "<w:pgMar w:top=\"{}\" w:right=\"{}\" w:bottom=\"{}\" w:left=\"{}\" w:header=\"{}\" w:footer=\"{}\" w:gutter=\"0\"/>",
            def("marginTop",1440), def("marginRight",1440), def("marginBottom",1440),
            def("marginLeft",1440), def("headerDist",720), def("footerDist",720)
        );
        let mar_re = Regex::new(r"<w:pgMar\b[^>]*/>").map_err(|e| e.to_string())?;

        if mar_re.is_match(&section) {
            section = mar_re.replace(&section, margin).to_string();
        } else {
            section = section.replace("</w:sectPr>", &format!("{margin}</w:sectPr>"));
        }
    }

    if let Some(start) = options["sectionStartType"].as_str() {
        if !matches!(
            start,
            "nextPage" | "continuous" | "evenPage" | "oddPage" | "nextColumn"
        ) {
            return Err("invalid section start type".into());
        }

        let re = Regex::new(r"<w:type\b[^>]*/>").map_err(|e| e.to_string())?;
        section = re.replace_all(&section, "").to_string();

        if start != "nextPage" {
            section =
                section.replacen("<w:pgSz", &format!("<w:type w:val=\"{start}\"/><w:pgSz"), 1);
        }
    }

    if options.get("titlePg").is_some_and(|v| !v.is_null()) {
        let re = Regex::new(r"<w:titlePg\b[^>]*/>").map_err(|e| e.to_string())?;
        section = re.replace_all(&section, "").to_string();

        if options["titlePg"] == true {
            section = section.replace("</w:sectPr>", "<w:titlePg/></w:sectPr>");
        }
    }

    if let Some(num) = options.get("pgNumType").filter(|v| !v.is_null()) {
        let re = Regex::new(r"<w:pgNumType\b[^>]*/>").map_err(|e| e.to_string())?;
        section = re.replace_all(&section, "").to_string();
        let fmt = num["fmt"]
            .as_str()
            .map(|s| format!(" w:fmt=\"{}\"", escape_attr(s)))
            .unwrap_or_default();
        let start = num["start"]
            .as_i64()
            .map(|n| format!(" w:start=\"{n}\""))
            .unwrap_or_default();
        section = section.replace(
            "</w:sectPr>",
            &format!("<w:pgNumType{fmt}{start}/></w:sectPr>"),
        );
    }

    if !references.is_empty() {
        let start = section.find('>').ok_or("invalid section open tag")? + 1;
        section.insert_str(start, &references.join(""));
    }

    Ok(section)
}

pub fn save_document(
    original: &DocxArchive,
    blocks: &[Value],
    options: &Value,
) -> Result<Vec<u8>, String> {
    if let Some(settings) = options.as_object() {
        for (key, value) in settings {
            if value.is_null() {
                continue;
            }

            if !matches!(
                key.as_str(),
                "section"
                    | "sectionStartType"
                    | "pgNumType"
                    | "titlePg"
                    | "partXml"
                    | "partBinary"
                    | "protection"
                    | "evenAndOddHeaders"
                    | "pageColor"
                    | "footnotes"
                    | "endnotes"
                    | "comments"
                    | "numbering"
                    | "header"
                    | "footer"
                    | "headerFirst"
                    | "footerFirst"
                    | "headerEven"
                    | "footerEven"
                    | "watermark"
                    | "sources"
                    | "inks"
                    | "savedAt"
                    | "styleUpserts"
                    | "themeFonts"
                    | "themeColors"
            ) {
                return Err(format!(
                    "save option '{key}' is not implemented by the Rust engine"
                ));
            }
        }
    }

    for key in [
        "comments",
        "footnotes",
        "endnotes",
        "styleUpserts",
        "sources",
        "inks",
    ] {
        if let Some(value) = options.get(key).filter(|v| !v.is_null()) {
            if !value.is_array() {
                return Err(format!("save option '{key}' must be an array"));
            }
        }
    }

    for key in [
        "numbering",
        "section",
        "pgNumType",
        "themeFonts",
        "themeColors",
        "partXml",
        "partBinary",
    ] {
        if let Some(value) = options.get(key).filter(|v| !v.is_null()) {
            if !value.is_object() {
                return Err(format!("save option '{key}' must be an object"));
            }
        }
    }

    for key in [
        "header",
        "footer",
        "headerFirst",
        "footerFirst",
        "headerEven",
        "footerEven",
    ] {
        if let Some(value) = options.get(key).filter(|v| !v.is_null()) {
            if !value.is_object() {
                return Err(format!("save option '{key}' must be an object"));
            }
        }
    }

    for key in ["pageColor", "watermark", "sectionStartType", "savedAt"] {
        if let Some(value) = options.get(key).filter(|v| !v.is_null()) {
            if !value.is_string() {
                return Err(format!("save option '{key}' must be a string"));
            }
        }
    }

    for key in ["titlePg", "evenAndOddHeaders"] {
        if let Some(value) = options.get(key).filter(|v| !v.is_null()) {
            if !value.is_boolean() {
                return Err(format!("save option '{key}' must be a boolean"));
            }
        }
    }

    if let Some(protection) = options.get("protection").filter(|v| !v.is_null()) {
        if !protection.is_object() && protection != &Value::Bool(false) {
            return Err("save option 'protection' must be an object or false".into());
        }
    }

    let mut editor = Editor::new(original.clone())?;
    let references = editor.apply_package_options(options)?;

    if let Some(inks) = options["inks"].as_array() {
        for ink in inks {
            let index = ink["blockIndex"]
                .as_u64()
                .ok_or("ink.blockIndex must be a non-negative integer")?;
            if index >= blocks.len() as u64 {
                return Err(format!(
                    "ink.blockIndex {index} is outside the saved blocks"
                ));
            }
        }
        editor.clear_ink_media()?;
    }

    let document_xml = original.xml("word/document.xml")?;
    let doc = xml::parse(&document_xml)?;
    let body = doc
        .descendants()
        .find(|n| is_w(*n, "body"))
        .ok_or("missing w:body")?;
    let original_nodes = body
        .children()
        .filter(|n| n.is_element())
        .collect::<Vec<_>>();
    let mut composed = String::new();

    let mut ink_seq = 1;

    for (block_index, block) in blocks.iter().enumerate() {
        let kind = block["kind"].as_str().ok_or("block.kind required")?;
        let fragment = match kind {
            "original" => {
                let idx = get_number(block, "docxIndex", -1)?;
                let node = original_nodes
                    .get(usize::try_from(idx).map_err(|_| "negative docxIndex")?)
                    .ok_or(format!("docxIndex out of range: {idx}"))?;
                xml::raw(&document_xml, *node).to_owned()
            }
            "generated" => {
                let generated = &block["block"];

                if generated["type"] == "table" {
                    table_model_xml(&generated["table"], &mut |href| editor.hyperlink(href))?
                } else {
                    paragraph_xml(generated, &mut |href| editor.hyperlink(href))?
                }
            }
            "xml" => block["xml"]
                .as_str()
                .ok_or("block.xml required")?
                .to_owned(),
            "image" => editor.image_xml(&block["image"])?,
            "chart" => editor.chart_xml(&block["chart"])?,
            other => return Err(format!("unknown block kind: {other}")),
        };
        let mut fragment = fragment;

        if let Some(inks) = options["inks"].as_array() {
            fragment = crate::ink::strip_inks(&fragment)?;
            let mut runs = String::new();

            for ink in inks {
                let index = ink["blockIndex"]
                    .as_u64()
                    .ok_or("ink.blockIndex must be a non-negative integer")?
                    as usize;

                if index == block_index {
                    runs.push_str(&editor.ink_run(ink, ink_seq)?);
                    ink_seq += 1;
                }
            }

            if let Some(injected) = crate::ink::inject_inks(&fragment, &runs) {
                fragment = injected;
            } else if !runs.is_empty() {
                return Err("cannot attach ink to a non-paragraph block".into());
            }
        }

        let fragment = if let Some(rev) = block.get("revision") {
            format_revision(&fragment, rev)?
        } else {
            fragment
        };
        composed.push_str(&fragment);
    }

    for node in &original_nodes {
        if is_w(*node, "sectPr") {
            composed.push_str(&edit_section(
                xml::raw(&document_xml, *node),
                options,
                &references,
            )?);
        }
    }

    let body_xml = xml::raw(&document_xml, body);
    let content_start = body_xml.find('>').ok_or("invalid body element")? + 1;
    let content_end = body_xml.rfind("</").ok_or("invalid body closing element")?;

    if content_start > content_end {
        return Err("self-closing body not supported".into());
    }

    let body_start = body.range().start;
    let mut modified = xml::replace_in_document(
        &document_xml,
        &[(
            body_start + content_start..body_start + content_end,
            composed,
        )],
    );

    if let Some(color) = options["pageColor"].as_str() {
        let pattern = Regex::new(r"<w:background\b[^>]*/>").map_err(|e| e.to_string())?;
        modified = pattern.replace_all(&modified, "").to_string();
        let doc_start = modified
            .find("<w:document")
            .ok_or("missing document element")?;
        let root = modified[doc_start..]
            .find('>')
            .ok_or("invalid document root")?
            + doc_start;
        modified.insert_str(
            root + 1,
            &format!("<w:background w:color=\"{}\"/>", escape_attr(color)),
        );
    }

    editor.archive.set_xml("word/document.xml", modified);
    crate::core::update_core(&mut editor, options["savedAt"].as_str())?;
    editor.finish_parts(options)?;
    editor.flush();
    editor.finish()
}
