use super::permission::assess_write_paths;
use crate::{
    application::workspace_context::resolve_path,
    core::models::{
        agent::AgentMode,
        effects::ResourceEffect,
        permission::PermissionRequest,
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        configuration::logger::logger,
        persistence::atomic::atomic_write_text,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use serde_json::{json, Value};
use std::{fs, sync::LazyLock};

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let path = call.args.get("path").and_then(Value::as_str).unwrap_or("");
    PermissionRequest {
        risk: assess_write_paths(&[path], &["Writes file content"]),
        operation: "create_file".into(),
        resources: vec![path.into()],
        parameters: call.args.clone(),
        ..Default::default()
    }
}

pub fn create_file(call: &ToolCall) -> Result<ToolResult, String> {
    let path_string = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .ok_or("path must be a string")?;
    let content = call
        .args
        .get("content")
        .and_then(Value::as_str)
        .ok_or("content must be a string")?;
    let path = resolve_path(path_string, None).map_err(|e| e.to_string())?;
    let write = || {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let existed = path.exists();
        atomic_write_text(&path, content)?;
        Ok::<bool, std::io::Error>(existed)
    };
    let result = match write() {
        Ok(existed) => {
            let action = if existed { "Overwritten" } else { "Created" };
            let lines = content.bytes().filter(|&b| b == b'\n').count()
                + usize::from(!content.is_empty() && !content.ends_with('\n'));
            logger.info(&format!(
                "create_file: {} {path_string} with {lines} lines",
                action.to_lowercase()
            ));
            ToolResult {
                name: "create_file".into(),
                status: "ok".into(),
                output: format!("✓ {action}: {path_string} ({lines} lines)"),
                model_output: Some(format!("{action} ({lines} lines)")),
                command: call.command.clone(),
                result_kind: "file_change".into(),
                data: json!({"path":path_string,"line_count":lines})
                    .as_object()
                    .unwrap()
                    .clone(),
                effects: vec![ResourceEffect {
                    kind: if existed { "modify" } else { "create" }.into(),
                    resource: path_string.into(),
                    metadata: json!({"resource_type":"filesystem"})
                        .as_object()
                        .unwrap()
                        .clone(),
                    ..Default::default()
                }],
                ..Default::default()
            }
        }
        Err(error) => {
            logger.warning(&format!("create_file failed for {path_string}: {error}"));
            ToolResult {
                name: "create_file".into(),
                status: "error".into(),
                output: format!("Write error: {error}"),
                exit_code: 1,
                command: call.command.clone(),
                ..Default::default()
            }
        }
    };
    super::terminal_file::note_completed_file(call, &result, &path);
    Ok(result)
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(ToolDescriptor{
    name:"create_file".into(),description:"Create a new file or fully overwrite an existing one".into(),
    input_schema:json!({"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},
        "required":["path","content"],"additionalProperties":false}).as_object().unwrap().clone(),
    policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Swarm].into_iter().collect(),scheduling:"serial".into(),
        stream_phase:"inline".into(),allowed_roles:["implement".into()].into_iter().collect(),streamed_write_capable:true,..Default::default()},
    category:"files".into(),result_kind:"file_change".into(),nonblank_arguments:vec!["path".into()],..Default::default()
},ToolHandler::sync(create_file),assess_permission)
});

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::workspace_context::use_working_dir;
    #[test]
    fn creation_and_overwrite_checkpoint_effects() {
        let dir = tempfile::tempdir().unwrap();
        use_working_dir(dir.path(), || {
            let call = ToolCall {
                tool_name: "create_file".into(),
                args: json!({"path":"sub/a","content":"one\ntwo"})
                    .as_object()
                    .unwrap()
                    .clone(),
                ..Default::default()
            };
            let initial = create_file(&call).unwrap();
            assert_eq!(initial.output, "✓ Created: sub/a (2 lines)");
            assert_eq!(initial.effects[0].kind, "create");
            let second = create_file(&call).unwrap();
            assert_eq!(second.effects[0].kind, "modify");
            assert_eq!(
                fs::read_to_string(dir.path().join("sub/a")).unwrap(),
                "one\ntwo"
            );
        });
    }
}
