//! Opt-in integration: cargo test --test python_parity -- --ignored --nocapture.
//! The test requires the original Python project and its dependencies and
//! intentionally checks exact JSON CLI parity, which may not yet be achieved.

use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

fn python(command: &Value) -> Result<Value, String> {
    let mut process = Command::new("python3")
        .arg("-m")
        .arg("necli.infrastructure.documents.docx.cli")
        .env("PYTHONPATH", "../src")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| format!("Cannot launch Python DOCX CLI: {error}"))?;

    let mut stdin = process.stdin.take().ok_or("Python CLI stdin unavailable")?;
    writeln!(stdin, "{command}").map_err(|error| error.to_string())?;
    drop(stdin);

    let result = process
        .wait_with_output()
        .map_err(|error| error.to_string())?;

    if !result.status.success() {
        return Err(format!(
            "Python CLI failed: {}",
            String::from_utf8_lossy(&result.stderr)
        ));
    }

    let text = String::from_utf8_lossy(&result.stdout);
    let line = text
        .lines()
        .find(|line| serde_json::from_str::<Value>(line).is_ok())
        .ok_or_else(|| format!("Python CLI produced no JSON: {text}"))?;
    serde_json::from_str(line).map_err(|error| error.to_string())
}

fn assert_parity(command: Value) {
    let expected = python(&command).unwrap();
    let actual = docx_engine_rs::handle(&command).unwrap().unwrap();
    assert_eq!(actual, expected, "DOCX CLI parity mismatch for: {command}");
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_table_generation() {
    for (rows, cols, heading) in [(2, 2, false), (3, 4, true), (1, 1, true)] {
        assert_parity(json!({
            "cmd":"table",
            "rows":rows,
            "cols":cols,
            "headerRow":heading
        }));
    }
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_caption_generation() {
    for number in [0, 1, 12] {
        assert_parity(json!({
            "cmd":"caption",
            "label":"Figure",
            "number":number,
            "text":"Visualization"
        }));
    }
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_word_art_generation() {
    assert_parity(json!({"cmd":"wordart","text":"Heading","wordArtId":"Sample"}));
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_text_box_generation() {
    assert_parity(json!({"cmd":"textbox"}));
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_table_of_contents() {
    assert_parity(json!({"cmd":"toc","entries":[
        {"level":1,"text":"Introduction","pageNo":"1"},
        {"level":2,"text":"Details","pageNo":"3"}
    ]}));
}

fn semantic(value: &mut Value) {
    match value {
        Value::Object(fields) => {
            // Raw XML can differ in relationship IDs or equivalent OOXML
            // property ordering. Compare the public semantic JSON bridge.
            for name in ["originalXml", "rawPPr", "rawRPr"] {
                fields.remove(name);
            }
            for nested in fields.values_mut() {
                semantic(nested);
            }
        }
        Value::Array(values) => {
            for nested in values {
                semantic(nested);
            }
        }
        _ => {}
    }
}

#[test]
#[ignore = "Requires the original Python engine; tests synthetic DOCX document parity"]
fn compare_document_save_parse_semantics() {
    use std::sync::atomic::{AtomicUsize, Ordering};

    static NEXT: AtomicUsize = AtomicUsize::new(0);

    let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/vFsAAAAASUVORK5CYII=";

    let scenarios = vec![
        (
            "paragraph",
            json!([{"kind":"generated","block":{
                "type":"paragraph",
                "format":{"align":"center","spaceAfter":240,"indentLeft":400},
                "runs":[
                    {"text":"Hello ","bold":true},
                    {"text":"world","italic":true,"color":"F00F00"},
                    {"text":"\tnew\nline","underline":true},
                    {"text":"link","link":{"href":"https://example.org"}}
                ]
            }}]),
            json!({}),
        ),
        (
            "notes",
            json!([{"kind":"generated","block":{
                "type":"paragraph",
                "runs":[
                    {"text":"1","noteRef":{"kind":"footnote","id":"1"}},
                    {"text":"commented","commentIds":["5"]}
                ]
            }}]),
            json!({
                "footnotes":[{"id":"1","text":"Some footnote"}],
                "comments":[{"id":"5","author":"Author","text":"Comment text"}]
            }),
        ),
        (
            "headers",
            json!([{"kind":"original","docxIndex":0}]),
            json!({
                "header":{"text":"Header"},
                "footer":{"text":"Page #","pageNumber":true},
                "watermark":"DRAFT",
                "titlePg":true,
                "pageColor":"F4F5F6"
            }),
        ),
        (
            "styles",
            json!([{"kind":"generated","block":{
                "type":"paragraph","styleId":"TestStyle",
                "runs":[{"text":"Style text"}]
            }}]),
            json!({
                "styleUpserts":[{
                    "styleId":"TestStyle","type":"paragraph",
                    "name":"Test style","rPr":{"bold":true,"color":"ABCDEF"}
                }],
                "themeColors":{"accent1":"00AA00"}
            }),
        ),
        (
            "image-chart",
            json!([
                {"kind":"image","image":{
                    "mime":"image/png","base64":png,
                    "widthPx":100,"heightPx":150,"wrap":"front"
                }},
                {"kind":"chart","chart":{
                    "kind":"bar",
                    "categories":["One","Two"],
                    "series":[{"name":"Sales","values":[5,8]}]
                }}
            ]),
            json!({}),
        ),
        (
            "numbering",
            json!([
                {"kind":"generated","block":{
                    "type":"heading","level":2,"runs":[{"text":"Title"}]
                }},
                {"kind":"generated","block":{
                    "type":"listItem",
                    "list":{"numId":"1","ilvl":0,"kind":"bullet"},
                    "runs":[{"text":"Entry"}]
                }}
            ]),
            json!({}),
        ),
    ];

    for (name, blocks, options) in scenarios {
        let directory = std::env::temp_dir().join(format!(
            "necli-docx-parity-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir_all(&directory).unwrap();
        let original = directory.join("original.docx");
        let python_result = directory.join("python.docx");
        let rust_result = directory.join("rust.docx");

        assert_eq!(
            python(&json!({"cmd":"new","out":original})).unwrap()["ok"],
            true
        );
        let template = json!({
            "cmd":"save",
            "path":original,
            "blocks":blocks,
            "options":options
        });

        let mut py_save = template.clone();
        py_save["out"] = json!(python_result);
        assert_eq!(python(&py_save).unwrap()["ok"], true, "{name}");

        let mut rs_save = template.clone();
        rs_save["out"] = json!(rust_result);
        assert_eq!(
            docx_engine_rs::handle(&rs_save).unwrap().unwrap()["ok"],
            true,
            "{name}"
        );

        let parse_py = json!({"cmd":"parse","path":python_result});
        let parse_rs = json!({"cmd":"parse","path":rust_result});

        let mut expected = python(&parse_py).unwrap();
        let mut actual = docx_engine_rs::handle(&parse_rs).unwrap().unwrap();
        semantic(&mut expected);
        semantic(&mut actual);
        assert_eq!(actual, expected, "Python/Rust document save parity: {name}");

        let mut cross_expected = python(&parse_rs).unwrap();
        let mut cross_actual = docx_engine_rs::handle(&parse_py).unwrap().unwrap();
        semantic(&mut cross_expected);
        semantic(&mut cross_actual);
        assert_eq!(
            cross_actual, cross_expected,
            "Cross-engine document parse parity: {name}"
        );

        std::fs::remove_dir_all(&directory).unwrap();
    }
}

#[test]
#[ignore = "Requires Python source tree for exact table model XML comparison"]
fn compare_table_model_xml_with_original_generator() {
    let models = vec![
        json!({"colWidthsPct":[30,70],"rows":[
            [
                {"text":"Hello","bold":true,"align":"center","fill":"FFEEDD"},
                {"paras":[{"runs":[
                    {"text":"italic","italic":true},
                    {"text":" huge","bold":true}
                ]}]}
            ],
            [{"colSpan":2,"text":"Merged","vAlign":"center"}]
        ]}),
        json!({"colWidthsPct":[35,65],"rows":[[
            {"text":"X","bold":true,"align":"center"},
            {"paras":[{"runs":[{
                "text":"Y","font":"Liberation Serif",
                "underline":true,"sizeHalfPoints":24
            }]}]}
        ]]}),
        json!({"colWidthsTwips":[2100,4100],"rows":[
            [{"text":"A","fill":"00AA00"},{"text":"B","vAlign":"center"}],
            [{"colSpan":2,"text":"Combined"}]
        ]}),
    ];

    let directory = std::env::temp_dir().join(format!(
        "necli-table-generator-parity-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&directory).unwrap();
    let original = directory.join("original.docx");
    let saved = directory.join("saved.docx");
    std::fs::write(&original, docx_engine_rs::blank_docx(None).unwrap()).unwrap();

    for (index, model) in models.iter().enumerate() {
        let mut process = Command::new("python3")
            .arg("-c")
            .arg("import sys,json; from necli.infrastructure.documents.docx.generate import generate_table_model_xml; print(generate_table_model_xml(json.load(sys.stdin)))")
            .env("PYTHONPATH","../src")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let mut stdin = process.stdin.take().unwrap();
        writeln!(stdin, "{model}").unwrap();
        drop(stdin);
        let result = process.wait_with_output().unwrap();
        assert!(
            result.status.success(),
            "Python table generator: {}",
            String::from_utf8_lossy(&result.stderr)
        );
        let expected = String::from_utf8(result.stdout).unwrap();
        let expected = expected.trim_end_matches('\n').trim_end_matches('\r');

        let value = docx_engine_rs::handle(&json!({
            "cmd":"save","path":original,"out":saved,
            "blocks":[{"kind":"generated","block":{
                "type":"table","table":model
            }}]
        }))
        .unwrap()
        .unwrap();

        assert_eq!(value["ok"], true);
        let archive = docx_engine_rs::DocxArchive::open(&std::fs::read(&saved).unwrap()).unwrap();
        let xml = archive.xml("word/document.xml").unwrap();
        let start = xml.find("<w:tbl>").unwrap();
        let end = xml[start..].find("</w:tbl>").unwrap() + start + "</w:tbl>".len();
        assert_eq!(
            &xml[start..end],
            expected,
            "table model {index} differs from original Python generator"
        );
    }

    std::fs::remove_dir_all(directory).unwrap();
}

#[test]
#[ignore = "Exact parity with the Python engine not yet verified"]
fn compare_empty_table_of_contents() {
    assert_parity(json!({"cmd":"toc","entries":[]}));
}

#[test]
#[ignore = "Compare Rust-native Office Math conversions with the Python CLI"]
fn compare_latex_math_corpus() {
    let data: Value = serde_json::from_str(include_str!("../src/math_data.json")).unwrap();
    let mut inputs = Vec::new();

    for symbol in data["LATEX_SYMBOLS"].as_object().unwrap().keys() {
        inputs.push(format!("\\{symbol}"));
    }
    for function in data["LATEX_FUNCTIONS"].as_array().unwrap() {
        inputs.push(format!("\\{}", function.as_str().unwrap()));
    }
    let complex = [
        "abc",
        "a+b",
        "a^2+b^2=c^2",
        "x_1^2",
        "\\frac{a}{b}",
        "\\dfrac{x+1}{x-2}",
        "\\sqrt{x}",
        "\\sqrt[3]{x}",
        "\\binom{n}{k}",
        "\\overline{x}",
        "\\underline{x}",
        "\\hat{x}",
        "\\vec{x}",
        "\\bar{x}",
        "\\not\\in",
        "\\lim_{x\\to0}",
        "\\sum_{i=1}^{n}{i}",
        "\\int_0^1{x}",
        "\\iiint_{a}^{b}{f(x)}",
        "\\left( x+y \\right)",
        "\\left\\langle x \\right\\rangle",
        "\\begin{matrix}1&2\\\\3&4\\end{matrix}",
        "\\begin{pmatrix}1&2\\\\3&4\\end{pmatrix}",
        "\\begin{bmatrix}1&2\\\\3&4\\end{bmatrix}",
        "\\begin{cases}x&x>0\\\\-x&x<0\\end{cases}",
        "\\substack{a\\\\b}",
        "\\overset{a}{b}",
        "\\underset{a}{b}",
        "\\mathbf{x}",
        "\\mathit{x}",
        "\\mathbb{R}",
        "\\mathcal{A}",
        "\\mathfrak{Z}",
        "\\mathsf{Word}",
        "\\mathtt{C1}",
        "\\text{hello world}",
        "\\mathrm{word}",
        "\\sin(x)",
        "\\cos(\\theta)",
        "\\sqrt{\\frac{1}{x}}",
        "\\underbrace{a+b}",
        "\\overbrace{a+b}",
    ];
    inputs.extend(complex.iter().map(|s| s.to_string()));

    let mut python = Command::new("python3")
        .arg("-m")
        .arg("necli.infrastructure.documents.docx.cli")
        .env("PYTHONPATH", "../src")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut stdin = python.stdin.take().unwrap();
    for latex in &inputs {
        writeln!(stdin, "{}", json!({"cmd":"latex2omml","latex":latex})).unwrap();
    }
    drop(stdin);
    let output = python.wait_with_output().unwrap();
    assert!(
        output.status.success(),
        "Python CLI: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let actual_python: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(actual_python.len(), inputs.len());

    for (i, (latex, expected)) in inputs.iter().zip(actual_python.iter()).enumerate() {
        let rust = docx_engine_rs::handle(&json!({"cmd":"latex2omml","latex":latex}));
        let rust = match rust {
            Ok(Some(value)) => value,
            Err(message) => json!({"error":message}),
            Ok(None) => json!(null),
        };
        assert_eq!(&rust, expected, "LaTeX parity case {i}: {latex}");
    }
}

#[test]
#[ignore = "Requires python-docx to generate external DOCX fixtures"]
fn compare_external_docx_fixture_corpus() {
    let directory = std::env::temp_dir().join(format!(
        "necli-rust-external-docx-parity-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&directory).unwrap();
    let script = r#"
import sys
from pathlib import Path
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION_START
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
base=Path(sys.argv[1])
for name in ['simple','formatted','tables','headers','sections','nested']:
    doc=Document()
    if name=='simple':
        doc.add_paragraph('Hello World!')
        doc.add_heading('Introduction',2)
        doc.add_paragraph('First item',style='List Bullet')
        doc.add_paragraph('Second item',style='List Number')
    if name=='formatted':
        para=doc.add_paragraph()
        bold=para.add_run('Bold run')
        bold.bold=True
        bold.font.name='Calibri'
        bold.font.color.rgb=RGBColor(171,205,239)
        bold.font.size=Pt(16)
        italic=para.add_run('Italic under')
        italic.italic=True
        italic.underline=True
        para.alignment=WD_ALIGN_PARAGRAPH.RIGHT
        para.paragraph_format.space_before=Pt(8)
        para.paragraph_format.keep_with_next=True
    if name=='tables':
        table=doc.add_table(rows=3,cols=3,style='Table Grid')
        for i,row in enumerate(table.rows):
            for j,cell in enumerate(row.cells):
                cell.text=f'R{i} C{j}'
        table.cell(0,0).merge(table.cell(0,1))
        table.cell(1,0).merge(table.cell(2,0))
        table.cell(2,2).vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
    if name=='headers':
        section=doc.sections[0]
        section.header.paragraphs[0].text='Header'
        section.footer.paragraphs[0].text='Footer'
        section.different_first_page_header_footer=True
        doc.add_paragraph('Body')
        doc.add_page_break()
    if name=='sections':
        doc.add_paragraph('Section One')
        section=doc.add_section(WD_SECTION_START.NEW_PAGE)
        section.left_margin=Inches(1.5)
        doc.add_paragraph('Section Two')
        doc.add_heading('Heading',2)
    if name=='nested':
        table=doc.add_table(rows=1,cols=2)
        table.cell(0,0).text='Outer'
        nested=table.cell(0,1).add_table(rows=1,cols=1)
        nested.cell(0,0).text='Inner'
    doc.save(base/(name+'.docx'))
"#;

    let generated = Command::new("python3")
        .arg("-c")
        .arg(script)
        .arg(&directory)
        .status()
        .unwrap();
    assert!(
        generated.success(),
        "python-docx could not generate test corpus"
    );
    for name in [
        "simple",
        "formatted",
        "tables",
        "headers",
        "sections",
        "nested",
    ] {
        let file = directory.join(format!("{name}.docx"));
        let command = json!({"cmd":"parse","path":file});
        let expected = python(&command).unwrap();
        let actual = docx_engine_rs::handle(&command).unwrap().unwrap();
        assert_eq!(actual, expected, "external DOCX parity failed: {name}");
    }
    std::fs::remove_dir_all(directory).unwrap();
}

#[test]
#[ignore = "Requires original Python DOCX engine"]
fn compare_standalone_inline_and_multiple_math_blocks() {
    let folder = std::env::temp_dir().join(format!("necli-math-in-docx-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let original = folder.join("original.docx");
    let saved = folder.join("math.docx");
    std::fs::write(&original, docx_engine_rs::blank_docx(None).unwrap()).unwrap();

    let math = "<m:oMath><m:r><m:t xml:space=\"preserve\">x</m:t></m:r></m:oMath>";
    let fixtures = [
        format!("<w:p>{math}</w:p>"),
        format!("<w:p><w:r><w:t>Before</w:t></w:r>{math}<w:r><w:t>After</w:t></w:r></w:p>"),
        format!("<w:p>{math}{math}</w:p>"),
        format!("<w:p><m:oMathPara>{math}</m:oMathPara></w:p>"),
    ];
    for fragment in fixtures {
        let response = docx_engine_rs::handle(&json!({
            "cmd":"save","path":original,"out":saved,
            "blocks":[{"kind":"xml","xml":fragment}]
        }))
        .unwrap()
        .unwrap();
        assert_eq!(response["ok"], true);
        let cmd = json!({"cmd":"parse","path":saved});
        let expected = python(&cmd).unwrap();
        let actual = docx_engine_rs::handle(&cmd).unwrap().unwrap();
        assert_eq!(actual, expected, "Inline/standalone math paragraph parity");
    }
    std::fs::remove_dir_all(folder).unwrap();
}

#[test]
#[ignore = "Compare paragraph line-spacing and character formatting with the original Python engine"]
fn compare_paragraph_formatting_corpus() {
    let directory =
        std::env::temp_dir().join(format!("necli-docx-format-parity-{}", std::process::id()));
    std::fs::create_dir_all(&directory).unwrap();
    let source = directory.join("original.docx");
    std::fs::write(&source, docx_engine_rs::blank_docx(None).unwrap()).unwrap();
    let formats = [
        json!({"lineSpacing":1.0}),
        json!({"lineSpacing":1.25,"bidi":false}),
        json!({"lineSpacing":1.5,"spaceBefore":100,"spaceAfter":0}),
        json!({"lineRawTwips":450,"lineRule":"auto"}),
        json!({"lineRawTwips":550,"lineRule":"exact","lineSpacing":2.0}),
        json!({"lineRawTwips":480,"lineRule":"atLeast"}),
        json!({"lineSpacing":1.4,"indentLeft":250,"align":"center"}),
        json!({"lineSpacing":2.0,"keepNext":true,"keepLines":true}),
    ];
    for (index, format) in formats.iter().enumerate() {
        let block = json!({"type":"paragraph","format":format,"runs":[
            {"text":"Привет","font":"Courier New","bold":true},
            {"text":" é","italic":true,"underline":false},
            {"text":"\t漢字","sizeHalfPoints":20,"color":"FF00AA"}
        ]});
        let blocks = json!([{"kind":"generated","block":block}]);
        let py_out = directory.join(format!("py-{index}.docx"));
        let rs_out = directory.join(format!("rs-{index}.docx"));
        let py_command = json!({
            "cmd":"save","path":source,"out":py_out,"blocks":blocks
        });
        let rs_command = json!({
            "cmd":"save","path":source,"out":rs_out,"blocks":blocks
        });
        assert_eq!(python(&py_command).unwrap()["ok"], true);
        assert_eq!(
            docx_engine_rs::handle(&rs_command).unwrap().unwrap()["ok"],
            true
        );
        let mut expected = python(&json!({"cmd":"parse","path":py_out})).unwrap();
        let mut actual = docx_engine_rs::handle(&json!({"cmd":"parse","path":rs_out}))
            .unwrap()
            .unwrap();
        semantic(&mut expected);
        semantic(&mut actual);
        assert_eq!(actual, expected, "formatting parity case {index}: {format}");
    }
    std::fs::remove_dir_all(directory).unwrap();
}
