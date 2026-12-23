use crate::core::{
    json_parser::{coerce_json_float, loads_strict},
    model_mapper::{value_text, truthy},
    models::{
        primitives::JsonMap,
        session::Message,
        tools::{ToolCall, ToolResult},
        usage::int_value,
    },
};
use serde_json::{json, Value};

pub fn serialize_tool_call(call: &ToolCall) -> JsonMap {
    json!({"id":call.id, "command":call.command, "tool_name":call.tool_name, "args":call.args})
        .as_object()
        .unwrap()
        .clone()
}
pub fn deserialize_tool_call(d: &JsonMap) -> ToolCall {
    let read = |key| d.get(key).and_then(Value::as_str).unwrap_or("").to_owned();
    ToolCall {
        id: read("id"),
        command: read("command"),
        tool_name: read("tool_name"),
        args: d
            .get("args")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default(),
    }
}
pub fn serialize_tool_result(result: &ToolResult) -> JsonMap {
    let mut output = result.to_dict();
    let full = json!(result);
    for key in [
        "model_output",
        "elapsed",
        "full_content",
        "fatal",
        "source_call_id",
        "result_kind",
        "data",
        "effects",
        "artifacts",
        "metrics",
    ] {
        output.insert(key.into(), full[key].clone());
    }
    if let Some(lines) = &result.line_starts {
        output.insert("line_starts".into(), json!(lines));
    }
    if let Some(changes) = &result.patch_changes {
        output.insert("patch_changes".into(), json!(changes));
    }
    if let Some(path) = &result.image_path {
        output.insert(
            "image_path".into(),
            path.to_string_lossy().into_owned().into(),
        );
    }
    if let Some(paths) = result.image_paths.as_ref().filter(|p| !p.is_empty()) {
        output.insert(
            "image_paths".into(),
            json!(paths
                .iter()
                .map(|p| p.to_string_lossy())
                .collect::<Vec<_>>()),
        );
    }
    output
}

pub fn deserialize_tool_result(d: &JsonMap) -> Result<ToolResult, String> {
    let d = if let Some(record) = d.get("execution_record").and_then(Value::as_object) {
        record
            .get("result")
            .and_then(Value::as_object)
            .ok_or("missing execution record result")?
    } else {
        d
    };
    let mut data = d.clone();
    data.entry("name").or_insert_with(|| "unknown".into());
    data.entry("status").or_insert_with(|| "ok".into());
    let exit_code = match d.get("exit_code").filter(|v| truthy(v)) {
        Some(v) => int_value(v).ok_or("invalid exit code")?,
        None => 0,
    };
    let elapsed = match d.get("elapsed").filter(|v| truthy(v)) {
        Some(v) => coerce_json_float(v).ok_or("invalid elapsed time")?,
        None => 0.,
    };
    data.insert("exit_code".into(), exit_code.into());
    data.insert("elapsed".into(), elapsed.into());
    for key in ["full_content", "fatal"] {
        data.insert(key.into(), d.get(key).is_some_and(truthy).into());
    }
    for key in ["image_path", "image_paths"] {
        if !d.get(key).is_some_and(truthy) {
            data.remove(key);
        }
    }
    if let Some(lines) = d.get("line_starts").filter(|v| !v.is_null()) {
        let lines = lines
            .as_array()
            .ok_or("invalid line starts")?
            .iter()
            .map(|v| int_value(v).ok_or("invalid line start"))
            .collect::<Result<Vec<_>, _>>()?;
        data.insert("line_starts".into(), json!(lines));
    }
    if let Some(changes) = d.get("patch_changes").and_then(Value::as_array) {
        data.insert(
            "patch_changes".into(),
            Value::Array(changes.iter().filter(|v| v.is_object()).cloned().collect()),
        );
    } else {
        data.remove("patch_changes");
    }
    serde_json::from_value(Value::Object(data)).map_err(|e| e.to_string())
}

fn native_call(call: &JsonMap, legacy: bool) -> Result<ToolCall, String> {
    let name = match call.get("name") {
        Some(v) if !legacy || truthy(v) => value_text(v),
        _ if legacy => "shell".into(),
        _ => return Err("missing native call name".into()),
    };
    let args = call
        .get("args")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let command = if name == "shell" {
        args.get("command")
            .filter(|v| truthy(v))
            .map(value_text)
            .unwrap_or_else(|| name.clone())
    } else {
        name.clone()
    };
    Ok(ToolCall {
        id: call
            .get("id")
            .filter(|v| truthy(v))
            .map(value_text)
            .unwrap_or_default(),
        command,
        tool_name: name,
        args,
    })
}

