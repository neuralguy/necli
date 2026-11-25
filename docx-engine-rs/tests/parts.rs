use docx_engine_rs::{blank_docx, handle, parse_docx, DocxArchive};
use serde_json::json;
use std::fs;
use std::sync::atomic::{AtomicUsize, Ordering};

static NEXT: AtomicUsize = AtomicUsize::new(1);

fn temp() -> std::path::PathBuf {
    std::env::temp_dir().join(format!(
        "docx-native-test-{}-{}.docx",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ))
}

fn save_with(
    options: serde_json::Value,
    blocks: serde_json::Value,
) -> (DocxArchive, serde_json::Value) {
    let source = temp();
    let out = temp();
    fs::write(&source, blank_docx(None).unwrap()).unwrap();

    let saved = handle(&json!({
        "cmd": "save", "path": source, "out": out,
        "blocks": blocks, "options": options
    }))
    .unwrap()
    .unwrap();
    assert_eq!(saved["ok"], true);
    let bytes = fs::read(&out).unwrap();
    let parsed = parse_docx(&bytes).unwrap();
    let archive = DocxArchive::open(&bytes).unwrap();
    let _ = fs::remove_file(source);
    let _ = fs::remove_file(out);
    (archive, parsed)
}

#[test]
fn notes_and_comments_roundtrip() {
    let (archive, parsed) = save_with(
        json!({
            "footnotes": [{"id":"1","text":"A footnote"}],
            "endnotes": [{"id":"5","text":"End note"}],
            "comments": [
                {"id":"10","author":"Author","text":"First comment"},
                {"id":"11","author":"Reviewer","text":"A reply","parentId":"10","done":true}
            ]
        }),
        json!([{"kind":"original","docxIndex":0}]),
    );

    assert!(archive.entries.contains_key("word/footnotes.xml"));
    assert!(archive.entries.contains_key("word/endnotes.xml"));
    assert!(archive.entries.contains_key("word/comments.xml"));
    assert!(archive.entries.contains_key("word/commentsExtended.xml"));
    assert_eq!(parsed["footnotes"][0]["text"], "A footnote");
    assert_eq!(parsed["endnotes"][0]["text"], "End note");
    assert_eq!(parsed["comments"][0]["text"], "First comment");
    assert_eq!(parsed["comments"][1]["parentId"], "10");
    assert_eq!(parsed["comments"][1]["done"], true);
}

#[test]
fn headers_protection_and_page_properties_roundtrip() {
    let (archive, parsed) = save_with(
        json!({
            "header": {"text":"Company","pageNumber":false},
            "footer": {"text":"Page #","pageNumber":true},
            "watermark":"DRAFT",
            "titlePg":true,
            "pageColor":"F0F8FF",
            "protection":{"edit":"readOnly","enforced":true},
            "evenAndOddHeaders":true
        }),
        json!([{"kind":"original","docxIndex":0}]),
    );

    assert!(archive.entries.contains_key("word/header1.xml"));
    assert!(archive.entries.contains_key("word/footer1.xml"));
    assert!(archive
        .xml("word/document.xml")
        .unwrap()
        .contains("w:background"));
    assert!(archive
        .xml("word/settings.xml")
        .unwrap()
        .contains("documentProtection"));
    assert_eq!(parsed["headerText"], "Company");
    assert_eq!(parsed["footerText"], "Page #");
    assert_eq!(parsed["footerHasPageNumber"], true);
    assert_eq!(parsed["watermarkText"], "DRAFT");
    assert_eq!(parsed["protection"]["edit"], "readOnly");
    assert_eq!(parsed["evenAndOddHeaders"], true);
}

#[test]
fn header_links_have_their_own_relationship_file() {
    let (archive, _) = save_with(
        json!({
            "header": {
                "paras":[{"runs":[
                    {"text":"Open site","link":{"href":"https://example.com/?a=1&b=2"}}
                ]}]
            }
        }),
        json!([{"kind":"original","docxIndex":0}]),
    );

    let header = archive.xml("word/header1.xml").unwrap();
    let rels = archive.xml("word/_rels/header1.xml.rels").unwrap();
    assert!(header.contains("r:id=\"rId1\""));
    assert!(rels.contains("Target=\"https://example.com/?a=1&amp;b=2\""));
    assert!(rels.contains("TargetMode=\"External\""));
    assert!(roxmltree::Document::parse(&header).is_ok());
    assert!(roxmltree::Document::parse(&rels).is_ok());
}

