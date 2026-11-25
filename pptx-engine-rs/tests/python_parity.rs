use pptx_engine_rs::{parse_deck, PptxArchive};
use serde_json::Value;
use std::fs;
use std::process::Command;

fn assert_near(a: &Value, b: &Value, path: &str) {
    if let (Some(x), Some(y)) = (a.as_f64(), b.as_f64()) {
        assert!(
            (x - y).abs() <= 1e-7 * (1.0 + x.abs().max(y.abs())),
            "numeric render mismatch at {path}: {x} != {y}"
        );
        return;
    }
    match (a, b) {
        (Value::Object(left), Value::Object(right)) => {
            assert_eq!(left.len(), right.len(), "different keys at {path}");
            for (key, value) in left {
                let other = right
                    .get(key)
                    .unwrap_or_else(|| panic!("missing {key} at {path}"));
                assert_near(value, other, &format!("{path}/{key}"));
            }
        }
        (Value::Array(left), Value::Array(right)) => {
            assert_eq!(left.len(), right.len(), "different array sizes at {path}");
            for (index, (x, y)) in left.iter().zip(right).enumerate() {
                assert_near(x, y, &format!("{path}/{index}"));
            }
        }
        _ => assert_eq!(a, b, "render mismatch at {path}"),
    }
}

// Python ElementTree reserializes nested group child anchors, inserting
// namespace declarations and whitespace. Rust preserves the original XML.
// Only compare the semantic part of nested child anchors, not that lexical
// representation. Top-level XML anchors remain checked byte-for-byte.
fn normalize_nested_anchors(value: &mut Value) {
    if let Some(children) = value.get_mut("children").and_then(Value::as_array_mut) {
        for child in children {
            if let Some(anchor) = child.get_mut("anchor") {
                anchor["original_xml"] = Value::Null;
            }
            normalize_nested_anchors(child);
        }
    }
}
fn normalize_deck_nested_anchors(deck: &mut Value) {
    if let Some(slides) = deck["slides"].as_array_mut() {
        for slide in slides {
            if let Some(elements) = slide["elements"].as_array_mut() {
                for el in elements {
                    normalize_nested_anchors(el);
                }
            }
        }
    }
}

#[test]
#[ignore = "Requires Python source tree, python-pptx and PIL"]
fn compare_external_python_pptx_fixtures() {
    let folder =
        std::env::temp_dir().join(format!("pptx-rust-python-parity-{}", std::process::id()));
    fs::create_dir_all(&folder).unwrap();
    let status = Command::new("python3")
        .arg("tests/fixtures-generator.py")
        .arg(&folder)
        .status()
        .unwrap();
    assert!(status.success(), "Fixture generator must succeed");
    for case in [
        "blank",
        "basic",
        "table",
        "picture",
        "chart",
        "title",
        "decorated",
        "relocated_theme",
        "adjusted",
        "merged_table",
        "rich_text",
        "custom_slide_name",
        "nested_group",
        "external_link",
        "background",
        "multi_slide",
        "rotated_picture",
        "layout_id9",
        "no_layout",
        "missing_size",
        "partial_size",
    ] {
        let path = folder.join(format!("{case}.pptx"));
        let contents = fs::read(&path).unwrap();
        let rust = parse_deck(&PptxArchive::open(&contents).unwrap()).unwrap();

        let python=Command::new("python3").arg("-c")
            .arg("import json,sys; from pathlib import Path; from necli.infrastructure.documents.pptx.engine import PptxDocument; print(json.dumps(PptxDocument.open_bytes(Path(sys.argv[1]).read_bytes()).to_model(),ensure_ascii=False))")
            .arg(&path).env("PYTHONPATH","../src")
            .output().unwrap();
        assert!(
            python.status.success(),
            "Python PPTX parser: {}",
            String::from_utf8_lossy(&python.stderr)
        );
        let mut expected: Value = serde_json::from_slice(&python.stdout).unwrap();
        let mut rust = rust;
        normalize_deck_nested_anchors(&mut rust);
        normalize_deck_nested_anchors(&mut expected);
        assert_eq!(
            rust, expected,
            "Parsing Python-produced {case}.pptx differed"
        );
        let rendered_python=Command::new("python3").arg("-c")
            .arg("import json,sys; from pathlib import Path; from necli.infrastructure.documents.pptx.engine import PptxDocument; from necli.infrastructure.documents.pptx.render import build_render_slide; p=PptxDocument.open_bytes(Path(sys.argv[1]).read_bytes()); print(json.dumps(build_render_slide(p,0,960),ensure_ascii=False))")
            .arg(&path).env("PYTHONPATH","../src").output().unwrap();
        assert!(
            rendered_python.status.success(),
            "Python render model: {}",
            String::from_utf8_lossy(&rendered_python.stderr)
        );
        let expected_tree: Value = serde_json::from_slice(&rendered_python.stdout).unwrap();
        let rust_tree = pptx_engine_rs::handle(&serde_json::json!({
            "cmd":"renderTree","path":path,"slideIndex":0,"fitWidthPx":960
        }))
        .unwrap()
        .unwrap()["slide"]
            .clone();
        assert_near(&expected_tree, &rust_tree, &format!("{case}/renderTree"));
        let python_svg = Command::new("python3")
            .arg("-c")
            .arg("import sys; from pathlib import Path; from necli.infrastructure.documents.pptx.engine import PptxDocument; from necli.infrastructure.documents.pptx.render import render_svg; doc=PptxDocument.open_bytes(Path(sys.argv[1]).read_bytes()); print(render_svg(doc, 0, 960), end='')")
            .arg(&path)
            .env("PYTHONPATH", "../src")
            .output()
            .unwrap();
        assert!(
            python_svg.status.success(),
            "Python SVG: {}",
            String::from_utf8_lossy(&python_svg.stderr)
        );
        let rust_svg = pptx_engine_rs::handle(&serde_json::json!({
            "cmd": "renderSvg", "path": path, "slideIndex": 0, "fitWidthPx": 960
        }))
        .unwrap()
        .unwrap();
        assert_eq!(
            rust_svg["svg"].as_str().unwrap().as_bytes(),
            python_svg.stdout,
            "SVG output differs for {case}"
        );
    }
    fs::remove_dir_all(folder).ok();
}

