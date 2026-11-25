use pptx_engine_rs::{apply_operations, parse_deck, PptxArchive};
use serde_json::json;
use std::fs;
fn sandbox() -> std::path::PathBuf {
    let p = std::env::temp_dir().join(format!(
        "pptx-engine-rs-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    fs::create_dir_all(&p).unwrap();
    p
}
#[test]
fn blank_template_is_valid_and_noop_is_byte_identical() {
    let template = include_bytes!("../assets/blank.pptx");
    let archive = PptxArchive::open(template).unwrap();
    assert_eq!(archive.encode().unwrap(), template);
    let model = parse_deck(&archive).unwrap();
    assert_eq!(model["size"]["cx"], 12192000);
    assert_eq!(model["slides"].as_array().unwrap().len(), 1);
    assert_eq!(model["slides"][0]["elements"].as_array().unwrap().len(), 0);
}
#[test]
fn basic_document_generation_and_python_openable_xml() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let ops = vec![
        json!({"op":"add_text","slide_index":0,"text":"Welcome, 世界","transform":{"x":400000,"y":400000,"cx":5000000,"cy":1400000},
            "style":{"bold":true,"font_size":28,"color":"#4472C4"}}),
        json!({"op":"add_shape","slide_index":0,"shape":"ellipse","fill":{"type":"solid","color":"#99AAFF"},
            "transform":{"x":2000000,"y":2000000,"cx":2500000,"cy":1600000}}),
        json!({"op":"add_table","slide_index":0,"rows":[["Name","Value"],["Rust","100%"]],
            "transform":{"x":500000,"y":4000000,"cx":6000000,"cy":1600000}}),
        json!({"op":"edit_table_cell","slide_index":0,"element_id":"4","row":1,"column":1,"text":"Edited"}),
    ];
    let results = apply_operations(&mut archive, &mut deck, &ops, true).unwrap();
    assert_eq!(results.len(), 4);
    let bytes = archive.encode().unwrap();
    let copy = PptxArchive::open(&bytes).unwrap();
    let recovered = parse_deck(&copy).unwrap();
    assert_eq!(
        recovered["slides"][0]["elements"].as_array().unwrap().len(),
        3
    );
    assert_eq!(
        recovered["slides"][0]["elements"][2]["rows"][1][1]["text"]["paragraphs"][0]["runs"][0]
            ["text"],
        "Edited"
    );
    assert!(copy
        .xml("ppt/slides/slide1.xml")
        .unwrap()
        .contains("Welcome, 世界"));
}
#[test]
fn mutation_and_reordered_slide_paths_are_valid() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let operations = vec![
        json!({"op":"insert_blank_slide","slide_index":0}),
        json!({"op":"add_shape","slide_index":0,"shape":"rect"}),
        json!({"op":"duplicate_slide","slide_index":0}),
        json!({"op":"move_slide","from_index":2,"to_index":0}),
        json!({"op":"delete_slide","slide_index":1}),
        json!({"op":"set_slide_hidden","slide_index":0,"hidden":true}),
        json!({"op":"set_slide_background","slide_index":0,"color":"#123456"}),
        json!({"op":"set_slide_size","cx":14000000,"cy":8000000}),
    ];
    apply_operations(&mut archive, &mut deck, &operations, true).unwrap();
    let read = PptxArchive::open(&archive.encode().unwrap()).unwrap();
    let parsed = parse_deck(&read).unwrap();
    assert_eq!(parsed["size"]["cx"], 14000000);
    assert_eq!(parsed["slides"].as_array().unwrap().len(), 2);
    assert_eq!(read.slide_paths().unwrap().len(), 2);
    assert!(read
        .xml(parsed["slides"][0]["path"].as_str().unwrap())
        .unwrap()
        .contains("show=\"0\""));
}
#[test]
fn images_and_svg_png_are_available_from_json_cli() {
    let root = sandbox();
    let path = root.join("test.pptx");
    fs::write(&path, PptxArchive::blank().unwrap().encode().unwrap()).unwrap();
    let tiny_png="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==";
    let out = root.join("edited.pptx");
    let reply = pptx_engine_rs::handle(&json!({"cmd":"apply","path":path,"out":out,"operations":[{
        "op":"add_picture","slide_index":0,"extension":"png","data_base64":tiny_png,
        "transform":{"x":1000,"y":2000,"cx":1000000,"cy":1000000}
    }]}))
    .unwrap()
    .unwrap();
    assert_eq!(reply["ok"], true);
    let parsed = pptx_engine_rs::handle(&json!({"cmd":"parse","path":out}))
        .unwrap()
        .unwrap();
    assert_eq!(
        parsed["deck"]["slides"][0]["elements"][0]["type"],
        "picture"
    );
    let svg = pptx_engine_rs::handle(&json!({"cmd":"svg","path":out,"fitWidthPx":400}))
        .unwrap()
        .unwrap();
    assert!(svg["svg"].as_str().unwrap().contains("<svg"));
    let png = root.join("preview.png");
    let written =
        pptx_engine_rs::handle(&json!({"cmd":"png","path":out,"out":png,"fitWidthPx":400}))
            .unwrap()
            .unwrap();
    assert_eq!(written["ok"], true);
    assert!(fs::read(&png).unwrap().starts_with(b"\x89PNG\r\n\x1a\n"));
    fs::remove_dir_all(root).ok();
}
#[test]
fn failure_is_atomic_and_preserves_original() {
    let initial = PptxArchive::blank().unwrap();
    let mut archive = initial.clone();
    let mut model = parse_deck(&archive).unwrap();
    let operations = [
        json!({"op":"add_text","slide_index":0,"text":"some text"}),
        json!({"op":"set_font","slide_index":0,"element_id":"999","patch":{"bold":true}}),
    ];
    assert!(apply_operations(&mut archive, &mut model, &operations, true).is_err());
    assert_eq!(archive.encode().unwrap(), initial.encode().unwrap());
    assert_eq!(model["slides"][0]["elements"].as_array().unwrap().len(), 0);
}
#[test]
fn malicious_or_invalid_zip_is_rejected() {
    assert!(PptxArchive::open(b"not a ZIP file").is_err());
}

