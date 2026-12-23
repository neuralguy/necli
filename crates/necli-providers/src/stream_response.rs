use crate::core::{model_mapper::truthy, models::primitives::JsonMap};
use serde_json::{json, Value};
use std::collections::BTreeMap;

fn append_text(current: &mut Value, piece: &str) {
    match current {
        Value::String(text) => text.push_str(piece),
        _ => *current = Value::String(piece.to_owned()),
    }
}

fn index(v: &Value) -> i64 {
    crate::core::models::usage::int_value(v).unwrap_or_default()
}

fn objects(v: &Value) -> impl Iterator<Item = &Value> {
    v.as_array().into_iter().flatten().filter(|v| v.is_object())
}

fn copy_extra(target: &mut Value, source: &Value, skip: &[&str]) {
    if let Some(fields) = source.as_object() {
        for (k, v) in fields {
            if !skip.contains(&k.as_str()) && !v.is_null() {
                target[k] = v.clone();
            }
        }
    }
}

/// A stream can switch between plain text deltas and structured content.
/// Once a part has arrived, later text must not replace the preceding parts.
fn append_content(current: &mut Value, piece: &Value) {
    match piece {
        Value::Null => return,
        Value::Array(values) if values.is_empty() => return,
        Value::String(text) => {
            if let Value::Array(parts) = current {
                if !text.is_empty() {
                    parts.push(json!({"type": "text", "text": text}));
                }
            } else {
                append_text(current, text);
            }
            return;
        }
        _ => {}
    }
    let mut parts = match current.take() {
        Value::Array(parts) => parts,
        previous if truthy(&previous) => vec![json!({"type":"text","text":previous})],
        _ => Vec::new(),
    };
    if let Value::Array(more) = piece {
        parts.extend_from_slice(more);
    } else {
        parts.push(piece.clone());
    }
    *current = Value::Array(parts);
}

#[derive(Default)]
struct FunctionDelta {
    id: Option<Value>,
    kind: Option<Value>,
    name: String,
    arguments: String,
}

impl FunctionDelta {
    fn push(&mut self, field: &Value) {
        if truthy(&field["id"]) {
            self.id = Some(field["id"].clone());
        }
        if truthy(&field["type"]) {
            self.kind = Some(field["type"].clone());
        }
        let function = &field["function"];
        if let Some(name) = function["name"].as_str() {
            self.name.push_str(name);
        }
        if let Some(arguments) = function["arguments"].as_str() {
            self.arguments.push_str(arguments);
        }
    }

    fn finish(self) -> Value {
        let mut fields = JsonMap::new();
        if let Some(id) = self.id {
            fields.insert("id".into(), id);
        }
        fields.insert(
            "type".into(),
            self.kind.unwrap_or_else(|| "function".into()),
        );
        let mut function = JsonMap::new();
        function.insert("name".into(), self.name.into());
        function.insert("arguments".into(), self.arguments.into());
        fields.insert("function".into(), function.into());
        Value::Object(fields)
    }
}

/// The wire format permits arbitrary extension fields. Keep them separate from
/// the buffers that are appended to on every delta.
struct ChatChoice {
    fields: Value,
    tools: BTreeMap<i64, FunctionDelta>,
}

impl ChatChoice {
    fn new(index: i64) -> Self {
        Self {
            fields: json!({
                "index": index,
                "message": {"role":"assistant", "content":""},
                "finish_reason": null,
            }),
            tools: BTreeMap::new(),
        }
    }

    fn push(&mut self, raw: &Value) {
        let message = &mut self.fields["message"];
        let delta = &raw["delta"];
        if delta.is_object() {
            if truthy(&delta["role"]) {
                message["role"] = delta["role"].clone();
            }
            append_content(&mut message["content"], &delta["content"]);
            for key in ["reasoning_content", "reasoning", "refusal"] {
                if let Some(text) = delta[key].as_str().filter(|s| !s.is_empty()) {
                    append_text(&mut message[key], text);
                }
            }
            for tool in objects(&delta["tool_calls"]) {
                self.tools
                    .entry(index(&tool["index"]))
                    .or_default()
                    .push(tool);
            }
            copy_extra(
                message,
                delta,
                &[
                    "role",
                    "content",
                    "reasoning_content",
                    "reasoning",
                    "refusal",
                    "tool_calls",
                ],
            );
        }
        // Some compatible servers include snapshots. A malformed scalar here
        // must never replace the object indexed by the next delta.
        if raw["message"].is_object() {
            *message = raw["message"].clone();
        }
        copy_extra(&mut self.fields, raw, &["index", "delta", "message"]);
    }

