use super::office_json::{
    effect, failure, file_path, load_document_json, resolve_json_asset, resolved, result,
};
use crate::{
    application::workspace_context::{checked_path, resolve_path},
    core::models::{
        agent::AgentMode,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        configuration::paths::is_protected_path,
        documents::pdf::{self, create, forms, pages, preview, render},
        persistence::atomic::atomic_write_bytes,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    sync::LazyLock,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Request {
    action: String,
    path: Option<String>,
    json_path: Option<String>,
    mode: Option<String>,
    region: Option<preview::Region>,
    columns: Option<u32>,
    query: Option<String>,
    order: Option<String>,
    ocr: Option<String>,
    attachment: Option<String>,
    #[serde(default)]
    details: bool,
    #[serde(default)]
    strict: bool,
    #[serde(default)]
    flatten: bool,
    #[serde(default)]
    include_hidden: bool,
    out: Option<String>,
    #[serde(default)]
    overwrite: bool,
    pages: Option<Vec<u32>>,
    page: Option<u32>,
    width: Option<u32>,
    image: Option<usize>,
    metadata: Option<Value>,
    fields: Option<serde_json::Map<String, Value>>,
    #[serde(default)]
    inputs: Vec<String>,
    #[serde(default)]
    ops: Vec<Value>,
    #[serde(flatten)]
    recipe: serde_json::Map<String, Value>,
}

struct Files {
    args: Request,
    path: PathBuf,
    inputs: Vec<PathBuf>,
    out: Option<PathBuf>,
}

fn expected(raw: &str, suffix: &str) -> Result<PathBuf, String> {
    let path = file_path(raw, suffix, false)?;
    if !path
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case(&suffix[1..]))
    {
        return Err(format!("Expected a {suffix} path: {raw}"));
    }
    Ok(path)
}

fn check_file(path: &Path) -> Result<(), String> {
    if is_protected_path(&resolved(path)?) {
        return Err(format!("Protected path: {}", path.display()));
    }
    Ok(())
}
fn assets(
    v: &mut Value,
    source: Option<&Path>,
    inputs: &mut Vec<PathBuf>,
    depth: usize,
) -> Result<(), String> {
    if depth > 40 {
        return Err("PDF recipe nesting limit exceeded".into());
    }
    match v {
        Value::Array(a) => {
            for item in a {
                assets(item, source, inputs, depth + 1)?
            }
        }
        Value::Object(d) => {
            for (k, value) in d {
                if let ("path" | "fontPath", Some(raw)) = (k.as_str(), value.as_str()) {
                    let p = if let Some(source) = source {
                        resolve_json_asset(raw, source)?
                    } else {
                        resolve_path(raw, None).map_err(|e| e.to_string())?
                    };
                    check_file(&p)?;
                    *value = p.to_string_lossy().into_owned().into();
                    if !inputs.contains(&p) {
                        inputs.push(p)
                    }
                } else if value.is_object() || value.is_array() {
                    assets(value, source, inputs, depth + 1)?
                }
            }
        }
        _ => {}
    }
    Ok(())
}
impl Files {
    fn resolve(call: &ToolCall) -> Result<Self, String> {
        let mut args: Request =
            serde_json::from_value(Value::Object(call.args.clone())).map_err(|e| e.to_string())?;
        let path = if let Some(raw) = &args.path {
            expected(raw, ".pdf")?
        } else {
            PathBuf::new()
        };
        let mut inputs = Vec::new();
        if !matches!(args.action.as_str(), "measure" | "create") {
            inputs.push(path.clone())
        }
        for raw in &args.inputs {
            inputs.push(expected(raw, ".pdf")?)
        }
        let source = args
            .json_path
            .as_deref()
            .map(|s| expected(s, ".json"))
            .transpose()?;
        if let Some(src) = &source {
            check_file(src)?;
            if std::fs::metadata(src).map_err(|e| e.to_string())?.len() > 360_000_000 {
                return Err("PDF JSON exceeds 360 MB".into());
            }
            args.recipe = load_document_json(src, &path, &super::pdf_schema::RECIPE)?;
            inputs.push(src.clone());
        }
        for item in args.recipe.values_mut().chain(&mut args.ops) {
            assets(item, source.as_deref(), &mut inputs, 0)?;
        }
        let out = match (args.action.as_str(), &args.out) {
            ("create" | "edit", None) => Some(path.clone()),
            ("export_json", None) => {
                Some(checked_path(&path.with_extension("json")).map_err(|e| e.to_string())?)
            }
            ("extract", Some(raw)) if args.attachment.is_some() => {
                Some(resolve_path(raw, None).map_err(|e| e.to_string())?)
            }
            (action, Some(raw)) => {
                let suffix = match action {
                    "render" | "extract" => ".png",
                    "export_json" => ".json",
                    _ => ".pdf",
                };
                Some(expected(raw, suffix)?)
            }
            _ => None,
        };
        if let Some(dest) = &out {
            check_file(dest)?;
        }
        Ok(Self {
            args,
            path,
            inputs,
            out,
        })
    }
}

fn permission(call: &ToolCall) -> PermissionRequest {
    let action = call
        .args
        .get("action")
        .and_then(Value::as_str)
        .unwrap_or_default();
    let fact = format!("PDF action: {action}");
    let (resources, risk) = match Files::resolve(call) {
        Ok(files) => {
            let mut resources: Vec<_> = files
                .inputs
                .iter()
                .map(|p| p.to_string_lossy().into_owned())
                .collect();
            let risk = if let Some(out) = files.out {
                let output = out.to_string_lossy().into_owned();
                if !resources.contains(&output) {
                    resources.push(output);
                }
                let paths: Vec<_> = resources.iter().map(String::as_str).collect();
                super::permission::assess_write_paths(&paths, &[&fact])
            } else {
                RiskAssessment {
                    level: "read_only".into(),
                    facts: vec![fact],
                }
            };
            (resources, risk)
        }
        Err(error) => (
            vec![call
                .args
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .into()],
            RiskAssessment {
                level: "destructive".into(),
                facts: vec![fact, error],
            },
        ),
    };
    PermissionRequest {
        operation: "pdf".into(),
        resources,
        risk,
        parameters: json!({"action":action}).as_object().unwrap().clone(),
        ..Default::default()
    }
}

fn execute(call: &ToolCall) -> Result<ToolResult, String> {
    let Files {
        mut args,
        path,
        inputs,
        out,
    } = Files::resolve(call)?;
    let mut effects: Vec<_> = inputs
        .iter()
        .map(|p| effect("read", &p.to_string_lossy()))
        .collect();
    let action = args.action.as_str();
    if action == "measure" {
        let payload = pdf::measure(&args.recipe["textBox"])?;
        return Ok(ToolResult {
            name: "pdf".into(),
            status: "ok".into(),
            output: payload.to_string(),
            command: call.command.clone(),
            result_kind: "office".into(),
            effects,
            ..Default::default()
        });
    }
    let raster = args
        .ops
        .iter()
        .any(|op| matches!(op["op"].as_str(), Some("redact" | "sanitize")));
    if raster && args.metadata.is_some() {
        return Err("Do not add metadata during rasterization".into());
    }
    let destination = out.as_deref().map(resolved).transpose()?;
    if let Some(dest) = destination.as_deref() {
        for (i, input) in inputs.iter().enumerate() {
            if !(action == "edit" && !raster && i == 0) && resolved(input)? == dest {
                return Err("Output must differ from the input files".into());
            }
        }
    }
    let (bytes, mut summary) = match action {
        "render" => {
            let single = [args.page.unwrap_or(1)];
            let numbers = args.pages.as_deref().unwrap_or(&single);
            preview::render(
                &path,
                numbers,
                args.width.unwrap_or(1280),
                args.columns.unwrap_or(2),
                args.region,
            )?
        }
        "extract" if args.image.is_some() => (
            render::image(&path, args.page.unwrap(), args.image.unwrap())?,
            json!({}),
        ),
        "extract" if args.attachment.is_some() => (
            pdf::extract_attachment(&pdf::open(&path)?, args.attachment.as_deref().unwrap())?,
            json!({}),
        ),
        "export_json" if args.mode.as_deref() == Some("archive") => {
            let (bytes, count) = pdf::archive(&path)?;
            (bytes, json!({"pageCount":count}))
        }
        "inspect" | "extract" | "export_json" | "validate" | "search" => {
            let payload = if action == "validate" {
                pages::preflight(&path)?
            } else {
                pages::inspect(
                    &path,
                    args.pages.as_deref(),
                    &render::Options {
                        text: action != "inspect",
                        details: args.details,
                        strict: args.strict,
                        hidden: args.include_hidden,
                        ocr: args.ocr.as_deref(),
                        query: args.query.as_deref(),
                        matches_only: action == "search",
                        physical: args.order.as_deref() == Some("physical"),
                    },
                )?
            };
            if action != "export_json" {
                return Ok(result(call, &path, payload.to_string(), effects, None));
            }
            (
                serde_json::to_vec_pretty(&payload).map_err(|e| e.to_string())?,
                json!({"pageCount":payload["pageCount"]}),
            )
        }
        "create" => {
            if let Some(data) = args.recipe.get("base64").and_then(Value::as_str) {
                pdf::restore(data)?
            } else {
                if let Some(meta) = args.metadata {
                    args.recipe.insert("metadata".into(), meta);
                }
                create::document(&Value::Object(args.recipe))?
            }
        }
        "edit" | "merge" | "split" => {
            let mut doc = pdf::open(&path)?;
            pages::writable(&doc)?;
            let mut warnings = Vec::new();
            if let Some(fields) = &args.fields {
                forms::fill(&mut doc, fields)?
            }
            if args.flatten {
                forms::flatten(&mut doc)?
            }
            if let Some(numbers) = &args.pages {
                pages::retain(&mut doc, numbers, &mut warnings)?
            }
            if action == "merge" {
                let others = inputs.iter().skip(1).map(|p| {
                    let mut other = pdf::open(p)?;
                    if args.flatten {
                        pages::writable(&other)?;
                        forms::flatten(&mut other)?
                    }
                    Ok(other)
                });
                pages::insert(&mut doc, others, None, &mut warnings)?;
            }
            pages::edit(&mut doc, &args.ops, args.flatten, &mut warnings)?;
            let count = doc.page_iter().count();
            if count == 0 {
                return Err("A PDF needs at least one page".into());
            }
            (
                pages::save(doc, args.metadata.as_ref())?,
                json!({"pageCount":count,"warnings":warnings}),
            )
        }
        _ => return Err(format!("Unsupported PDF action: {action}")),
    };
    summary["path"] = json!(out);
    let (out, dest) = out.zip(destination).ok_or("Missing output path")?;
    let kind = if args.overwrite {
        let kind = if dest.exists() { "modify" } else { "create" };
        atomic_write_bytes(dest, &bytes).map_err(|e| e.to_string())?;
        kind
    } else {
        let dir = dest.parent().ok_or("Missing output directory")?;
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        let mut temp = tempfile::NamedTempFile::new_in(dir).map_err(|e| e.to_string())?;
        std::io::Write::write_all(&mut temp, &bytes).map_err(|e| e.to_string())?;
        temp.as_file().sync_all().map_err(|e| e.to_string())?;
        temp.persist_noclobber(dest).map_err(|e| {
            if e.error.kind() == std::io::ErrorKind::AlreadyExists {
                format!("file already exists: {}", out.display())
            } else {
                e.to_string()
            }
        })?;
        "create"
    };
    effects.push(effect(kind, &out.to_string_lossy()));
    Ok(result(
        call,
        &out,
        summary.to_string(),
        effects,
        Some("file"),
    ))
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    let (input_schema, model_input_schema) = super::pdf_schema::schemas();
    RegisteredTool::new(
        ToolDescriptor {
            name: "pdf".into(),
            description: "Create, measure, inspect, search, extract, edit, merge, split, render, validate or export PDF. Load pdf-mastery for syntax. Page, image and annotation numbers start at 1".into(),
            input_schema, model_input_schema: Some(model_input_schema),
            policy: ToolPolicy {
                allowed_modes: [AgentMode::Agent, AgentMode::Swarm].into_iter().collect(),
                scheduling: "serial".into(), stream_phase: "inline".into(),
                allowed_roles: ["implement".into()].into_iter().collect(),
                streamed_write_capable: true, ..Default::default()
            },
            category: "files".into(), result_kind: "office".into(),
            nonblank_arguments: vec!["path".into(), "out".into(), "jsonPath".into()], ..Default::default()
        },
        ToolHandler::plain(|call| execute(call).unwrap_or_else(|e| failure(call, "pdf", e))),
        permission,
    )
});
