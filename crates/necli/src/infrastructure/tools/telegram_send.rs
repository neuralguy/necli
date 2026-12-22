use crate::{
    application::workspace_context::{checked_path, expand_user, get_working_dir},
    core::{
        model_mapper::string_repr,
        models::{
            agent::AgentMode,
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
        },
        ports::interaction::FileDeliveryPort,
    },
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
use serde_json::{json, Value};
use std::sync::Arc;

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let resources = call
        .args
        .get("files")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|file| file.get("path").and_then(Value::as_str))
        .map(str::to_owned)
        .collect();
    PermissionRequest {
        risk: RiskAssessment {
            level: "tool".into(),
            facts: vec!["Uploads local files to the authorized Telegram chat".into()],
        },
        operation: call.tool_name.clone(),
        resources,
        ..Default::default()
    }
}

pub fn create_telegram_send_tool(delivery: Arc<dyn FileDeliveryPort>) -> RegisteredTool {
    let available = delivery.clone();
    let handler = ToolHandler::Async(Arc::new(move |call, _| {
        let delivery = delivery.clone();
        Box::pin(async move { execute(delivery.as_ref(), call).await })
    }));
    let mut tool=RegisteredTool::new(ToolDescriptor{
        name:"telegram_send".into(),
        description:"Send local files to the current authorized Telegram chat. Use when the user asks for a file or photo to be delivered. Put consecutive photos in the same call to send them as albums. Reports the outcome for each file".into(),
        input_schema:json!({"type":"object","properties":{
            "rich_text":{"type":"string","maxLength":4000,"description":"Optional report text for the first successful upload, with files embedded after the text when Rich Messages are available"},
            "files":{"type":"array","minItems":1,"items":{"type":"object","properties":{
                "path":{"type":"string","minLength":1,"description":"Absolute path or path relative to the working directory"},
                "as":{"type":"string","enum":["document","photo"],"default":"document","description":"Use photo for an inline image or document to preserve the original file"}
            },"required":["path"],"additionalProperties":false}}
        },"required":["files"],"additionalProperties":false}).as_object().unwrap().clone(),
        policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Planning,AgentMode::Swarm].into_iter().collect(),
            scheduling:"serial".into(),stream_phase:"after_stream".into(),always_enabled:true,..Default::default()},
        category:"integration".into(),..Default::default()
    },handler,assess_permission);
    tool.permission_required = false;
    tool.available = Some(Arc::new(move || available.can_send_files()));
    tool
}

async fn execute(delivery: &dyn FileDeliveryPort, call: ToolCall) -> Result<ToolResult, String> {
    let files = call
        .args
        .get("files")
        .and_then(Value::as_array)
        .ok_or("files must be an array")?;
    let mut rich_text = call
        .args
        .get("rich_text")
        .and_then(Value::as_str)
        .unwrap_or("");
    let mut outcomes = vec![String::new(); files.len()];
    let mut receipts = vec![String::new(); files.len()];
    let mut failed = false;
    let photo = |item: &Value| item.get("as").and_then(Value::as_str) == Some("photo");
    let mut cursor = 0;
    while cursor < files.len() {
        let start = cursor;
        let as_photo = photo(&files[start]);
        cursor += 1;
        while cursor < files.len() && photo(&files[cursor]) == as_photo {
            cursor += 1;
        }
        let mut ready = Vec::new();
        for (i, file) in files[start..cursor].iter().enumerate() {
            let index = start + i;
            let raw = file
                .get("path")
                .and_then(Value::as_str)
                .ok_or("file path must be a string")?;
            let result = (|| {
                let path = expand_user(raw);
                let path = if path.is_absolute() {
                    path
                } else {
                    get_working_dir().join(path)
                };
                let path = checked_path(&path).map_err(|e| e.to_string())?;
                if !path.metadata().map_err(|e| e.to_string())?.is_file() {
                    return Err("Not a regular file".into());
                }
                Ok::<_, String>(path)
            })();
            match result {
                Ok(path) => ready.push((index, raw, path)),
                Err(error) => {
                    outcomes[index] = format!("Failed {}: {error}", string_repr(raw));
                    receipts[index] = format!("{}: Failed: {error}", index + 1);
                    failed = true;
                }
            }
        }
        let batch_size = if as_photo { 10 } else { 1 };
        for batch in ready.chunks(batch_size) {
            let paths = batch.iter().map(|(_, _, path)| path.clone()).collect();
            match delivery.send_files(paths, as_photo, rich_text).await {
                Ok(ids) => {
                    rich_text = "";
                    if ids.len() != batch.len() {
                        return Err(
                            "Telegram delivery returned the wrong number of message IDs".into()
                        );
                    }
                    for ((i, raw, _), id) in batch.iter().zip(ids) {
                        outcomes[*i] = format!("Sent {} (message ID: {id})", string_repr(raw));
                        receipts[*i] = format!("{}: Sent (message ID: {id})", i + 1);
                    }
                }
                Err(error) => {
                    for (i, raw, _) in batch {
                        outcomes[*i] = format!("Failed {}: {error}", string_repr(raw));
                        receipts[*i] = format!("{}: Failed: {error}", i + 1);
                    }
                    failed = true;
                }
            }
        }
    }
    Ok(ToolResult {
        name: call.tool_name,
        status: if failed { "error" } else { "ok" }.into(),
        output: outcomes.join("\n"),
        model_output: Some(receipts.join("\n")),
        exit_code: i64::from(failed),
        command: call.command,
        ..Default::default()
    })
}