#[test]
fn nested_group_mutations_survive_save_and_reload() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let ops = [
        json!({"op":"add_text","slide_index":0,"text":"Before"}),
        json!({"op":"add_shape","slide_index":0,"text":"Sibling"}),
        json!({"op":"group","slide_index":0,"element_ids":["2","3"]}),
        json!({"op":"add_shape","slide_index":0,"text":"Another"}),
        json!({"op":"group","slide_index":0,"element_ids":["4","5"]}),
        json!({"op":"set_text","slide_index":0,"element_id":"2","text":"After"}),
    ];
    apply_operations(&mut archive, &mut deck, &ops, true).unwrap();
    let reloaded = PptxArchive::open(&archive.encode().unwrap()).unwrap();
    let recovered = parse_deck(&reloaded).unwrap();
    let top = &recovered["slides"][0]["elements"][0];
    assert_eq!(top["type"], "group");
    let inner = &top["children"][0];
    assert_eq!(inner["type"], "group");
    assert_eq!(
        inner["children"][0]["text"]["paragraphs"][0]["runs"][0]["text"],
        "After"
    );
}

#[test]
fn replace_all_understands_python_replacement_escapes() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let ops = [
        json!({"op":"add_text","slide_index":0,"text":"Hello WORLD"}),
        json!({"op":"replace_all","search":"world","replacement":r"\g<0>-\101-\\", "case_sensitive":false}),
    ];
    apply_operations(&mut archive, &mut deck, &ops, true).unwrap();
    let reloaded = parse_deck(&PptxArchive::open(&archive.encode().unwrap()).unwrap()).unwrap();
    assert_eq!(
        reloaded["slides"][0]["elements"][0]["text"]["paragraphs"][0]["runs"][0]["text"],
        "Hello WORLD-A-\\"
    );
}

