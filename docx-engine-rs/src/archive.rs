use std::collections::BTreeMap;
use std::io::{Cursor, Read, Write};
use zip::write::FileOptions;
use zip::{CompressionMethod, ZipArchive, ZipWriter};

use crate::xml::escape_attr;

pub const W_NS: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
pub const REL_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
pub const PKG_REL_NS: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
pub const CT_NS: &str = "http://schemas.openxmlformats.org/package/2006/content-types";
pub const XML_DECL: &str = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n";

#[derive(Clone, Debug)]
pub struct DocxArchive {
    pub entries: BTreeMap<String, Vec<u8>>,
}

impl DocxArchive {
    pub fn open(bytes: &[u8]) -> Result<Self, String> {
        let mut zip =
            ZipArchive::new(Cursor::new(bytes)).map_err(|e| format!("invalid ZIP: {e}"))?;
        let mut entries = BTreeMap::new();

        for i in 0..zip.len() {
            let mut file = zip.by_index(i).map_err(|e| e.to_string())?;

            if file.is_dir() {
                continue;
            }

            let name = file.name().to_owned();

            if name.starts_with('/') || name.split('/').any(|p| p == "..") {
                return Err(format!("unsafe ZIP path: {name}"));
            }

            let mut bytes = Vec::new();
            file.read_to_end(&mut bytes).map_err(|e| e.to_string())?;
            entries.insert(name, bytes);
        }

        if !entries.contains_key("word/document.xml") {
            return Err("not a docx: missing word/document.xml".into());
        }

        Ok(Self { entries })
    }

    pub fn xml(&self, name: &str) -> Result<String, String> {
        let bytes = self
            .entries
            .get(name)
            .ok_or_else(|| format!("missing part: {name}"))?;
        String::from_utf8(bytes.clone()).map_err(|e| format!("{name}: {e}"))
    }

    pub fn optional_xml(&self, name: &str) -> Option<String> {
        self.xml(name).ok()
    }

    pub fn set_xml(&mut self, name: &str, xml: impl Into<String>) {
        self.entries
            .insert(name.to_string(), xml.into().into_bytes());
    }

    pub fn to_bytes(&self) -> Result<Vec<u8>, String> {
        let mut writer = ZipWriter::new(Cursor::new(Vec::new()));
        let options = FileOptions::default().compression_method(CompressionMethod::Deflated);

        for (name, contents) in &self.entries {
            writer
                .start_file(name.as_str(), options)
                .map_err(|e| e.to_string())?;
            writer.write_all(contents).map_err(|e| e.to_string())?;
        }

        writer
            .finish()
            .map(|cursor| cursor.into_inner())
            .map_err(|e| e.to_string())
    }
}

fn styles_xml(east_asia: Option<&str>) -> String {
    let ea = east_asia
        .filter(|value| !value.is_empty())
        .map(|value| format!(" w:eastAsia=\"{}\"", escape_attr(value)))
        .unwrap_or_default();

    let mut xml = format!(
        "{XML_DECL}<w:styles xmlns:w=\"{W_NS}\"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii=\"Times New Roman\"{ea} w:hAnsi=\"Times New Roman\"/><w:sz w:val=\"28\"/><w:szCs w:val=\"28\"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after=\"120\" w:line=\"276\" w:lineRule=\"auto\"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type=\"paragraph\" w:default=\"1\" w:styleId=\"Normal\"><w:name w:val=\"Normal\"/><w:qFormat/></w:style>"
    );

    for level in 1..=6 {
        let size = match level {
            1 => 32,
            2 => 28,
            3 => 26,
            4 => 24,
            _ => 22,
        };
        let before = if level <= 2 { 240 } else { 160 };
        xml.push_str(&format!("<w:style w:type=\"paragraph\" w:styleId=\"Heading{level}\"><w:name w:val=\"heading {level}\"/><w:basedOn w:val=\"Normal\"/><w:next w:val=\"Normal\"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before=\"{before}\" w:after=\"120\"/><w:outlineLvl w:val=\"{}\"/></w:pPr><w:rPr><w:b/><w:sz w:val=\"{size}\"/><w:szCs w:val=\"{size}\"/></w:rPr></w:style>", level - 1));
    }

    xml.push_str("<w:style w:type=\"paragraph\" w:styleId=\"ListParagraph\"><w:name w:val=\"List Paragraph\"/><w:basedOn w:val=\"Normal\"/><w:pPr><w:ind w:left=\"720\"/><w:contextualSpacing/></w:pPr></w:style><w:style w:type=\"character\" w:styleId=\"Hyperlink\"><w:name w:val=\"Hyperlink\"/><w:rPr><w:color w:val=\"0563C1\"/><w:u w:val=\"single\"/></w:rPr></w:style>");

    for level in 1..=9 {
        let indent = if level > 1 {
            format!("<w:ind w:left=\"{}\"/>", 220 * (level - 1))
        } else {
            String::new()
        };
        xml.push_str(&format!("<w:style w:type=\"paragraph\" w:styleId=\"TOC{level}\"><w:name w:val=\"toc {level}\"/><w:basedOn w:val=\"Normal\"/><w:next w:val=\"Normal\"/><w:pPr><w:spacing w:after=\"100\"/>{indent}</w:pPr></w:style>"));
    }

    xml.push_str("</w:styles>");
    xml
}