pub fn message_tool_calls(message: &Message) -> Result<Vec<ToolCall>, String> {
    let calls = message.tool_calls()?;
    if calls.is_empty() {
        return Ok(parse_tool_calls_json(&message.content()?));
    }
    calls.iter().map(|c| native_call(c, false)).collect()
}

pub fn parse_tool_calls_json(content: &str) -> Vec<ToolCall> {
    let Ok(Value::Array(data)) = loads_strict(content) else {
        return vec![];
    };
    data.iter()
        .filter_map(Value::as_object)
        .filter_map(|v| native_call(v, true).ok())
        .collect()
}

pub fn parse_tool_results(text: &str) -> Vec<ToolResult> {
    let mut segments: Vec<Vec<&str>> = vec![];
    for line in text.split('\n') {
        if segments.is_empty() || line.starts_with("$ ") {
            segments.push(vec![]);
        }
        segments.last_mut().unwrap().push(line);
    }
    segments
        .into_iter()
        .filter_map(|lines| {
            let segment = lines.join("\n");
            let segment = segment.trim();
            if segment.is_empty() {
                return None;
            }
            let (first, output) = segment.split_once('\n').unwrap_or((segment, ""));
            let mut command = first.strip_prefix("$ ").unwrap_or(first);
            let mut exit_code = 0;
            if let Some((prefix, suffix)) = command.rsplit_once(" [exit ") {
                if let Some(n) = suffix.strip_suffix(']').and_then(|s| int_value(&s.into())) {
                    exit_code = n;
                    command = prefix;
                }
            }
            let name = command
                .split_whitespace()
                .next()
                .filter(|name| {
                    matches!(
                        *name,
                        "shell"
                            | "read"
                            | "grep"
                            | "patch_file"
                            | "create_file"
                            | "docx"
                            | "pptx"
                            | "pdf"
                            | "poll"
                            | "skill"
                            | "subagent"
                            | "web_search"
                            | "web_fetch"
                            | "expand_tool_result"
                    )
                })
                .unwrap_or("shell");
            Some(ToolResult {
                name: name.into(),
                status: if exit_code == 0 { "ok" } else { "error" }.into(),
                output: output.trim_matches('\n').into(),
                command: command.into(),
                exit_code,
                ..Default::default()
            })
        })
        .collect()
}

pub fn pair_tool_results(
    pending_calls: &mut Vec<ToolCall>,
    results: Vec<ToolResult>,
) -> Vec<(ToolCall, ToolResult)> {
    results
        .into_iter()
        .map(|result| {
            let index = if !result.source_call_id.is_empty() {
                pending_calls
                    .iter()
                    .position(|c| c.id == result.source_call_id)
            } else {
                (!pending_calls.is_empty()).then_some(0)
            };
            let call = match index {
                Some(i) => pending_calls.remove(i),
                None => ToolCall {
                    id: result.source_call_id.clone(),
                    command: if result.command.is_empty() {
                        result.name.clone()
                    } else {
                        result.command.clone()
                    },
                    tool_name: result.name.clone(),
                    ..Default::default()
                },
            };
            (call, result)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn archived_execution_records_accept_compatible_elapsed_time_values() {
        for (elapsed, expected) in [(json!(" ١_٢.٥ "), 12.5), (json!(true), 1.0)] {
            let record = json!({"execution_record":{"result":{
                "elapsed": elapsed, "exit_code":" ０ ", "line_starts":["１", "٢_٠"]
            }}});
            let result = deserialize_tool_result(record.as_object().unwrap()).unwrap();
            assert_eq!(result.elapsed, expected);
            assert_eq!(result.exit_code, 0);
            assert_eq!(result.line_starts, Some(vec![1, 20]));
        }
    }
    #[test]
    fn textual_fallback_and_structured_roundtrip() {
        let mut result = parse_tool_results("$ read file\nok\n$ echo [exit 9]\nfailed");
        assert_eq!(result[0].name, "read");
        assert_eq!(result[1].name, "shell");
        assert_eq!(result[1].status, "error");
        assert_eq!(result[1].command, "echo");
        result[1].line_starts = Some(vec![]);
        result[1].full_content = true;
        result[1].image_path = Some("image.png".into());
        assert_eq!(
            deserialize_tool_result(&serialize_tool_result(&result[1])).unwrap(),
            result[1]
        );
    }
    #[test]
    fn match_by_identity_before_order() {
        let mut calls =
            parse_tool_calls_json(r#"[{"name":"read","id":"a"},{"name":"read","id":"b"}]"#);
        let pairs = pair_tool_results(
            &mut calls,
            vec![
                ToolResult {
                    source_call_id: "b".into(),
                    ..Default::default()
                },
                ToolResult::default(),
            ],
        );
        assert_eq!(pairs[0].0.id, "b");
        assert_eq!(pairs[1].0.id, "a");
        assert!(calls.is_empty());
    }
}