#[test]
#[ignore = "Requires original Python PPTX engine and python-pptx"]
fn compare_pptx_operation_batches() {
    let binary = env!("CARGO_BIN_EXE_pptx-engine");
    let output = Command::new("python3")
        .arg("tests/operations-parity.py")
        .env("PYTHONPATH", "../src")
        .env("PPTX_RUST_BINARY", binary)
        .output()
        .expect("Python should be available");
    assert!(
        output.status.success(),
        "Python vs Rust operation parity failed:\nstdout:\n{}\nstderr:\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
#[ignore = "Requires original Python PPTX engine and python-pptx"]
fn compare_noncanonical_pptx_editing() {
    let binary = env!("CARGO_BIN_EXE_pptx-engine");
    let output = Command::new("python3")
        .arg("tests/complex-parity.py")
        .env("PYTHONPATH", "../src")
        .env("PPTX_RUST_BINARY", binary)
        .output()
        .expect("Python must be available");
    assert!(
        output.status.success(),
        "Complex PPTX parity failed:\n{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
#[ignore = "Requires original Python PPTX engine and Pillow"]
fn compare_seeded_editing_chains() {
    let binary = env!("CARGO_BIN_EXE_pptx-engine");
    let output = Command::new("python3")
        .arg("tests/stress-parity.py")
        .env("PYTHONPATH", "../src")
        .env("PPTX_RUST_BINARY", binary)
        .env("PPTX_STRESS_CASES", "80")
        .output()
        .expect("Python must be available");
    assert!(
        output.status.success(),
        "Seeded PPTX parity failed:\n{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
#[ignore = "Requires original Python PPTX engine and python-pptx"]
fn compare_seeded_real_pptx_editing() {
    let binary = env!("CARGO_BIN_EXE_pptx-engine");
    for fixture in [
        "picture",
        "nested_group",
        "chart",
        "multi_slide",
        "rotated_picture",
        "layout_id9",
        "no_layout",
    ] {
        let output = Command::new("python3")
            .arg("tests/stress-parity.py")
            .env("PYTHONPATH", "../src")
            .env("PPTX_RUST_BINARY", binary)
            .env("PPTX_STRESS_FIXTURE", fixture)
            .env("PPTX_STRESS_CASES", "25")
            .output()
            .expect("Python must be available");
        assert!(
            output.status.success(),
            "Fixture {fixture} stress parity failed:\n{}\n{}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
    }
}

#[test]
#[ignore = "Requires original Python PPTX engine and Python mimetypes"]
fn compare_image_media_formats_and_package_compression() {
    let binary = env!("CARGO_BIN_EXE_pptx-engine");
    let output = Command::new("python3")
        .arg("tests/media-parity.py")
        .env("PYTHONPATH", "../src")
        .env("PPTX_RUST_BINARY", binary)
        .output()
        .expect("Python must be available");
    assert!(
        output.status.success(),
        "Image MIME and ZIP parity failed:\n{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}
