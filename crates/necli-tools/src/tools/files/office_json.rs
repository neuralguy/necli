use crate::{
    application::workspace_context::{
        checked_path, get_working_dir, resolve_non_strict, resolve_path,
    },
    core::models::{
        effects::{ArtifactRef, ResourceEffect},
        permission::{PermissionRequest, RiskAssessment},
        primitives::JsonMap,
        tools::{ToolCall, ToolResult},
    },
    infrastructure::{
        configuration::paths::is_protected_path,
        documents::office_json::package_to_json,
        persistence::atomic::{atomic_write_bytes, atomic_write_json},
        tools::runtime::arg_validation::validate_json_value,
    },
};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
pub fn document_json_schema(format_name: &str, recipe: &JsonMap) -> JsonMap {
    let mut props = recipe.clone();
    props.insert("format".into(), json!({"const":format_name}));
    props.insert("parts".into(),json!({"type":"object","minProperties":1,"additionalProperties":{"anyOf":[{"type":"string"},{"type":"object","required":["base64"],"properties":{"base64":{"type":"string"}},"additionalProperties":false}]}}));
    let disabled = recipe
        .keys()
        .map(|k| (k.clone(), Value::Bool(false)))
        .collect::<JsonMap>();
    json!({"type":"object","additionalProperties":false,"properties":props,"if":{"anyOf":[{"required":["format"]},{"required":["parts"]}]},"then":{"required":["format","parts"],"properties":disabled}}).as_object().unwrap().clone()
}
pub(super) fn resolved(path: &Path) -> Result<PathBuf, String> {
    resolve_non_strict(path).map_err(|e| e.to_string())
}
pub fn load_document_json(
    source: &Path,
    destination: &Path,
    schema: &JsonMap,
) -> Result<JsonMap, String> {
    if resolved(source)? == resolved(destination)? {
        return Err("JSON input and document output must be different files".into());
    }
    let s = std::fs::read_to_string(source).map_err(|e| e.to_string())?;
    let data: Value = serde_json::from_str(s.strip_prefix('\u{feff}').unwrap_or(&s))
        .map_err(|e| format!("Invalid JSON in {}: {e}", source.display()))?;
    validate_json_value(&data, schema, "document JSON")?;
    data.as_object()
        .cloned()
        .ok_or_else(|| "document JSON must be an object".into())
}
pub use necli_documents::office_json::resolve_json_asset;
pub(super) fn effect(kind: &str, path: &str) -> ResourceEffect {
    ResourceEffect {
        kind: kind.into(),
        resource: path.into(),
        metadata: json!({"resource_type":"filesystem"})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    }
}
pub(super) fn result(
    call: &ToolCall,
    path: &Path,
    output: String,
    effects: Vec<ResourceEffect>,
    artifact: Option<&str>,
) -> ToolResult {
    let path = path.to_string_lossy().into_owned();
    ToolResult {
        name: call.tool_name.clone(),
        status: "ok".into(),
        output,
        command: call.command.clone(),
        result_kind: "office".into(),
        data: json!({"path":path}).as_object().unwrap().clone(),
        effects,
        artifacts: artifact
            .map(|kind| ArtifactRef {
                kind: kind.into(),
                path,
                ..Default::default()
            })
            .into_iter()
            .collect(),
        ..Default::default()
    }
}
pub(super) fn failure(call: &ToolCall, name: &str, error: String) -> ToolResult {
    crate::infrastructure::configuration::logger::logger
        .warning(&format!("{name} tool failed: {error}"));
    ToolResult {
        name: name.to_owned(),
        status: "error".into(),
        output: format!("{} error: {error}", name.to_uppercase()),
        exit_code: 1,
        command: call.command.clone(),
        result_kind: "office".into(),
        ..Default::default()
    }
}
fn publish_new(
    path: &Path,
    write: impl FnOnce(&mut std::fs::File) -> Result<(), String>,
) -> Result<(), String> {
    let dest = resolved(path)?;
    let dir = dest.parent().ok_or("missing output directory")?;
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let mut temp = tempfile::NamedTempFile::new_in(dir).map_err(|e| e.to_string())?;
    write(temp.as_file_mut())?;
    temp.as_file().sync_all().map_err(|e| e.to_string())?;
    temp.persist_noclobber(dest).map_err(|e| {
        if e.error.kind() == std::io::ErrorKind::AlreadyExists {
            format!("file already exists: {}", path.display())
        } else {
            e.error.to_string()
        }
    })?;
    Ok(())
}
pub(super) fn write(
    call: &ToolCall,
    path: &Path,
    data: &[u8],
    output: String,
    model_output: String,
    resource: &str,
) -> Result<ToolResult, String> {
    let existed = path.exists();
    let no_clobber = match call.tool_name.as_str() {
        "docx" => {
            call.args.get("action").is_some_and(|s| s == "create")
                && call.args.get("overwrite") != Some(&Value::Bool(true))
        }
        "pptx" => call.args.get("overwrite") == Some(&Value::Bool(false)),
        _ => false,
    };
    if no_clobber {
        publish_new(path, |file| {
            std::io::Write::write_all(file, data).map_err(|e| e.to_string())
        })?;
    } else {
        atomic_write_bytes(resolved(path)?, data).map_err(|e| e.to_string())?;
    }
    let mut written = result(
        call,
        path,
        output,
        vec![effect(if existed { "modify" } else { "create" }, resource)],
        Some("office"),
    );
    written.model_output = Some(model_output);
    Ok(written)
}
pub fn export_document_json(
    call: &ToolCall,
    source: &Path,
    data: &[u8],
) -> Result<ToolResult, String> {
    let out = checked_path(&source.with_extension("json")).map_err(|e| e.to_string())?;
    if resolved(&out)? == resolved(source)? {
        return Err("Document input and JSON output must be different files".into());
    }
    let existed = out.exists();
    if existed && call.args.get("overwrite") != Some(&Value::Bool(true)) {
        return Err(format!("file already exists: {}", out.display()));
    }
    let package = package_to_json(data, &call.tool_name)?;
    if call.args.get("overwrite") == Some(&Value::Bool(true)) {
        atomic_write_json(resolved(&out)?, &package).map_err(|e| e.to_string())?;
    } else {
        publish_new(&out, |file| {
            serde_json::to_writer_pretty(file, &package).map_err(|e| e.to_string())
        })?;
    }
    let mut exported = result(
        call,
        &out,
        format!("Exported {} to {}", source.display(), out.display()),
        vec![
            effect("read", &source.to_string_lossy()),
            effect(
                if existed { "modify" } else { "create" },
                &out.to_string_lossy(),
            ),
        ],
        Some("file"),
    );
    exported.model_output = Some(format!("Exported to {}", out.display()));
    Ok(exported)
}
pub(super) fn file_path(path: &str, suffix: &str, force: bool) -> Result<PathBuf, String> {
    let p = resolve_path(path, Some(&[suffix.into()])).map_err(|e| e.to_string())?;
    let ext = suffix.trim_start_matches('.');
    if (force || Path::new(path).extension().is_none())
        && !p.extension().is_some_and(|s| s.eq_ignore_ascii_case(ext))
    {
        return checked_path(&p.with_extension(ext)).map_err(|e| e.to_string());
    }
    Ok(p)
}
pub(super) fn json_path(path: &str) -> Result<PathBuf, String> {
    resolve_path(path, Some(&[".json".into()])).map_err(|e| e.to_string())
}
pub(super) fn assess(call: &ToolCall, name: &str) -> PermissionRequest {
    try_assess(call, name).unwrap_or_else(|error| {
        let action = call
            .args
            .get("action")
            .and_then(Value::as_str)
            .unwrap_or("");
        let raw = call.args.get("path").and_then(Value::as_str).unwrap_or("");
        PermissionRequest {
            operation: name.to_owned(),
            resources: vec![raw.to_owned()],
            risk: RiskAssessment {
                level: "destructive".into(),
                facts: vec![format!("{} action: {action}", name.to_uppercase()), error],
            },
            parameters: json!({"action":action}).as_object().unwrap().clone(),
            ..Default::default()
        }
    })
}
pub(super) fn try_assess(call: &ToolCall, name: &str) -> Result<PermissionRequest, String> {
    let args = &call.args;
    let action = args.get("action").and_then(Value::as_str).unwrap_or("");
    let docx = name == "docx";
    let suffix = if docx { ".docx" } else { ".pptx" };
    let raw = args.get("path").and_then(Value::as_str).unwrap_or("");
    let paths = || -> Result<Vec<PathBuf>, String> {
        let path = file_path(raw, suffix, docx)?;
        let mut paths = vec![path.clone()];
        if let Some(source) = args.get("jsonPath").and_then(Value::as_str) {
            let path = json_path(source)?;
            let full = resolved(&path)?;
            paths.push(path);
            if let Some(dir) = full.parent() {
                paths.push(dir.to_path_buf())
            }
        }
        if action == "export_json" {
            paths.push(checked_path(&path.with_extension("json")).map_err(|e| e.to_string())?)
        }
        if docx {
            let inserted = args
                .get("ops")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(|op| &op["blocks"]);
            for block in args
                .get("blocks")
                .into_iter()
                .chain(inserted)
                .filter_map(Value::as_array)
                .flatten()
            {
                if block["type"]
                    .as_str()
                    .is_some_and(|s| s.trim().eq_ignore_ascii_case("image"))
                {
                    if let Some(image) = block["path"].as_str() {
                        paths.push(resolve_path(image, None).map_err(|e| e.to_string())?);
                    }
                }
            }
        } else {
            for op in args
                .get("ops")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
            {
                if matches!(op["op"].as_str(), Some("add_picture" | "replace_picture")) {
                    if let Some(image) = op["image_path"].as_str() {
                        paths.push(resolve_path(image, None).map_err(|e| e.to_string())?)
                    }
                }
            }
            if let Some(out) = args.get("out").and_then(Value::as_str) {
                let ext = if action == "render" {
                    format!(
                        ".{}",
                        args.get("format").and_then(Value::as_str).unwrap_or("svg")
                    )
                } else {
                    suffix.into()
                };
                paths.push(file_path(out, &ext, false)?)
            }
        }
        Ok(paths)
    };
    let (paths, risk) = match paths() {
        Err(e) => return Err(e),
        Ok(paths) => {
            let mut risk = "read_only";
            if matches!(action, "create" | "edit" | "export_json")
                || (!docx && action == "render" && args.contains_key("out"))
            {
                let workspace = resolved(&get_working_dir()).ok();
                risk = if paths.iter().all(|p| {
                    resolved(p).ok().is_some_and(|r| {
                        workspace.as_ref().is_some_and(|w| r.starts_with(w))
                            && !is_protected_path(r)
                    })
                }) {
                    "tool"
                } else {
                    "destructive"
                };
            }
            (paths, risk)
        }
    };
    Ok(PermissionRequest {
        operation: name.into(),
        resources: paths
            .into_iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect(),
        risk: RiskAssessment {
            level: risk.into(),
            facts: vec![format!("{} action: {action}", name.to_uppercase())],
        },
        parameters: json!({"action":action}).as_object().unwrap().clone(),
        ..Default::default()
    })
}