#[test]
fn python_table_values_and_empty_dimensions_roundtrip() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    apply_operations(
        &mut archive,
        &mut deck,
        &[json!({
            "op":"add_table", "slide_index":0,
            "rows":[[true,false,null,["word",1],{"a":2,"b":false}]],
            "col_widths":[], "row_heights":[]
        })],
        true,
    )
    .unwrap();
    let deck = parse_deck(&PptxArchive::open(&archive.encode().unwrap()).unwrap()).unwrap();
    let element = &deck["slides"][0]["elements"][0];
    assert_eq!(element["col_widths"].as_array().unwrap().len(), 5);
    assert_eq!(element["row_heights"].as_array().unwrap().len(), 1);
    let text = |i: usize| {
        element["rows"][0][i]["text"]["paragraphs"][0]["runs"][0]["text"]
            .as_str()
            .unwrap()
    };
    assert_eq!(text(0), "True");
    assert_eq!(text(1), "False");
    assert_eq!(text(2), "None");
    assert_eq!(text(3), "['word', 1]");
    assert_eq!(text(4), "{'a': 2, 'b': False}");
}

#[test]
fn python_boolean_truthiness_in_transform_flags() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    apply_operations(&mut archive, &mut deck, &[
        json!({"op":"add_shape","slide_index":0,"shape":"rect", "transform":{"flip_v":1,"flip_h":0}}),
        json!({"op":"transform","slide_index":0,"element_id":"2","patch":{"flip_h":123}}),
    ], true).unwrap();
    let deck = parse_deck(&PptxArchive::open(&archive.encode().unwrap()).unwrap()).unwrap();
    assert_eq!(
        deck["slides"][0]["elements"][0]["transform"]["flip_h"],
        true
    );
    assert_eq!(
        deck["slides"][0]["elements"][0]["transform"]["flip_v"],
        true
    );
}

#[test]
fn replacing_text_does_not_create_text_body_on_pictures() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==";
    apply_operations(
        &mut archive,
        &mut deck,
        &[
            json!({"op":"add_picture","slide_index":0,"data_base64":png,"extension":"png"}),
            json!({"op":"add_shape","slide_index":0,"text":"Hello"}),
            json!({"op":"replace_all","search":"absent","replacement":"new"}),
            json!({"op":"replace_all","search":"Hello","replacement":"Done"}),
        ],
        true,
    )
    .unwrap();
    assert!(deck["slides"][0]["elements"][0]["text"].is_null());
    assert_eq!(deck["slides"][0]["elements"][0]["dirty"], true);
    // Newly inserted elements are dirty before the first save. Capture a clean,
    // already-parsed picture before a subsequent text replacement.
    let mut archive = PptxArchive::open(&archive.encode().unwrap()).unwrap();
    // A python-pptx picture typically has no explicit fill/stroke on its shape.
    // Model that source XML instead of our own newly inserted picture defaults.
    let source = archive.xml("ppt/slides/slide1.xml").unwrap();
    let (picture, remainder) = source.split_once("</p:pic>").unwrap();
    assert!(picture.contains("<a:noFill/><a:ln><a:noFill/></a:ln>"));
    let picture = picture.replacen("<a:noFill/><a:ln><a:noFill/></a:ln>", "", 1);
    archive.put(
        "ppt/slides/slide1.xml",
        format!("{picture}</p:pic>{remainder}"),
    );
    let mut deck = parse_deck(&archive).unwrap();
    assert_eq!(
        deck["slides"][0]["elements"][0]["fill"],
        serde_json::Value::Null
    );
    let picture_xml = deck["slides"][0]["elements"][0]["anchor"]["original_xml"]
        .as_str()
        .unwrap()
        .to_owned();
    apply_operations(
        &mut archive,
        &mut deck,
        &[
            json!({"op":"replace_all","search":"unmatched","replacement":"x"}),
            json!({"op":"replace_all","search":"Done","replacement":"Final"}),
            json!({"op":"duplicate_slide","slide_index":0,"clear_text":true}),
        ],
        true,
    )
    .unwrap();
    assert!(deck["slides"][1]["elements"][0]["text"].is_null());
    assert_eq!(deck["slides"][1]["elements"][0]["dirty"], false);
    let saved = PptxArchive::open(&archive.encode().unwrap()).unwrap();
    let slide = saved.xml("ppt/slides/slide2.xml").unwrap();
    assert!(
        slide.contains(&picture_xml),
        "unchanged picture XML must be preserved"
    );
    assert_eq!(
        parse_deck(&saved).unwrap()["slides"][1]["elements"][0]["fill"],
        serde_json::Value::Null
    );
}