fn numbering_xml() -> String {
    let mut xml = format!("{XML_DECL}<w:numbering xmlns:w=\"{W_NS}\">");

    for (abstract_id, kind) in [(0, "bullet"), (1, "decimal")] {
        xml.push_str(&format!(
            "<w:abstractNum w:abstractNumId=\"{abstract_id}\">"
        ));

        for level in 0..5 {
            let (fmt, marker, font) = if kind == "bullet" {
                ("bullet", "&#61623;".to_string(), "<w:rPr><w:rFonts w:ascii=\"Symbol\" w:hAnsi=\"Symbol\" w:hint=\"default\"/></w:rPr>")
            } else {
                ("decimal", format!("%{}.", level + 1), "")
            };
            xml.push_str(&format!("<w:lvl w:ilvl=\"{level}\"><w:start w:val=\"1\"/><w:numFmt w:val=\"{fmt}\"/><w:lvlText w:val=\"{marker}\"/><w:lvlJc w:val=\"left\"/><w:pPr><w:ind w:left=\"{}\" w:hanging=\"360\"/></w:pPr>{font}</w:lvl>", 720 * (level + 1)));
        }

        xml.push_str("</w:abstractNum>");
    }

    xml.push_str("<w:num w:numId=\"1\"><w:abstractNumId w:val=\"0\"/></w:num><w:num w:numId=\"2\"><w:abstractNumId w:val=\"1\"/></w:num></w:numbering>");
    xml
}

pub fn blank_docx(east_asia: Option<&str>) -> Result<Vec<u8>, String> {
    let mut archive = DocxArchive {
        entries: BTreeMap::new(),
    };
    archive.set_xml("[Content_Types].xml", format!(
        "{XML_DECL}<Types xmlns=\"{CT_NS}\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/word/document.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml\"/><Override PartName=\"/word/styles.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml\"/><Override PartName=\"/word/numbering.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml\"/></Types>"
    ));
    archive.set_xml("_rels/.rels", format!(
        "{XML_DECL}<Relationships xmlns=\"{PKG_REL_NS}\"><Relationship Id=\"rId1\" Type=\"{REL_NS}/officeDocument\" Target=\"word/document.xml\"/></Relationships>"
    ));
    archive.set_xml("word/_rels/document.xml.rels", format!(
        "{XML_DECL}<Relationships xmlns=\"{PKG_REL_NS}\"><Relationship Id=\"rId1\" Type=\"{REL_NS}/styles\" Target=\"styles.xml\"/><Relationship Id=\"rId2\" Type=\"{REL_NS}/numbering\" Target=\"numbering.xml\"/></Relationships>"
    ));
    archive.set_xml("word/styles.xml", styles_xml(east_asia));
    archive.set_xml("word/numbering.xml", numbering_xml());
    archive.set_xml("word/document.xml", format!(
        "{XML_DECL}<w:document xmlns:w=\"{W_NS}\" xmlns:r=\"{REL_NS}\" xmlns:wp=\"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing\" xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" xmlns:pic=\"http://schemas.openxmlformats.org/drawingml/2006/picture\" xmlns:m=\"http://schemas.openxmlformats.org/officeDocument/2006/math\"><w:body><w:p/><w:sectPr><w:pgSz w:w=\"11906\" w:h=\"16838\"/><w:pgMar w:top=\"1440\" w:right=\"1440\" w:bottom=\"1440\" w:left=\"1440\" w:header=\"708\" w:footer=\"708\" w:gutter=\"0\"/></w:sectPr></w:body></w:document>"
    ));
    archive.to_bytes()
}
