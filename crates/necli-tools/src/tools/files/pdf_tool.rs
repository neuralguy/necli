use super::office_json::{effect, failure, file_path, resolved, result};
use crate::{
    application::workspace_context::{checked_path, resolve_path},
    core::models::{
        agent::AgentMode,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        documents::pdf::{
            self,
            create::{self, Item, Page},
            forms,
            pages::{self, Edit},
            render,
        },
        persistence::atomic::atomic_write_bytes,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{path::PathBuf, sync::LazyLock};

#[derive(Deserialize)]
struct Request {
    action: String,
    path: String,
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
    sheets: Vec<Page>,
    #[serde(default)]
    ops: Vec<Edit>,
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

impl Files {
    fn resolve(call: &ToolCall) -> Result<Self, String> {
        let mut args: Request =
            serde_json::from_value(Value::Object(call.args.clone())).map_err(|e| e.to_string())?;
        let path = expected(&args.path, ".pdf")?;
        let mut inputs = Vec::new();
        if args.action != "create" {
            inputs.push(path.clone());
        }
        for raw in &args.inputs {
            inputs.push(expected(raw, ".pdf")?);
        }
        let sheets = args.sheets.iter_mut().flat_map(|sheet| &mut sheet.items);
        let layers = args
            .ops
            .iter_mut()
            .filter_map(|op| match op {
                Edit::Overlay { items, .. } => Some(items),
                Edit::Rotate { .. } => None,
            })
            .flatten();
        for item in sheets.chain(layers) {
            if let Item::Image { path, .. } = item {
                *path = resolve_path(&path.to_string_lossy(), None).map_err(|e| e.to_string())?;
                if !inputs.contains(path) {
                    inputs.push(path.clone());
                }
            }
        }
        let out = match (args.action.as_str(), &args.out) {
            ("create" | "edit", None) => Some(path.clone()),
            ("export_json", None) => {
                Some(checked_path(&path.with_extension("json")).map_err(|e| e.to_string())?)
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
    let destination = out.as_deref().map(resolved).transpose()?;
    if let Some(dest) = destination.as_deref() {
        for (i, input) in inputs.iter().enumerate() {
            if !(action == "edit" && i == 0) && resolved(input)? == dest {
                return Err("Output must differ from the input files".into());
            }
        }
    }
    let mut summary = json!({"path":out});
    let bytes = if action == "render" {
        render::png(&path, args.page.unwrap_or(1), args.width.unwrap_or(1280))?
    } else if let Some(index) = args.image {
        render::image(&path, args.page.unwrap_or(1), index)?
    } else {
        match action {
            "inspect" | "extract" | "export_json" | "validate" => {
                let payload = if action == "validate" {
                    pages::validate(&mut pdf::open(&path)?)
                } else {
                    pages::inspect(&path, args.pages.as_deref(), action != "inspect")?
                };
                if action != "export_json" {
                    return Ok(result(call, &path, payload.to_string(), effects, None));
                }
                summary["pageCount"] = payload["pageCount"].clone();
                serde_json::to_vec_pretty(&payload).map_err(|e| e.to_string())?
            }
            "create" | "edit" | "merge" | "split" => {
                let mut doc = if action == "create" {
                    if args.sheets.is_empty() {
                        args.sheets.push(Page::default());
                    }
                    create::document(&args.sheets)?
                } else {
                    pdf::open(&path)?
                };
                if let Some(numbers) = &args.pages {
                    pages::retain(&mut doc, numbers)?;
                }
                if action == "merge" {
                    for input in inputs.iter().skip(1) {
                        pages::append(&mut doc, pdf::open(input)?)?;
                    }
                }
                if let Some(fields) = &args.fields {
                    forms::fill(&mut doc, fields)?;
                }
                pages::edit(&mut doc, &args.ops)?;
                let count = doc.page_iter().count();
                if count == 0 {
                    return Err("A PDF needs at least one page".into());
                }
                summary["pageCount"] = count.into();
                pages::save(doc, args.metadata.as_ref())?
            }
            _ => return Err(format!("Unsupported PDF action: {action}")),
        }
    };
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
            description: "Create, inspect, extract, edit, merge, split, render, validate or export PDF to JSON. Load pdf-mastery for syntax. Pages and images start at 1".into(),
            input_schema, model_input_schema: Some(model_input_schema),
            policy: ToolPolicy {
                allowed_modes: [AgentMode::Agent, AgentMode::Swarm].into_iter().collect(),
                scheduling: "serial".into(), stream_phase: "inline".into(),
                allowed_roles: ["implement".into()].into_iter().collect(),
                streamed_write_capable: true, ..Default::default()
            },
            category: "files".into(), result_kind: "office".into(),
            nonblank_arguments: vec!["path".into(), "out".into()], ..Default::default()
        },
        ToolHandler::plain(|call| execute(call).unwrap_or_else(|e| failure(call, "pdf", e))),
        permission,
    )
});