#[test]
fn inserting_blank_slide_matches_python_layout_relationships() {
    for missing in [false, true] {
        let mut archive = PptxArchive::blank().unwrap();
        let slide = "ppt/slides/slide1.xml";
        if missing {
            archive.set_rels(slide, &[]);
        } else {
            let mut relations = archive.rels(slide).unwrap();
            assert_eq!(relations.len(), 1);
            relations[0].id = "rId9".into();
            archive.set_rels(slide, &relations);
        }
        let mut deck = parse_deck(&archive).unwrap();
        apply_operations(
            &mut archive,
            &mut deck,
            &[json!({"op":"insert_blank_slide","slide_index":1})],
            true,
        )
        .unwrap();
        let relations = archive.rels("ppt/slides/slide2.xml").unwrap();
        if missing {
            assert!(relations.is_empty());
        } else {
            assert_eq!(relations.len(), 1);
            assert_eq!(relations[0].id, "rId1");
            assert!(relations[0].kind.ends_with("/slideLayout"));
        }
        assert_eq!(archive.slide_paths().unwrap().len(), 2);
        assert_eq!(
            parse_deck(&PptxArchive::open(&archive.encode().unwrap()).unwrap()).unwrap()["slides"]
                .as_array()
                .unwrap()
                .len(),
            2
        );
    }
}

#[test]
fn absent_or_incomplete_slide_size_uses_python_defaults() {
    for missing in [true, false] {
        let mut archive = PptxArchive::blank().unwrap();
        let raw = archive.xml("ppt/presentation.xml").unwrap();
        let a = raw.find("<p:sldSz ").unwrap();
        let b = a + raw[a..].find("/>").unwrap() + 2;
        let substitution = if missing {
            ""
        } else {
            "<p:sldSz cx=\"7777777\"/>"
        };
        archive.put(
            "ppt/presentation.xml",
            format!("{}{}{}", &raw[..a], substitution, &raw[b..]),
        );
        let deck = parse_deck(&archive).unwrap();
        assert_eq!(
            deck["size"]["cx"],
            if missing { 9_144_000 } else { 7_777_777 }
        );
        assert_eq!(deck["size"]["cy"], 6_858_000);
    }
}

