use std::fs;
use std::sync::atomic::{AtomicUsize, Ordering};

use docx_engine_rs::{blank_docx, handle, parse_docx, DocxArchive};
use serde_json::json;

static COUNTER: AtomicUsize = AtomicUsize::new(1);

fn path() -> std::path::PathBuf {
    std::env::temp_dir().join(format!(
        "necli-docx-compat-{}-{}.docx",
        std::process::id(),
        COUNTER.fetch_add(1, Ordering::Relaxed)
    ))
}

#[test]
fn untouched_document_is_identical_at_byte_level() {
    let input = path();
    let output = path();
    let mut archive = DocxArchive::open(&blank_docx(None).unwrap()).unwrap();
    archive
        .entries
        .insert("customXml/foreign-data.bin".into(), vec![0, 1, 2, 255, 127]);
    let bytes = archive.to_bytes().unwrap();
    fs::write(&input, &bytes).unwrap();

    let parsed = parse_docx(&bytes).unwrap();
    let blocks = parsed["blocks"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|block| block["hidden"] != true)
        .map(|block| json!({"kind":"original","docxIndex":block["docxIndex"]}))
        .collect::<Vec<_>>();

    let answer = handle(&json!({
        "cmd":"save",
        "path":input,
        "out":output,
        "blocks":blocks
    }))
    .unwrap()
    .unwrap();

    assert_eq!(answer["ok"], true);
    assert_eq!(fs::read(&output).unwrap(), bytes);

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn raw_properties_are_preserved_during_targeted_changes() {
    let input = path();
    let output = path();
    fs::write(&input, blank_docx(None).unwrap()).unwrap();

    let block = json!({
        "type":"paragraph",
        "styleId":"Heading2",
        "rawPPr":"<w:pPr><w:keepNext/><w:spacing w:before=\"123\"/><w:contextualSpacing/></w:pPr>",
        "runs":[{
            "text":"Changed",
            "color":"AABBCC",
            "rawRPr":"<w:rPr><w:sz w:val=\"21\"/><w:color w:val=\"000000\"/><w:smallCaps/></w:rPr>"
        }]
    });

    let answer = handle(&json!({
        "cmd":"save",
        "path":input,
        "out":output,
        "blocks":[{"kind":"generated","block":block}]
    }))
    .unwrap()
    .unwrap();

    assert_eq!(answer["ok"], true);
    let archive = DocxArchive::open(&fs::read(&output).unwrap()).unwrap();
    let xml = archive.xml("word/document.xml").unwrap();
    assert!(xml.contains("<w:keepNext/>"));
    assert!(xml.contains("<w:contextualSpacing/>"));
    assert!(xml.contains("<w:spacing w:before=\"123\"/>"));
    assert!(xml.contains("<w:smallCaps/>"));
    assert!(xml.contains("<w:sz w:val=\"21\"/>"));
    assert!(xml.contains("<w:color w:val=\"AABBCC\"/>"));
    assert!(!xml.contains("<w:color w:val=\"000000\"/>"));

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn comments_fields_and_bookmarks_serialize_as_word_xml() {
    let input = path();
    let output = path();
    fs::write(&input, blank_docx(None).unwrap()).unwrap();
    let block = json!({
        "type":"paragraph",
        "bookmarks":["LocationA","LocationB"],
        "runs":[
            {"text":"first","commentIds":["11"],"refField":"LocationA"},
            {"text":"second","commentIds":["11","12"],"xeTerm":"indexing"},
            {"text":"third","commentIds":["12"],"instrField":"DATE"}
        ]
    });

    let answer = handle(&json!({
        "cmd":"save",
        "path":input,
        "out":output,
        "blocks":[{"kind":"generated","block":block}]
    }))
    .unwrap()
    .unwrap();
    assert_eq!(answer["ok"], true);
    let xml = DocxArchive::open(&fs::read(&output).unwrap())
        .unwrap()
        .xml("word/document.xml")
        .unwrap();
    assert!(xml.contains(" REF LocationA \\h "));
    assert!(xml.contains(" XE &quot;indexing&quot; ") || xml.contains(" XE \"indexing\" "));
    assert!(xml.contains(" DATE "));
    assert!(xml.contains("commentRangeStart w:id=\"11\""));
    assert!(xml.contains("commentRangeEnd w:id=\"12\""));
    let doc = roxmltree::Document::parse(&xml).unwrap();
    let ids = doc
        .descendants()
        .filter(|n| n.is_element() && n.tag_name().name() == "bookmarkStart")
        .filter_map(|n| {
            n.attribute((
                "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
                "id",
            ))
        })
        .collect::<Vec<_>>();
    assert_eq!(ids.len(), 2);
    assert_ne!(ids[0], ids[1]);

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn content_controls_keep_metadata_and_original_shell() {
    let input = path();
    let output = path();
    let mut archive = DocxArchive::open(&blank_docx(None).unwrap()).unwrap();
    let document = archive.xml("word/document.xml").unwrap();
    let content_control = concat!(
        "<w:sdt><w:sdtPr><w:alias w:val=\"Client\"/>",
        "<w:tag w:val=\"client-id\"/><w:date/></w:sdtPr>",
        "<w:sdtContent><w:p><w:r><w:t>Original</w:t></w:r></w:p>",
        "</w:sdtContent></w:sdt>"
    );
    archive.set_xml(
        "word/document.xml",
        document.replacen("<w:p/>", content_control, 1),
    );
    let bytes = archive.to_bytes().unwrap();
    fs::write(&input, bytes).unwrap();
    let parsed = parse_docx(&fs::read(&input).unwrap()).unwrap();
    assert_eq!(parsed["blocks"][0]["type"], "paragraph");
    assert_eq!(parsed["blocks"][0]["sdtShell"]["alias"], "Client");
    assert_eq!(parsed["blocks"][0]["sdtShell"]["tag"], "client-id");
    assert_eq!(parsed["blocks"][0]["sdtShell"]["controlType"], "date");

    let mut changed = parsed["blocks"][0].clone();
    changed["text"] = json!("Updated");
    changed["runs"] = json!([{"text":"Updated"}]);

    let saved = handle(&json!({
        "cmd":"save",
        "path":input,
        "out":output,
        "blocks":[{"kind":"generated","block":changed}]
    }))
    .unwrap()
    .unwrap();
    assert_eq!(saved["ok"], true);

    let xml = DocxArchive::open(&fs::read(&output).unwrap())
        .unwrap()
        .xml("word/document.xml")
        .unwrap();
    assert!(xml.contains("w:tag w:val=\"client-id\""));
    assert!(xml.contains("Updated"));
    assert!(!xml.contains(">Original<"));
    assert!(roxmltree::Document::parse(&xml).is_ok());

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn page_break_and_deleted_text_are_separate_ooxml_kinds() {
    let input = path();
    let output = path();
    fs::write(&input, blank_docx(None).unwrap()).unwrap();

    handle(&json!({
        "cmd":"save",
        "path":input,
        "out":output,
        "blocks":[{"kind":"generated","block":{
            "type":"paragraph",
            "runs":[
                {"text":"before\u{000C}after\nnext"},
                {"text":"obsolete","del":{"author":"Tester","id":"1"}}
            ]
        }}]
    }))
    .unwrap()
    .unwrap();

    let xml = DocxArchive::open(&fs::read(&output).unwrap())
        .unwrap()
        .xml("word/document.xml")
        .unwrap();
    assert!(xml.contains("<w:br w:type=\"page\"/>"));
    assert!(xml.contains("<w:delText xml:space=\"preserve\">obsolete</w:delText>"));
    assert!(roxmltree::Document::parse(&xml).is_ok());

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn image_wrap_variants_preserve_anchor_layout_and_relationships() {
    let input = path();
    let output = path();
    let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/vFsAAAAASUVORK5CYII=";
    fs::write(&input, blank_docx(None).unwrap()).unwrap();

    for (wrap, expected) in [
        ("square-left", "square-left"),
        ("square-right", "square-right"),
        ("tight-left", "tight-left"),
        ("tight-right", "tight-right"),
        ("through-left", "through-left"),
        ("through-right", "through-right"),
        ("topBottom", "topBottom"),
        ("behind", "behind"),
        ("front", "front"),
    ] {
        handle(&json!({
            "cmd":"save","path":input,"out":output,
            "blocks":[{"kind":"image","image":{
                "mime":"image/png","base64":png,
                "widthPx":100.0,"heightPx":50.0,"wrap":wrap
            }}]
        }))
        .unwrap()
        .unwrap();

        let bytes = fs::read(&output).unwrap();
        let archive = DocxArchive::open(&bytes).unwrap();
        let xml = archive.xml("word/document.xml").unwrap();
        let drawing = roxmltree::Document::parse(&xml).unwrap();
        let anchor = drawing
            .descendants()
            .find(|node| node.is_element() && node.tag_name().name() == "anchor")
            .unwrap();
        let names = anchor
            .children()
            .filter(|node| node.is_element())
            .map(|node| node.tag_name().name().to_owned())
            .collect::<Vec<_>>();
        let wrap_position = names
            .iter()
            .position(|name| name.starts_with("wrap"))
            .unwrap();
        let doc_pr_position = names.iter().position(|name| name == "docPr").unwrap();
        assert!(
            wrap_position < doc_pr_position,
            "invalid wp:anchor element order for {wrap}"
        );

        let parsed = parse_docx(&bytes).unwrap();
        assert_eq!(parsed["blocks"][0]["imageWrap"], expected, "{wrap}");
        assert!(archive
            .entries
            .keys()
            .any(|name| name.starts_with("word/media/necli")));

        let links = archive.xml("word/_rels/document.xml.rels").unwrap();
        assert!(links.contains("relationships/image"));
    }

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn table_model_respects_column_widths_spans_and_rich_runs() {
    let input = path();
    let output = path();
    fs::write(&input, blank_docx(None).unwrap()).unwrap();

    handle(&json!({
        "cmd":"save","path":input,"out":output,
        "blocks":[{"kind":"generated","block":{
            "type":"table","table":{
                "colWidthsTwips":[1800,3600],
                "rows":[
                    [
                        {"text":"Title","bold":true,"fill":"CCDDFF","align":"center"},
                        {"paras":[{"runs":[{"text":"Hello","italic":true},{"text":" world","bold":true}]}],
                         "vAlign":"center"}
                    ],
                    [
                        {"text":"Merged cell","colSpan":2}
                    ]
                ]
            }
        }}]
    }))
    .unwrap()
    .unwrap();

    let archive = DocxArchive::open(&fs::read(&output).unwrap()).unwrap();
    let xml = archive.xml("word/document.xml").unwrap();
    assert!(xml.contains("<w:gridCol w:w=\"1800\"/>"));
    assert!(xml.contains("<w:gridCol w:w=\"3600\"/>"));
    assert!(xml.contains("<w:tblW w:w=\"5400\" w:type=\"dxa\"/>"));
    assert!(xml.contains("<w:gridSpan w:val=\"2\"/>"));
    assert!(xml.contains("<w:tcW w:w=\"5400\" w:type=\"dxa\"/>"));
    assert!(xml.contains("<w:b/>"));
    assert!(xml.contains("<w:i/>"));
    assert!(xml.contains("<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"CCDDFF\"/>"));
    assert!(roxmltree::Document::parse(&xml).is_ok());

    let parsed = parse_docx(&archive.to_bytes().unwrap()).unwrap();
    assert_eq!(parsed["blocks"][0]["type"], "table");
    assert_eq!(
        parsed["blocks"][0]["table"]["rows"][0][0]["paras"][0],
        "Title"
    );
    assert_eq!(
        parsed["blocks"][0]["table"]["rows"][0][1]["paras"][0],
        "Hello world"
    );

    let _ = fs::remove_file(input);
    let _ = fs::remove_file(output);
}

#[test]
fn malformed_table_cells_are_rejected_instead_of_dropping_data() {
    let input = path();
    fs::write(&input, blank_docx(None).unwrap()).unwrap();

    for bad_cell in [
        json!({"runs":[{"text":"must not vanish"}]}),
        json!({"paras":"not an array"}),
        json!({"paras":[{"runs":[{"text":"unsupported","link":{"href":"https://example.com"}}]}]}),
    ] {
        let result = handle(&json!({
            "cmd":"save","path":input,
            "blocks":[{"kind":"generated","block":{
                "type":"table","table":{"rows":[[bad_cell]]}
            }}]
        }));
        assert!(result.is_err(), "bad table cell was silently accepted");
    }

    let _ = fs::remove_file(input);
}
