use docx_engine_rs::{blank_docx, handle, parse_docx, DocxArchive};
use serde_json::json;
use std::fs;
use std::sync::atomic::{AtomicUsize, Ordering};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn temporary_file() -> std::path::PathBuf {
    let index = COUNTER.fetch_add(1, Ordering::Relaxed);
    std::env::temp_dir().join(format!("docx-rust-{}-{index}.docx", std::process::id()))
}

#[test]
fn blank_document_roundtrip() {
    let original = blank_docx(Some("Noto Sans CJK SC")).unwrap();
    let parsed = parse_docx(&original).unwrap();
    assert_eq!(parsed["ok"], true);
    assert!(parsed["blocks"].as_array().unwrap().len() >= 2);
    assert_eq!(parsed["blocks"][0]["type"], "paragraph");
    assert_eq!(parsed["blocks"][1]["hidden"], true);
}

#[test]
fn separate_saves_preserve_source_and_data() {
    let path = temporary_file();
    let out = temporary_file();
    let first = blank_docx(None).unwrap();
    fs::write(&path, &first).unwrap();
    let mut zip = DocxArchive::open(&first).unwrap();
    zip.entries
        .insert("word/custom-data.bin".into(), vec![0, 255, 127]);

    let doc_path = path.to_str().unwrap();
    let output_path = out.to_str().unwrap();
    fs::write(&path, zip.to_bytes().unwrap()).unwrap();
    let reply = handle(&json!({
        "cmd": "save", "path": doc_path, "out": output_path,
        "blocks": [{"kind": "generated", "block": {
            "type": "paragraph",
            "runs": [{"text": "Hello 世界", "bold": true}, {"text": "\tRust"}]
        }}]
    }))
    .unwrap()
    .unwrap();
    assert_eq!(reply["ok"], true);
    let result = fs::read(&out).unwrap();
    let parsed = parse_docx(&result).unwrap();
    assert_eq!(parsed["blocks"][0]["text"], "Hello 世界\tRust");
    assert_eq!(parsed["blocks"][0]["runs"][0]["bold"], true);
    assert_eq!(
        DocxArchive::open(&result).unwrap().entries["word/custom-data.bin"],
        vec![0, 255, 127]
    );
    assert_eq!(
        DocxArchive::open(&fs::read(&path).unwrap())
            .unwrap()
            .xml("word/document.xml")
            .unwrap()
            .contains("Hello"),
        false
    );
    let _ = fs::remove_file(path);
    let _ = fs::remove_file(out);
}

#[test]
fn table_and_caption_commands() {
    let table = handle(&json!({"cmd": "table", "rows": 3, "cols": 2, "headerRow": true}))
        .unwrap()
        .unwrap();
    assert_eq!(table["ok"], true);
    assert_eq!(table["xml"].as_str().unwrap().matches("<w:tr>").count(), 3);
    let caption =
        handle(&json!({"cmd": "caption", "label": "Figure", "number": 5, "text": "Sample"}))
            .unwrap()
            .unwrap();
    assert!(caption["xml"].as_str().unwrap().contains("SEQ Figure"));
}

#[test]
fn image_and_chart_insertions_have_valid_relationships() {
    let path = temporary_file();
    let out = temporary_file();
    fs::write(&path, blank_docx(None).unwrap()).unwrap();
    let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/vFsAAAAASUVORK5CYII=";
    let reply = handle(&json!({
        "cmd": "save", "path": path, "out": out,
        "blocks": [
            {"kind": "image", "image": {"mime": "image/png", "base64": png, "widthPx": 80, "heightPx": 80}},
            {"kind": "chart", "chart": {
                "kind": "bar", "categories": ["A", "B"],
                "series": [{"name": "Revenue", "values": [12, 20]}]
            }}
        ]
    })).unwrap().unwrap();
    assert_eq!(reply["ok"], true);
    let archive = DocxArchive::open(&fs::read(&out).unwrap()).unwrap();
    assert!(archive.entries.contains_key("word/charts/chart1.xml"));
    assert!(archive
        .entries
        .contains_key("word/charts/embeddings/workbook1.xlsx"));
    assert!(archive
        .entries
        .contains_key("word/charts/_rels/chart1.xml.rels"));
    assert!(archive
        .entries
        .keys()
        .any(|n| n.starts_with("word/media/necli")));
    let parsed = parse_docx(&archive.to_bytes().unwrap()).unwrap();
    assert_eq!(parsed["blocks"][0]["type"], "image");
    assert_eq!(parsed["blocks"][1]["label"], "Chart");
    let _ = fs::remove_file(path);
    let _ = fs::remove_file(out);
}

#[test]
fn latex_and_hash_password() {
    let result = handle(&json!({"cmd": "latex2omml", "latex": r"\frac{x^2}{y}"}))
        .unwrap()
        .unwrap();
    assert!(result["omml"].as_str().unwrap().contains("<m:f>"));
    assert!(result["mathml"].as_str().unwrap().contains("<mfrac>"));
    let result = handle(&json!({"cmd": "hashPassword", "password": "secret", "spinCount": 0}))
        .unwrap()
        .unwrap();
    assert_eq!(result["algorithmSid"], 14);
    assert_eq!(result["spinCount"], 0);
}

#[test]
fn paragraph_line_spacing_roundtrips_with_python_semantics() {
    let original = temporary_file();
    let saved = temporary_file();
    fs::write(&original, blank_docx(None).unwrap()).unwrap();

    for (format, line, rule) in [
        (json!({"lineSpacing":1.25}), 300, "auto"),
        (
            json!({"lineSpacing":1.5, "lineRawTwips":500, "lineRule":"exact"}),
            500,
            "exact",
        ),
        (
            json!({"lineSpacing":2.0, "lineRawTwips":450, "lineRule":"auto"}),
            450,
            "auto",
        ),
        (
            json!({"lineSpacing":1.0, "spaceAfter":0, "spaceBefore":180}),
            240,
            "auto",
        ),
    ] {
        handle(&json!({
            "cmd":"save", "path":original, "out":saved,
            "blocks":[{"kind":"generated","block":{
                "type":"paragraph", "runs":[{"text":"Spacing"}], "format":format
            }}]
        }))
        .unwrap()
        .unwrap();
        let bytes = fs::read(&saved).unwrap();
        let xml = DocxArchive::open(&bytes)
            .unwrap()
            .xml("word/document.xml")
            .unwrap();
        assert!(xml.contains(&format!("w:line=\"{line}\"")), "{xml}");
        assert!(xml.contains(&format!("w:lineRule=\"{rule}\"")), "{xml}");
        let parsed = parse_docx(&bytes).unwrap();
        assert_eq!(parsed["blocks"][0]["format"]["lineRawTwips"], line);
        assert_eq!(parsed["blocks"][0]["format"]["lineRule"], rule);
    }

    let _ = fs::remove_file(original);
    let _ = fs::remove_file(saved);
}