    fn finish(mut self) -> Value {
        if !self.tools.is_empty() {
            self.fields["message"]["tool_calls"] = Value::Array(
                self.tools
                    .into_values()
                    .map(FunctionDelta::finish)
                    .collect(),
            );
        }
        self.fields
    }
}

/// Collapse OpenAI-compatible chat-completion events into a non-streaming response.
pub fn finalize_openai_chat_stream(events: &[Value]) -> Value {
    let mut top = json!({});
    let mut choices = BTreeMap::new();
    let mut usage = None;
    for event in events.iter().filter(|v| v.is_object()) {
        if event["error"].is_object() || event["error"].is_string() {
            return json!({"error":event["error"]});
        }
        copy_extra(&mut top, event, &["choices", "usage", "error"]);
        if event["usage"].is_object() {
            usage = Some(&event["usage"]);
        }
        for raw in objects(&event["choices"]) {
            let index = index(&raw["index"]);
            choices
                .entry(index)
                .or_insert_with(|| ChatChoice::new(index))
                .push(raw);
        }
    }
    if top["object"] == "chat.completion.chunk" {
        top["object"] = "chat.completion".into();
    }
    top["choices"] = Value::Array(choices.into_values().map(ChatChoice::finish).collect());
    if let Some(usage) = usage {
        top["usage"] = usage.clone();
    }
    top
}

/// Collapse Anthropic Messages SSE events into one final message object.
pub fn finalize_anthropic_stream(events: &[Value]) -> Value {
    let mut message = json!({"type":"message","role":"assistant","content":[]});
    let mut blocks = BTreeMap::<i64, Value>::new();
    let mut json_inputs = BTreeMap::<i64, String>::new();
    let mut usage = JsonMap::new();
    for event in events.iter().filter(|v| v.is_object()) {
        let i = index(&event["index"]);
        match event["type"].as_str().unwrap_or("") {
            "error" => return json!({"type":"error","error":event["error"]}),
            "message_start" => {
                let started = &event["message"];
                if let Some(fields) = started.as_object() {
                    message.as_object_mut().unwrap().extend(fields.clone());
                    message["content"] = json!([]);
                    if let Some(u) = started["usage"].as_object() {
                        usage.extend(u.clone());
                    }
                } else if !truthy(started) {
                    message["content"] = json!([]);
                }
            }
            "content_block_start" => {
                let mut block = event["content_block"].clone();
                if !truthy(&block) {
                    block = json!({});
                }
                if block.is_object() {
                    if block["type"] == "tool_use" {
                        json_inputs.insert(i, block["input"].as_str().unwrap_or("").into());
                    }
                    blocks.insert(i, block);
                }
            }
            "content_block_delta" => {
                let delta = &event["delta"];
                if truthy(delta) && !delta.is_object() {
                    continue;
                }
                let block = blocks.entry(i).or_insert_with(|| json!({}));
                match delta["type"].as_str().unwrap_or("") {
                    event @ ("text_delta" | "thinking_delta" | "signature_delta") => {
                        let kind = event.trim_end_matches("_delta");
                        if kind != "signature" && !truthy(&block["type"]) {
                            block["type"] = kind.into();
                        }
                        append_text(&mut block[kind], delta[kind].as_str().unwrap_or_default());
                    }
                    "input_json_delta" => json_inputs
                        .entry(i)
                        .or_default()
                        .push_str(delta["partial_json"].as_str().unwrap_or("")),
                    _ => copy_extra(block, delta, &["type"]),
                }
            }
            "message_delta" => {
                copy_extra(&mut message, &event["delta"], &[]);
                if let Some(u) = event["usage"].as_object() {
                    usage.extend(u.clone());
                }
            }
            _ => {}
        }
    }
    for (i, raw) in json_inputs {
        let block = blocks
            .entry(i)
            .or_insert_with(|| json!({"type":"tool_use"}));
        if !raw.is_empty() {
            block["input"] = serde_json::from_str(&raw).unwrap_or_else(|_| Value::String(raw));
        } else if block.get("input").is_none() {
            block["input"] = json!({});
        }
    }
    if !blocks.is_empty() {
        message["content"] = Value::Array(blocks.into_values().collect());
    }
    if !usage.is_empty() {
        message["usage"] = Value::Object(usage);
    }
    message
}