#[test]
fn source_and_numbering_roundtrip() {
    let (_, parsed) = save_with(
        json!({
            "numbering":{"newDefs":[{"numId":8,"kind":"ordered"}]},
            "sources":[{"tag":"RUST","type":"Book","author":"Doe, Jane","title":"Programming","year":"2026"}]
        }),
        json!([{"kind":"generated","block":{
            "type":"listItem","list":{"numId":"8","kind":"ordered","ilvl":0},"runs":[{"text":"First"}]
        }}]),
    );

    assert_eq!(parsed["blocks"][0]["type"], "listItem");
    assert_eq!(parsed["blocks"][0]["list"]["numId"], "8");
    assert_eq!(parsed["sources"][0]["tag"], "RUST");
}

#[test]
fn ink_roundtrip_keeps_paragraph_text() {
    let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/vFsAAAAASUVORK5CYII=";
    let (archive, parsed) = save_with(
        json!({
            "inks":[{
                "blockIndex":0, "widthPx":45.0, "heightPx":25.0,
                "offsetXPx":10.0, "offsetYPx":20.0,
                "base64":png, "payload":"test strokes"
            }]
        }),
        json!([{"kind":"generated","block":{
            "type":"paragraph","text":"Paragraph with ink"
        }}]),
    );

    assert_eq!(parsed["blocks"][0]["type"], "paragraph");
    assert_eq!(parsed["blocks"][0]["text"], "Paragraph with ink");
    assert_eq!(parsed["inks"][0]["payload"], "test strokes");
    assert_eq!(parsed["inks"][0]["anchorIndex"], 0);
    assert!(archive.entries.contains_key("word/media/necliink1.png"));
}

#[test]
fn style_and_theme_updates_roundtrip() {
    let (archive, parsed) = save_with(
        json!({
            "styleUpserts": [{
                "styleId":"CustomNote",
                "type":"paragraph",
                "name":"Custom Note",
                "rPr":{"bold":true,"font":"Liberation Serif","sizeHalfPoints":24},
                "pPr":{"spaceAfterTwips":100}
            }],
            "themeFonts":{"major":"Arial","minor":"Calibri","eastAsia":"Noto Sans CJK SC"},
            "themeColors":{"accent1":"ABCDEF"}
        }),
        json!([{"kind":"generated","block":{
            "type":"paragraph","styleId":"CustomNote","text":"Styled text"
        }}]),
    );

    assert!(archive
        .xml("word/styles.xml")
        .unwrap()
        .contains("CustomNote"));
    assert!(archive.entries.contains_key("word/theme/theme1.xml"));
    assert_eq!(parsed["blocks"][0]["styleId"], "CustomNote");
    assert_eq!(parsed["themeFonts"]["major"], "Arial");
    assert_eq!(parsed["themeColors"]["accent1"], "ABCDEF");
}

#[test]
fn unsupported_edit_options_fail_instead_of_disappearing() {
    let source = temp();
    fs::write(&source, blank_docx(None).unwrap()).unwrap();
    let result = handle(&json!({
        "cmd":"save",
        "path":source,
        "blocks":[{"kind":"original","docxIndex":0}],
        "options":{"unsupportedFeature":true}
    }));
    assert!(result.unwrap_err().contains("not implemented"));
    let type_error = handle(&json!({
        "cmd":"save",
        "path":source,
        "blocks":[{"kind":"original","docxIndex":0}],
        "options":{"comments":"incorrect"}
    }));
    assert!(type_error.unwrap_err().contains("must be an array"));
    let _ = fs::remove_file(source);
}

#[test]
fn ink_outside_saved_blocks_is_rejected() {
    let source = temp();
    fs::write(&source, blank_docx(None).unwrap()).unwrap();
    let result = handle(&json!({
        "cmd":"save",
        "path":source,
        "blocks":[{"kind":"original","docxIndex":0}],
        "options":{"inks":[{"blockIndex":1,"widthPx":10,"heightPx":10}]}
    }));
    assert!(result.unwrap_err().contains("outside the saved blocks"));
    let _ = fs::remove_file(source);
}
