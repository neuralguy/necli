use crate::xml::escape_text;
use serde_json::Value;
use std::io::{Cursor, Write};
use zip::{write::FileOptions, CompressionMethod, ZipWriter};

fn column(mut i: usize) -> String {
    let mut result = String::new();
    i += 1;

    while i != 0 {
        result.insert(0, (b'A' + ((i - 1) % 26) as u8) as char);
        i = (i - 1) / 26;
    }

    result
}

pub fn chart_workbook(chart: &Value) -> Result<Vec<u8>, String> {
    let categories = chart["categories"]
        .as_array()
        .ok_or("chart.categories required")?;
    let series = chart["series"].as_array().ok_or("chart.series required")?;

    if categories.len() >= 1_048_576 || series.len() >= 16_384 {
        return Err("chart workbook exceeds Excel worksheet limits".to_string());
    }

    let mut sheet = String::from("<?xml version=\"1.0\" encoding=\"UTF-8\"?><worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData><row r=\"1\"><c r=\"A1\" t=\"inlineStr\"><is><t>Category</t></is></c>");

    for (i, s) in series.iter().enumerate() {
        let name = s["name"]
            .as_str()
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("Series {}", i + 1));
        let col = column(i + 1);
        sheet.push_str(&format!(
            "<c r=\"{col}1\" t=\"inlineStr\"><is><t>{}</t></is></c>",
            escape_text(&name)
        ));
    }

    sheet.push_str("</row>");

    for (i, category) in categories.iter().enumerate() {
        let row = i + 2;
        let category = category
            .as_str()
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| category.to_string());
        sheet.push_str(&format!(
            "<row r=\"{row}\"><c r=\"A{row}\" t=\"inlineStr\"><is><t>{}</t></is></c>",
            escape_text(&category)
        ));

        for (j, s) in series.iter().enumerate() {
            let value = &s["values"][i];

            if let Some(value) = value.as_f64().filter(|v| v.is_finite()) {
                let col = column(j + 1);
                sheet.push_str(&format!("<c r=\"{col}{row}\"><v>{value}</v></c>"));
            }
        }

        sheet.push_str("</row>");
    }

    sheet.push_str("</sheetData></worksheet>");
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = FileOptions::default().compression_method(CompressionMethod::Deflated);
    let files = [
        ("[Content_Types].xml",
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/><Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/></Types>"),
        ("_rels/.rels",
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>"),
        ("xl/workbook.xml",
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><sheets><sheet name=\"Sheet1\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>"),
        ("xl/_rels/workbook.xml.rels",
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/></Relationships>"),
        ("xl/worksheets/sheet1.xml", sheet.as_str()),
    ];

    for (name, content) in files {
        zip.start_file(name, options).map_err(|e| e.to_string())?;
        zip.write_all(content.as_bytes())
            .map_err(|e| e.to_string())?;
    }

    zip.finish()
        .map(|bytes| bytes.into_inner())
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn workbook_contains_chart_values() {
        let chart = serde_json::json!({"categories":["A","B"],"series":[{"name":"Values","values":[11,19]}]});
        let data = chart_workbook(&chart).unwrap();
        let mut zip = zip::ZipArchive::new(std::io::Cursor::new(data)).unwrap();
        let mut sheet = String::new();
        std::io::Read::read_to_string(
            &mut zip.by_name("xl/worksheets/sheet1.xml").unwrap(),
            &mut sheet,
        )
        .unwrap();
        assert!(sheet.contains("<v>19</v>"));
    }
}