#[test]
fn image_extension_mime_and_zip_compression_match_python() {
    use std::io::Cursor;
    use zip::{CompressionMethod, ZipArchive};
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let base64_png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==";
    apply_operations(&mut archive, &mut deck, &[
        json!({"op":"add_picture","slide_index":0,"extension":".jfif","data_base64":base64_png}),
        json!({"op":"add_picture","slide_index":0,"extension":"AVIF","data_base64":base64_png}),
        json!({"op":"add_picture","slide_index":0,"extension":"ICO","data_base64":base64_png}),
    ],true).unwrap();
    let content_types = archive.xml("[Content_Types].xml").unwrap();
    assert!(content_types.contains("Extension=\"jfif\" ContentType=\"image/jfif\""));
    assert!(content_types.contains("Extension=\"avif\" ContentType=\"image/avif\""));
    assert!(content_types.contains("Extension=\"ico\" ContentType=\"image/vnd.microsoft.icon\""));
    let bytes = archive.encode().unwrap();
    let mut zipped = ZipArchive::new(Cursor::new(bytes)).unwrap();
    for index in 0..zipped.len() {
        let entry = zipped.by_index(index).unwrap();
        let expected = if entry.name().ends_with(".xml") || entry.name().ends_with(".rels") {
            CompressionMethod::Deflated
        } else {
            CompressionMethod::Stored
        };
        assert_eq!(
            entry.compression(),
            expected,
            "{} compression differs from Python",
            entry.name()
        );
    }
    assert_eq!(
        parse_deck(&archive).unwrap()["slides"][0]["elements"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
}

#[test]
fn rust_inspection_is_compact_and_validation_detects_broken_links() {
    let mut archive = PptxArchive::blank().unwrap();
    let path = sandbox().join("checked.pptx");
    fs::write(&path, archive.encode().unwrap()).unwrap();
    let summary = pptx_engine_rs::handle(&json!({"cmd":"summary","path":path}))
        .unwrap()
        .unwrap();
    assert_eq!(summary["slide_count"], 1);
    assert_eq!(summary["slides"][0]["element_count"], 0);
    let inspected = pptx_engine_rs::handle(&json!({"cmd":"inspect","path":path}))
        .unwrap()
        .unwrap();
    assert!(inspected["slide"].get("body_prefix").is_none());
    let full = pptx_engine_rs::handle(&json!({"cmd":"inspect","path":path,"fullModel":true}))
        .unwrap()
        .unwrap();
    assert!(full["slide"].get("body_prefix").is_some());
    let clean = pptx_engine_rs::handle(&json!({"cmd":"validate","path":path}))
        .unwrap()
        .unwrap();
    assert_eq!(clean["valid"], true);
    archive.put(
        "ppt/slides/_rels/slide1.xml.rels",
        archive
            .xml("ppt/slides/_rels/slide1.xml.rels")
            .unwrap()
            .replace(
                "../slideLayouts/slideLayout7.xml",
                "../slideLayouts/no-such-layout.xml",
            ),
    );
    // The generated blank deck may use a different layout filename, so also
    // explicitly corrupt one existing target without guessing filenames.
    let source = archive.xml("ppt/slides/_rels/slide1.xml.rels").unwrap();
    let source = regex::Regex::new(r#"Target="[^"]+""#)
        .unwrap()
        .replace(&source, "Target=\"../slideLayouts/missing.xml\"")
        .into_owned();
    archive.put("ppt/slides/_rels/slide1.xml.rels", source);
    fs::write(&path, archive.encode().unwrap()).unwrap();
    let bad = pptx_engine_rs::handle(&json!({"cmd":"validate","path":path}))
        .unwrap()
        .unwrap();
    assert_eq!(bad["valid"], false);
    assert!(bad["issues"]
        .as_array()
        .unwrap()
        .iter()
        .any(|e| e["code"] == "broken_relationship"));
}

#[test]
fn rust_atomic_cli_save_preserves_existing_file_on_validation_failure() {
    let path = sandbox().join("preserve-me.pptx");
    let original = PptxArchive::blank().unwrap().encode().unwrap();
    fs::write(&path, &original).unwrap();
    let no_overwrite = pptx_engine_rs::handle(&json!({"cmd":"new","out":path,"overwrite":false}));
    assert!(no_overwrite.is_err());
    assert_eq!(fs::read(&path).unwrap(), original);
    let invalid_xml = pptx_engine_rs::handle(&json!({
        "cmd":"apply","path":path,"out":path,
        "operations":[{"op":"add_text","slide_index":0,"text":"invalid XML control \u{0001}"}]
    }));
    assert!(
        invalid_xml.is_err(),
        "Generated invalid OOXML must not be saved"
    );
    assert!(invalid_xml.unwrap_err().contains("validation"));
    assert_eq!(fs::read(&path).unwrap(), original);
}

#[test]
fn duplicate_zip_names_are_rejected_before_parsing() {
    use std::io::{Cursor, Write};
    use zip::{write::FileOptions, ZipWriter};
    let mut out = ZipWriter::new(Cursor::new(Vec::new()));
    let options = FileOptions::default();
    for _ in 0..2 {
        out.start_file("ppt/presentation.xml", options).unwrap();
        out.write_all(b"<test/>").unwrap();
    }
    let bytes = out.finish().unwrap().into_inner();
    match PptxArchive::open(&bytes) {
        Ok(_) => panic!("Duplicate PPTX ZIP parts were accepted"),
        Err(err) => assert!(err.contains("duplicate PPTX archive part"), "{err}"),
    }
}

#[test]
fn inspect_hides_raw_xml_but_keeps_text_vertical_alignment() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    apply_operations(
        &mut archive,
        &mut deck,
        &[json!({"op":"add_text","slide_index":0,"text":"Hello"})],
        true,
    )
    .unwrap();
    let path = sandbox().join("inspect-anchor.pptx");
    fs::write(&path, archive.encode().unwrap()).unwrap();
    // The parser exposes body.anchor as middle/bottom for layout semantics;
    // do not strip it together with element.anchor from inspect's output.
    let mut raw = archive.xml("ppt/slides/slide1.xml").unwrap();
    raw = raw.replace("anchor=\"t\"", "anchor=\"b\"");
    archive.put("ppt/slides/slide1.xml", raw);
    fs::write(&path, archive.encode().unwrap()).unwrap();
    let inspected = pptx_engine_rs::handle(&json!({"cmd":"inspect","path":path}))
        .unwrap()
        .unwrap();
    let element = &inspected["slide"]["elements"][0];
    assert!(element.get("anchor").is_none());
    assert_eq!(element["text"]["anchor"], "bottom");
    assert!(inspected["slide"].get("body_prefix").is_none());
}

#[test]
fn serialization_errors_are_atomic_across_multiple_slides() {
    let mut archive = PptxArchive::blank().unwrap();
    let mut deck = parse_deck(&archive).unwrap();
    let original_zip = archive.encode().unwrap();
    let original_model = deck.clone();
    let result = apply_operations(
        &mut archive,
        &mut deck,
        &[
            json!({"op":"insert_blank_slide","slide_index":1}),
            json!({"op":"add_text","slide_index":0,"text":"first"}),
            json!({"op":"add_shape","slide_index":1,"text":"will fail on save",
            "fill":{"type":"unsupported-color-type"}}),
        ],
        true,
    );
    assert!(result.is_err());
    assert_eq!(archive.encode().unwrap(), original_zip);
    assert_eq!(deck, original_model);
}

#[test]
fn huge_png_preview_is_rejected_before_canvas_allocation() {
    let path = sandbox().join("oversized-preview.pptx");
    let mut archive = PptxArchive::blank().unwrap();
    archive.set_slide_size(10000, 800000000).unwrap();
    fs::write(&path, archive.encode().unwrap()).unwrap();
    let result = pptx_engine_rs::handle(&json!({"cmd":"renderPng","path":path,"fitWidthPx":1280}));
    assert!(result.unwrap_err().contains("safety limit"));
}

#[test]
fn editing_legacy_package_does_not_reject_unrelated_preexisting_issue() {
    let root = sandbox();
    let source = root.join("legacy-with-stale-link.pptx");
    let output = root.join("legacy-edited.pptx");
    let mut archive = PptxArchive::blank().unwrap();
    let raw = archive.xml("ppt/slides/_rels/slide1.xml.rels").unwrap();
    let broken = regex::Regex::new(r#"Target="[^"]+""#)
        .unwrap()
        .replace(&raw, "Target=\"../slideLayouts/nonexistent99.xml\"")
        .into_owned();
    archive.put("ppt/slides/_rels/slide1.xml.rels", broken);
    fs::write(&source, archive.encode().unwrap()).unwrap();
    let response = pptx_engine_rs::handle(&json!({
        "cmd":"apply","path":source,"out":output,
        "operations":[{"op":"add_text","slide_index":0,"text":"new content"}]
    }))
    .unwrap()
    .unwrap();
    assert_eq!(response["ok"], true);
    let report = pptx_engine_rs::handle(&json!({"cmd":"validate","path":output}))
        .unwrap()
        .unwrap();
    assert_eq!(report["valid"], false);
    assert!(report["issues"]
        .as_array()
        .unwrap()
        .iter()
        .any(|e| e["code"] == "broken_relationship"));
    let saved = PptxArchive::open(&fs::read(output).unwrap()).unwrap();
    assert!(saved
        .xml("ppt/slides/slide1.xml")
        .unwrap()
        .contains("new content"));
}
