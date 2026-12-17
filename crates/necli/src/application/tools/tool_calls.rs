use crate::core::{
    model_mapper::json_dumps,
    models::{primitives::JsonMap, tools::ToolCall},
};
use serde_json::Value;

pub fn tool_call_identity(call: &ToolCall) -> (String, String) {
    (
        call.tool_name.clone(),
        json_dumps(&Value::Object(call.args.clone()), true),
    )
}

pub fn native_tool_calls_to_calls(native_calls: &[JsonMap]) -> Result<Vec<ToolCall>, String> {
    native_calls
        .iter()
        .map(|provider_call| {
            let name = provider_call
                .get("name")
                .and_then(Value::as_str)
                .ok_or("missing tool name")?;
            let args = provider_call
                .get("args")
                .and_then(Value::as_object)
                .ok_or("missing tool arguments")?;
            let command = if name == "shell" {
                args.get("command")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
            } else {
                name
            };
            Ok(ToolCall {
                command: command.to_owned(),
                tool_name: name.to_owned(),
                args: args.clone(),
                id: provider_call
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_owned(),
            })
        })
        .collect()
}
