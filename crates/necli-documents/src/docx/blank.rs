use super::super::office_json::{write_parts, Options, Parts};
use super::xml_utils::escape_xml_attr;
use serde_json::Value;
pub const XML_DECL: &str = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\r\n";
pub const BLANK_BULLET_NUM_ID: &str = "1";
pub const BLANK_ORDERED_NUM_ID: &str = "2";
fn toc_style(level: usize) -> String {
    let ind = if level > 1 {
        format!("<w:ind w:left=\"{}\"/>", 220 * (level - 1))
    } else {
        String::new()
    };
    format!(
        r#"<w:style w:type="paragraph" w:styleId="TOC{level}"><w:name w:val="toc {level}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:pPr><w:spacing w:after="100"/>{ind}</w:pPr></w:style>"#
    )
}
fn heading_style(level: usize, size: usize) -> String {
    format!(
        r#"<w:style w:type="paragraph" w:styleId="Heading{level}"><w:name w:val="heading {level}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="{}" w:after="120"/><w:outlineLvl w:val="{}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr></w:style>"#,
        if level <= 2 { 240 } else { 160 },
        level - 1
    )
}
pub fn styles_xml(east_asia: Option<&str>) -> Result<String, String> {
    let ea = if let Some(s) = east_asia.filter(|v| !v.is_empty()) {
        format!(" w:eastAsia=\"{}\"", escape_xml_attr(s)?)
    } else {
        String::new()
    };
    let headings = [32, 28, 26, 24, 22, 22, 22, 22, 22]
        .into_iter()
        .enumerate()
        .map(|(i, size)| heading_style(i + 1, size))
        .collect::<String>();
    let toc = (1..=9).map(toc_style).collect::<String>();
    Ok(format!(
        r#"{XML_DECL}<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman"{ea} w:hAnsi="Times New Roman"/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>{headings}<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="720"/><w:contextualSpacing/></w:pPr></w:style><w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/><w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>{toc}</w:styles>"#
    ))
}
fn levels(bullet: bool) -> String {
    (0..9).map(|i|{
        let(kind,text,fmt)=if bullet{("bullet","&#61623;".to_owned(),r#"<w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol" w:hint="default"/></w:rPr>"#)}else{("decimal",format!("%{}.",i+1),"")};
        format!(r#"<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{kind}"/><w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{}" w:hanging="360"/></w:pPr>{fmt}</w:lvl>"#,720*(i+1))
    }).collect()
}
fn custom_levels(items: &[Value]) -> Result<String, String> {
    let mut xml = String::new();
    for (i, l) in items.iter().take(9).enumerate() {
        let get = |snake: &str, camel: &str| l.get(snake).or_else(|| l.get(camel));
        let num = |key: &str, alt: &str, default: i64| -> Result<i64, String> {
            let v = get(key, alt)
                .map(|v| v.as_i64().or_else(|| v.as_str()?.parse().ok()))
                .unwrap_or(Some(default))
                .ok_or("custom numbering start/indent/hanging must be integers")?;
            if v < 0 {
                return Err("custom numbering start/indent/hanging must be non-negative".into());
            }
            Ok(v)
        };
        let start = num("start", "start", 1)?;
        let indent = num("indent_left", "indentLeft", 720 * (i + 1) as i64)?;
        let hang = num("hanging", "hanging", 360)?;
        let fmt = escape_xml_attr(
            get("num_fmt", "numFmt")
                .and_then(Value::as_str)
                .unwrap_or("decimal"),
        )?;
        let text = escape_xml_attr(
            get("lvl_text", "lvlText")
                .and_then(Value::as_str)
                .unwrap_or(&format!("%{}.", i + 1)),
        )?;
        xml.push_str(&format!(r#"<w:lvl w:ilvl="{i}"><w:start w:val="{start}"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{indent}" w:hanging="{hang}"/></w:pPr></w:lvl>"#))
    }
    Ok(xml)
}
pub fn abstract_num_xml(id: &str, kind: &str, items: Option<&[Value]>) -> Result<String, String> {
    let i = id
        .trim()
        .parse::<u64>()
        .map_err(|_| "abstractNumId must be a non-negative integer")?;
    if !matches!(kind, "bullet" | "ordered" | "decimal") {
        return Err("numbering kind must be bullet, ordered or decimal".into());
    }
    let body = if let Some(items) = items {
        custom_levels(items)?
    } else {
        levels(kind == "bullet")
    };
    Ok(format!(
        r#"<w:abstractNum w:abstractNumId="{i}">{body}</w:abstractNum>"#
    ))
}
pub fn blank_numbering_xml() -> String {
    format!(
        r#"{XML_DECL}<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:abstractNum w:abstractNumId="0">{}</w:abstractNum><w:abstractNum w:abstractNumId="1">{}</w:abstractNum><w:num w:numId="{BLANK_BULLET_NUM_ID}"><w:abstractNumId w:val="0"/></w:num><w:num w:numId="{BLANK_ORDERED_NUM_ID}"><w:abstractNumId w:val="1"/></w:num></w:numbering>"#,
        levels(true),
        levels(false)
    )
}
pub const DOC_NS: &str = r###"xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math""###;
pub fn build_blank_docx(east_asia_font: Option<&str>) -> Result<Vec<u8>, String> {
    let mut parts = Parts::new();
    parts.insert("[Content_Types].xml".into(),format!(r###"{XML_DECL}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>"###).into_bytes());
    parts.insert("_rels/.rels".into(),format!(r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>"###).into_bytes());
    parts.insert("word/_rels/document.xml.rels".into(),format!(r###"{XML_DECL}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/></Relationships>"###).into_bytes());
    parts.insert(
        "word/styles.xml".into(),
        styles_xml(east_asia_font)?.into_bytes(),
    );
    parts.insert(
        "word/numbering.xml".into(),
        blank_numbering_xml().into_bytes(),
    );
    let sect = r###"<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>"###;
    parts.insert(
        "word/document.xml".into(),
        format!(r###"{XML_DECL}<w:document {DOC_NS}><w:body><w:p/>{sect}</w:body></w:document>"###)
            .into_bytes(),
    );
    write_parts(&parts, &Options::new(), true)
}
