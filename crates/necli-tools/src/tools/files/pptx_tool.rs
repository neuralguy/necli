use crate::infrastructure::documents::pptx::{
    api::{Element, PptxDocument},
    models::TextBody,
};
use std::path::Path;
fn elements(items: &[Element]) -> Vec<(&Element, Option<&str>)> {
    fn walk<'a>(
        items: &'a [Element],
        parent: Option<&'a str>,
        out: &mut Vec<(&'a Element, Option<&'a str>)>,
    ) {
        for e in items {
            out.push((e, parent));
            walk(&e.children, Some(&e.id), out)
        }
    }
    let mut out = vec![];
    walk(items, None, &mut out);
    out
}
fn body_text(body: &TextBody, sep: &str) -> String {
    body.paragraphs
        .iter()
        .map(|p| p.runs.iter().map(|r| r.text.as_str()).collect::<String>())
        .collect::<Vec<_>>()
        .join(sep)
}
fn text(e: &Element) -> String {
    if let Some(body) = &e.text {
        return body_text(body, " / ");
    }
    e.rows
        .iter()
        .map(|row| {
            row.iter()
                .map(|cell| {
                    cell.get("text")
                        .and_then(|v| serde_json::from_value::<TextBody>(v.clone()).ok())
                        .map(|b| body_text(&b, " "))
                        .unwrap_or_default()
                })
                .collect::<Vec<_>>()
                .join(" | ")
        })
        .collect::<Vec<_>>()
        .join(" / ")
}
pub fn read_pptx_compact(path: &Path) -> Result<String, String> {
    let doc = PptxDocument::open_bytes(&std::fs::read(path).map_err(|e| e.to_string())?)?;
    let size = &doc.deck.size;
    let mut lines = vec![format!(
        "[PPTX slides: {}; size={}x{} EMU]",
        doc.deck.slides.len(),
        size.cx,
        size.cy
    )];
    for (index, slide) in doc.deck.slides.iter().enumerate() {
        let elements = elements(&slide.elements);
        let visibility = if slide.hidden { " (hidden)" } else { "" };
        let name = slide
            .name
            .as_ref()
            .filter(|s| !s.is_empty())
            .map(|n| format!(" | {}", n.split_whitespace().collect::<Vec<_>>().join(" ")))
            .unwrap_or_default();
        lines.push(format!(
            "slide {index}{visibility} | {} elements{name}",
            elements.len()
        ));
        for (e, parent_id) in elements {
            let parent = parent_id
                .map(|k| format!(" parent={k}"))
                .unwrap_or_default();
            let rect = &e.transform.offset;
            let mut s = text(e);
            if s.is_empty() {
                s = e.name.clone().unwrap_or_default()
            }
            let preview = s
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .chars()
                .take(280)
                .collect::<String>();
            lines.push(format!(
                "  {} {}{parent} @{},{} {}x{} | {preview}",
                e.id, e.r#type, rect.x, rect.y, rect.cx, rect.cy
            ))
        }
    }
    Ok(lines.join("\n"))
}
pub static MODEL_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"object","properties":{"action":{"type":"string","enum":["create","edit","inspect","render","validate","export_json"]},"path":{"type":"string"},"out":{"type":"string"},"jsonPath":{"type":"string"},"ops":{"type":"array","items":{"type":"object"}},"slide":{"type":"integer"},"size":{"type":"object"},"format":{"type":"string","enum":["svg","png","json","pdf"],"default":"svg"},"width":{"type":"integer","default":1280},"includeRaw":{"type":"boolean","default":false},"overwrite":{"type":"boolean"}},"required":["action","path"],"additionalProperties":false}"###).expect("static schema")
});
static INPUT_SCHEMA_SHELL: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"type":"object","properties":{"action":{"type":"string","enum":["create","edit","inspect","render","validate","export_json"]},"path":{"type":"string"},"out":{"type":"string"},"jsonPath":{"type":"string"},"ops":{"type":"array","items":null},"slide":{"type":"integer","minimum":0},"size":{"type":"object","required":["cx","cy"],"additionalProperties":false,"properties":{"cx":{"type":"integer","minimum":1},"cy":{"type":"integer","minimum":1}}},"format":{"type":"string","enum":["svg","png","json","pdf"],"default":"svg"},"width":{"type":"integer","default":1280,"minimum":1,"maximum":4096},"includeRaw":{"type":"boolean","default":false},"overwrite":{"type":"boolean"}},"required":["action","path"],"additionalProperties":false,"allOf":[{"if":{"properties":{"action":{"const":"edit"}}},"then":{"required":["ops"],"properties":{"ops":{"minItems":1}}}},{"if":{"properties":{"action":{"const":"render"},"format":{"enum":["svg","png","pdf"]}}},"then":{"required":["out"]}},{"if":{"required":["format"],"properties":{"action":{"const":"render"},"format":{"const":"pdf"}}},"then":{"properties":{"slide":false}}},{"if":{"properties":{"action":{"enum":["inspect","render","validate","export_json"]}}},"then":{"properties":{"ops":false}}},{"if":{"properties":{"action":{"enum":["create","inspect","validate","export_json"]}}},"then":{"properties":{"out":false}}},{"if":{"required":["jsonPath"]},"then":{"properties":{"action":{"const":"create"},"ops":false,"size":false}}}]}"###).expect("static schema")
});
static RECIPE_SHELL: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"ops":{"type":"array","items":null},"size":{"type":"object","required":["cx","cy"],"additionalProperties":false,"properties":{"cx":{"type":"integer","minimum":1},"cy":{"type":"integer","minimum":1}}}}"###).expect("static schema")
});
use super::office_json::{
    assess, document_json_schema, effect, export_document_json, failure, file_path, json_path,
    load_document_json, result, write,
};
use crate::{
    core::models::{
        agent::AgentMode,
        permission::PermissionRequest,
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        documents::office_json::package_from_json,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use std::sync::LazyLock;
/// Fallible access assessment for callers which propagate sandbox denials.
pub fn try_assess_permission(call: &ToolCall) -> Result<PermissionRequest, String> {
    super::office_json::try_assess(call, NAME)
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    assess(call, NAME)
}
pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(
        ToolDescriptor {
            name: NAME.into(),
            description: DESCRIPTION.into(),
            model_input_schema: Some(MODEL_SCHEMA.as_object().unwrap().clone()),
            input_schema: INPUT_SCHEMA.as_object().unwrap().clone(),
            policy: ToolPolicy {
                allowed_modes: [AgentMode::Agent, AgentMode::Swarm].into_iter().collect(),
                scheduling: "serial".into(),
                stream_phase: "inline".into(),
                allowed_roles: ["implement".into()].into_iter().collect(),
                streamed_write_capable: true,
                ..Default::default()
            },
            category: "files".into(),
            result_kind: "office".into(),
            nonblank_arguments: NONBLANK.iter().copied().map(String::from).collect(),
            ..Default::default()
        },
        ToolHandler::plain(pptx),
        assess_permission,
    )
});
pub fn pptx(call: &ToolCall) -> ToolResult {
    execute(call).unwrap_or_else(|e| failure(call, NAME, e))
}
use crate::{
    core::model_mapper::json_dumps,
    infrastructure::documents::pptx::{
        archive::{resolve_target, PackageArchive},
        notes::read_notes,
        operation_schema::OPERATION_SCHEMA,
        parser::parse_deck,
        pdf::export_pdf,
    },
};
use serde_json::{json, Value};
const NAME: &str = "pptx";
const DESCRIPTION:&str="Create, edit, inspect, render, validate, or export PPTX to JSON. Load the pptx-mastery skill for syntax and examples";
const NONBLANK: &[&str] = &["path", "out", "jsonPath"];
pub static INPUT_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    let mut s = INPUT_SCHEMA_SHELL.clone();
    s["properties"]["ops"]["items"] = OPERATION_SCHEMA.clone();
    s
});
pub static JSON_RECIPE: LazyLock<Value> = LazyLock::new(|| {
    let mut s = RECIPE_SHELL.clone();
    s["ops"]["items"] = OPERATION_SCHEMA.clone();
    s
});
pub fn inspection(doc: &PptxDocument, index: Option<usize>, raw: bool) -> Result<Value, String> {
    let mut payload = json!({"slideCount":doc.deck.slides.len(),"slideSizeEmu":doc.deck.size});
    let Some(index) = index else {
        payload["layouts"] = json!(doc.archive.slide_layouts()?);
        return Ok(payload);
    };
    let slide = doc.slide(index)?;
    let rels = doc.archive.read_rels(&slide.path)?;
    let mut out = vec![];
    for (e, parent_id) in elements(&slide.elements) {
        let mut item = json!({"id":e.id,"type":e.r#type,"name":e.name,"parentId":parent_id,"transform":e.transform,"fill":e.fill,"stroke":e.stroke});
        if let Some(text) = &e.text {
            item["text"] = json!(text)
        }
        match e.r#type.as_str() {
            "table" => {
                item["table"] =
                    json!({"col_widths":e.col_widths,"row_heights":e.row_heights,"rows":e.rows})
            }
            "picture" => {
                item["picture"] =
                    json!({"media_ref":e.media_ref,"src_rect":e.src_rect,"opacity":e.opacity})
            }
            "chart" => item["chart"] = json!(e.chart),
            "connector" => {
                let mut con = json!({"geometry":e.preset_geometry});
                for (k, v) in &e.connections {
                    con[k] = json!(v)
                }
                item["connector"] = con;
            }
            _ => {
                if let Some(shape) = &e.preset_geometry {
                    item["shape"] = json!(shape)
                }
            }
        }
        if let Some(alt) = &e.descr {
            item["altText"] = json!(alt)
        }
        if let Some(link) = e.hyperlink_r_id.as_ref().and_then(|k| rels.get(k)) {
            if link.external() {
                item["hyperlink"] = json!({"url":link.target})
            } else if link.r#type.ends_with("/slide") {
                let path = resolve_target(&slide.path, &link.target);
                item["hyperlink"] =
                    json!({"target_slide":doc.deck.slides.iter().position(|s|s.path==path)});
            }
        }
        if raw {
            item["originalXml"] = json!(e.anchor.original_xml)
        }
        out.push(item);
    }
    payload["slide"] = json!({"index":index,"hidden":slide.hidden,"background":slide.background,"elements":out,"name":slide.name,"transition":slide.transition,"layout":doc.archive.related_part(&slide.path,"slideLayout")?,"speakerNotes":read_notes(&doc.archive,&slide.path)?});
    Ok(payload)
}
fn expected(raw: &str, suffix: &str) -> Result<std::path::PathBuf, String> {
    let p = file_path(raw, suffix, false)?;
    if !p
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case(suffix.trim_start_matches('.')))
    {
        return Err(format!("Expected a {suffix} path: {raw}"));
    }
    Ok(p)
}
fn execute(call: &ToolCall) -> Result<ToolResult, String> {
    let mut args = Value::Object(call.args.clone());
    let action = args["action"].as_str().ok_or("missing action")?.to_owned();
    let mut path = expected(args["path"].as_str().ok_or("missing path")?, ".pptx")?;
    let mut source = None;
    let mut doc = if action == "create" {
        if let Some(raw) = args["jsonPath"].as_str() {
            source = Some(json_path(raw)?);
            args = Value::Object(load_document_json(
                source.as_deref().unwrap(),
                &path,
                &document_json_schema(NAME, JSON_RECIPE.as_object().unwrap()),
            )?);
            if let Some(parts) = args["parts"].as_object() {
                let data = package_from_json(parts)?;
                let d = PptxDocument::open_bytes(&data)?;
                return write(
                    call,
                    &path,
                    &data,
                    json_dumps(
                        &json!({"path":path,"slideCount":d.deck.slides.len(),"operations":[]}),
                        false,
                    ),
                    json!({"slideCount":d.deck.slides.len()}).to_string(),
                    &path.to_string_lossy(),
                );
            }
        }
        PptxDocument::create_blank(
            args["size"]["cx"].as_i64().unwrap_or(12_192_000),
            args["size"]["cy"].as_i64().unwrap_or(6_858_000),
        )?
    } else {
        let data = std::fs::read(&path).map_err(|e| e.to_string())?;
        if action == "validate" {
            let arc = PackageArchive::open(&data)?;
            let missing = arc.missing_parts()?;
            let count = if missing.is_empty() {
                parse_deck(&arc)?.slides.len()
            } else if !missing.iter().any(|k| {
                matches!(
                    k.as_str(),
                    "ppt/presentation.xml" | "ppt/_rels/presentation.xml.rels"
                )
            }) {
                arc.read_presentation()?.1.len()
            } else {
                0
            };
            let errors = arc.invalid_theme_styles()?;
            let mut payload = json!({"ok":missing.is_empty()&&errors.is_empty(),"missingParts":missing,"slideCount":count});
            if !errors.is_empty() {
                payload["themeErrors"] = json!(errors);
            }
            return Ok(result(
                call,
                &path,
                json_dumps(&payload, false),
                vec![effect("read", &path.to_string_lossy())],
                None,
            ));
        }
        if action == "render" && args["format"] == "pdf" {
            let out = expected(args["out"].as_str().ok_or("missing out")?, ".pdf")?;
            if super::office_json::resolved(&out)? == super::office_json::resolved(&path)? {
                return Err("PDF output must not resolve to the source presentation".into());
            }
            return write(
                call,
                &out,
                &export_pdf(&data)?,
                format!("Exported presentation to {}", out.display()),
                "Exported".into(),
                &out.to_string_lossy(),
            );
        }
        let doc = PptxDocument::open_bytes(&data)?;
        if action == "export_json" {
            return export_document_json(call, &path, &data);
        }
        doc
    };
    if matches!(action.as_str(), "create" | "edit") {
        let ops = args["ops"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default();
        let mut operations = crate::infrastructure::documents::pptx::operations::apply_operations(
            &mut doc,
            ops,
            false,
            source.as_deref(),
        )?;
        for op in &mut operations {
            if let Some(obj) = op.as_object_mut() {
                obj.remove("path");
            }
        }
        if let Some(out) = args["out"].as_str() {
            path = expected(out, ".pptx")?;
        }
        let output = json_dumps(
            &json!({"path":path,"slideCount":doc.deck.slides.len(),"operations":operations}),
            false,
        );
        let mut compact = json!({"slideCount":doc.deck.slides.len()});
        if source.is_none() {
            for (entry, op) in operations.iter_mut().zip(ops) {
                entry.as_object_mut().unwrap().retain(|key, value| {
                    let input = if key == "children" {
                        "element_ids"
                    } else {
                        key.as_str()
                    };
                    key != "index" && op.get(input) != Some(value)
                });
            }
            for (index, entry) in operations.iter().enumerate() {
                if entry != &json!({}) {
                    compact["operations"][index.to_string()] = entry.clone();
                }
            }
        } else {
            compact["operations"] = Value::Array(operations);
        }
        return write(
            call,
            &path,
            &doc.archive.to_bytes()?,
            output,
            compact.to_string(),
            &path.to_string_lossy(),
        );
    }
    if action == "render" {
        use crate::infrastructure::documents::pptx::render::{
            build_render_slide, render_png, render_svg,
        };
        let slide = args["slide"].as_u64().unwrap_or(0) as usize;
        let width = args["width"].as_i64().unwrap_or(1280);
        let format = args["format"].as_str().unwrap_or("png");
        let mut model_output = None;
        let data = match format {
            "json" => {
                let mut tree = build_render_slide(&doc, slide, width)?;
                let data = json_dumps(&tree, false).into_bytes();
                if args["out"].is_null() {
                    if args["slide"] == tree["slide_index"] {
                        tree.as_object_mut().unwrap().remove("slide_index");
                    }
                    if args["width"] == tree["size"]["width"] {
                        tree["size"].as_object_mut().unwrap().remove("width");
                    }
                    model_output = Some(tree.to_string());
                }
                data
            }
            "svg" => render_svg(&doc, slide, width)?.into_bytes(),
            "png" => render_png(&doc, slide, width)?,
            _ => return Err(format!("unsupported render format: {format}")),
        };
        if let Some(raw) = args["out"].as_str() {
            let out = expected(raw, &format!(".{format}"))?;
            if super::office_json::resolved(&out)? == super::office_json::resolved(&path)? {
                return Err("render output must not resolve to the source presentation".into());
            }
            return write(
                call,
                &out,
                &data,
                format!("Rendered slide {slide} to {}", out.display()),
                "Rendered".into(),
                &out.to_string_lossy(),
            );
        }
        if format != "json" {
            return Err("render requires out for non-JSON formats".into());
        }
        let mut rendered = result(
            call,
            &path,
            String::from_utf8(data).map_err(|e| e.to_string())?,
            vec![effect("read", &path.to_string_lossy())],
            None,
        );
        rendered.model_output = model_output;
        return Ok(rendered);
    }
    if action != "inspect" {
        return Err(format!("unsupported render format: {}", args["format"]));
    }
    let mut payload = inspection(
        &doc,
        args["slide"].as_u64().map(|n| n as usize),
        args["includeRaw"] == true,
    )?;
    let mut inspected = result(
        call,
        &path,
        json_dumps(&payload, false),
        vec![effect("read", &path.to_string_lossy())],
        None,
    );
    if let Some(slide) = payload["slide"].as_object_mut() {
        slide.remove("index");
        inspected.model_output = Some(payload.to_string());
    }
    Ok(inspected)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compact_native_pptx() {
        let mut doc = PptxDocument::create_blank(12192000, 6858000).unwrap();
        let path = "ppt/slides/slide1.xml";
        let shapes = r#"<p:grpSp><p:nvGrpSpPr><p:cNvPr id="2" name="Group"/></p:nvGrpSpPr><p:sp><p:nvSpPr><p:cNvPr id="3"/><p:cNvSpPr txBox="1"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="650000" y="500000"/><a:ext cx="10000000" cy="1000000"/></a:xfrm></p:spPr><p:txBody><a:p><a:r><a:t>Quarterly results</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp><p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="4"/></p:nvGraphicFramePr><p:xfrm><a:off x="650000" y="650000"/><a:ext cx="5600000" cy="1200000"/></p:xfrm><a:graphic><a:graphicData><a:tbl><a:tr><a:tc><a:txBody><a:p><a:r><a:t>Metric</a:t></a:r></a:p></a:txBody></a:tc><a:tc><a:txBody><a:p><a:r><a:t>Value</a:t></a:r></a:p></a:txBody></a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>"#;
        let xml = doc
            .archive
            .read_text(path)
            .unwrap()
            .unwrap()
            .replace("</p:spTree>", &format!("{shapes}</p:spTree>"))
            .replace("<p:sld ", "<p:sld show=\"false\" ")
            .replace("<p:cSld>", "<p:cSld name=\"Report\">");
        doc.archive.write_text(path, xml);
        assert!(doc.archive.missing_parts().unwrap().is_empty());
        assert!(doc.archive.invalid_theme_styles().unwrap().is_empty());
        let file = tempfile::NamedTempFile::new().unwrap();
        std::fs::write(file.path(), doc.archive.to_bytes().unwrap()).unwrap();
        assert_eq!(read_pptx_compact(file.path()).unwrap(),"[PPTX slides: 1; size=12192000x6858000 EMU]\nslide 0 (hidden) | 3 elements | Report\n  2 group @0,0 0x0 | Group\n  3 text parent=2 @650000,500000 10000000x1000000 | Quarterly results\n  4 table @650000,650000 5600000x1200000 | Metric | Value");
    }
}
