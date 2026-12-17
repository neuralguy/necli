use super::primitives::{JsonMap, JsonValue as Value};
use crate::json_parser::{decode_error_text, loads_lenient};
use crate::model_mapper::{string_repr, truthy};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use std::fmt;
use std::ops::{Add, Deref, DerefMut};

/// Common provider payload. The concrete wrapper supplies its role, kind and defaults.
#[derive(Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct BaseMessage {
    pub role: String,
    pub content: Value,
    pub additional_kwargs: JsonMap,
    pub response_metadata: JsonMap,
    pub tool_call_id: String,
    pub name: String,
    pub tool_calls: Vec<JsonMap>,
    pub usage_metadata: JsonMap,
    pub tool_call_chunks: Vec<JsonMap>,
}

impl BaseMessage {
    pub fn new(content: impl Into<Value>) -> Self {
        Self {
            role: String::new(),
            content: content.into(),
            additional_kwargs: JsonMap::new(),
            response_metadata: JsonMap::new(),
            tool_call_id: String::new(),
            name: String::new(),
            tool_calls: vec![],
            usage_metadata: JsonMap::new(),
            tool_call_chunks: vec![],
        }
    }
    pub fn with_metadata(mut self, additional_kwargs: JsonMap, response_metadata: JsonMap) -> Self {
        self.additional_kwargs = additional_kwargs;
        self.response_metadata = response_metadata;
        self
    }
    fn fmt_kind(&self, kind: &str, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let raw = self.content.as_str().unwrap_or("<complex>");
        let mut content: String = raw.chars().take(80).collect();
        if raw.len() > content.len() {
            content.push_str("...");
        }
        write!(f, "{}({})", kind, string_repr(&content))
    }
}
impl Default for BaseMessage {
    fn default() -> Self {
        Self::new("")
    }
}
impl fmt::Debug for BaseMessage {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let kind = match self.role.as_str() {
            "system" => "SystemMessage",
            "user" => "HumanMessage",
            "assistant" => "AIMessage",
            "tool" => "ToolMessage",
            _ => "BaseMessage",
        };
        self.fmt_kind(kind, f)
    }
}

macro_rules! message_type {
    ($name:ident, $role:literal, $tool:literal) => {
        #[derive(Clone, PartialEq, Serialize, Deserialize)]
        #[serde(transparent)]
        pub struct $name(pub BaseMessage);
        impl $name {
            pub const ROLE: &'static str = $role;
            pub fn new(content: impl Into<Value>) -> Self {
                let mut value = BaseMessage::new(content);
                value.role = Self::ROLE.into();
                value.name = $tool.into();
                Self(value)
            }
        }
        impl Default for $name {
            fn default() -> Self {
                Self::new("")
            }
        }
        impl Deref for $name {
            type Target = BaseMessage;
            fn deref(&self) -> &BaseMessage {
                &self.0
            }
        }
        impl DerefMut for $name {
            fn deref_mut(&mut self) -> &mut BaseMessage {
                &mut self.0
            }
        }
        impl From<$name> for BaseMessage {
            fn from(message: $name) -> Self {
                message.0
            }
        }
        impl fmt::Debug for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                self.0.fmt_kind(stringify!($name), f)
            }
        }
    };
}

message_type!(SystemMessage, "system", "");
message_type!(HumanMessage, "user", "");
message_type!(ToolMessage, "tool", "tool");
message_type!(AIMessage, "assistant", "");
message_type!(AIMessageChunk, "assistant", "");

impl ToolMessage {
    pub fn with_call(
        content: impl Into<Value>,
        tool_call_id: impl Into<String>,
        name: impl Into<String>,
    ) -> Self {
        let mut msg = Self::new(content);
        msg.tool_call_id = tool_call_id.into();
        let name = name.into();
        if !name.is_empty() {
            msg.name = name;
        }
        msg
    }
}
impl AIMessage {
    pub fn with_calls(
        content: impl Into<Value>,
        tool_calls: Vec<JsonMap>,
        usage_metadata: JsonMap,
    ) -> Self {
        let mut msg = Self::new(content);
        msg.tool_calls = tool_calls;
        msg.usage_metadata = usage_metadata;
        msg
    }
}
impl From<AIMessageChunk> for AIMessage {
    fn from(chunk: AIMessageChunk) -> Self {
        Self(chunk.0)
    }
}

impl AIMessageChunk {
    /// Return `None` when the other value is not a chunk.
    pub fn try_add(&self, other: &dyn std::any::Any) -> Option<Self> {
        other.downcast_ref::<Self>().map(|chunk| self + chunk)
    }
}

fn append_delta(buffer: &mut Value, delta: &Value) {
    let text = delta.as_str().unwrap_or_default();
    if let Value::String(current) = buffer {
        current.push_str(text);
    } else {
        *buffer = text.into();
    }
}

impl AIMessageChunk {
    /// A stream folds thousands of owned chunks into one message. Keep the
    /// existing text buffers instead of formatting the entire prefix each time.
    fn merge(mut self, next: &Self) -> Self {
        let message = &mut self.0;
        // Chunk addition always produces an assistant message, even when the
        // incoming raw wrappers carried another role or tool identity.
        if message.role != Self::ROLE {
            message.role = Self::ROLE.into();
        }
        message.name.clear();
        message.tool_call_id.clear();
        append_delta(&mut message.content, &next.content);
        for (key, value) in &next.additional_kwargs {
            if key == "reasoning_content" {
                let current = message.additional_kwargs.entry(key).or_insert(Value::Null);
                append_delta(current, value);
            } else {
                message.additional_kwargs.insert(key.clone(), value.clone());
            }
        }
        message
            .response_metadata
            .extend(next.response_metadata.clone());
        if !next.usage_metadata.is_empty() {
            message.usage_metadata.clone_from(&next.usage_metadata);
        }
        if !message.tool_call_chunks.is_empty() || !next.tool_call_chunks.is_empty() {
            message.tool_call_chunks =
                _merge_tool_call_chunks(&message.tool_call_chunks, &next.tool_call_chunks);
            let calls = _tc_chunks_to_tool_calls(&message.tool_call_chunks);
            if !calls.is_empty() {
                message.tool_calls = calls;
                return self;
            }
        }
        if !next.tool_calls.is_empty() {
            message.tool_calls.clone_from(&next.tool_calls);
        }
        self
    }
}

impl Add<&AIMessageChunk> for &AIMessageChunk {
    type Output = AIMessageChunk;
    fn add(self, other: &AIMessageChunk) -> AIMessageChunk {
        self.clone().merge(other)
    }
}
impl Add for AIMessageChunk {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        self.merge(&other)
    }
}

/// Fill identifiers only once and concatenate string argument pieces by first-seen index.
pub fn _merge_tool_call_chunks(a: &[JsonMap], b: &[JsonMap]) -> Vec<JsonMap> {
    let mut by_index: IndexMap<Value, JsonMap> = IndexMap::new();
    for chunk in a.iter().chain(b) {
        let index = chunk.get("index").cloned().unwrap_or_else(|| 0.into());
        let slot = by_index.entry(index.clone()).or_insert_with(|| {
            JsonMap::from_iter([
                ("index".into(), index),
                ("id".into(), Value::Null),
                ("name".into(), Value::Null),
                ("args".into(), "".into()),
            ])
        });
        for key in ["id", "name"] {
            if let Some(value) = chunk.get(key).filter(|v| truthy(v)) {
                if !truthy(&slot[key]) {
                    slot.insert(key.into(), value.clone());
                }
            }
        }
        if let Some(piece) = chunk
            .get("args")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            if let Some(Value::String(args)) = slot.get_mut("args") {
                args.push_str(piece);
            }
        }
    }
    by_index.into_values().collect()
}

pub fn _tc_chunks_to_tool_calls(chunks: &[JsonMap]) -> Vec<JsonMap> {
    chunks
        .iter()
        .map(|chunk| {
            let args = match chunk.get("args") {
                Some(Value::String(raw)) if !raw.trim().is_empty() => match loads_lenient(raw) {
                    Ok(value) => value,
                    Err(error) => Value::Object(JsonMap::from_iter([
                        ("_invalid_json".into(), true.into()),
                        ("_raw_args".into(), raw.clone().into()),
                        ("_parse_error".into(), decode_error_text(raw, &error).into()),
                    ])),
                },
                Some(obj @ Value::Object(_)) => obj.clone(),
                _ => Value::Object(JsonMap::new()),
            };
            let field = |key: &str| {
                chunk
                    .get(key)
                    .filter(|v| truthy(v))
                    .cloned()
                    .unwrap_or_else(|| "".into())
            };
            JsonMap::from_iter([
                ("id".into(), field("id")),
                ("name".into(), field("name")),
                ("args".into(), args),
                ("type".into(), "tool_call".into()),
            ])
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn obj(value: Value) -> JsonMap {
        value.as_object().unwrap().clone()
    }
    #[test]
    fn chunks_keep_first_ids_first_index_order_and_last_usage() {
        let mut first = AIMessageChunk::new("one");
        first.additional_kwargs = obj(json!({"reasoning_content":"a","k":1}));
        first.usage_metadata = obj(json!({"input":4}));
        first.tool_call_chunks = vec![
            obj(json!({"index":2,"name":"x","id":"a","args":"{\"v\":"})),
            obj(json!({"index":0,"args":null})),
        ];
        let mut next = AIMessageChunk::new("two");
        next.additional_kwargs = obj(json!({"reasoning_content":"b","k":2}));
        next.tool_call_chunks = vec![
            obj(json!({"index":2,"id":"b","args":"1}"})),
            obj(json!({"name":"y","args":" "} )),
        ];
        let merged = &first + &next;
        assert_eq!(merged.content, "onetwo");
        assert_eq!(
            merged.additional_kwargs,
            obj(json!({"reasoning_content":"ab","k":2}))
        );
        assert_eq!(
            merged.tool_calls[0],
            obj(json!({"id":"a","name":"x","args":{"v":1},"type":"tool_call"}))
        );
        assert_eq!(merged.tool_calls[1]["name"], "y");
        assert_eq!(merged.usage_metadata, first.usage_metadata);
        assert_eq!(first.tool_call_chunks[0]["args"], "{\"v\":");
        let bad = _tc_chunks_to_tool_calls(&first.tool_call_chunks);
        assert_eq!(
            bad[0]["args"]["_parse_error"],
            "Expecting value: line 1 column 6 (char 5)"
        );
    }
    #[test]
    fn repr_and_fallback() {
        assert_eq!(
            format!("{:?}", HumanMessage::new(json!([1]))),
            "HumanMessage('<complex>')"
        );
        assert_eq!(
            format!("{:?}", AIMessageChunk::new("😃".repeat(81))),
            format!("AIMessageChunk('{}...')", "😃".repeat(80))
        );
        assert_eq!(ToolMessage::with_call("", "id", "").name, "tool");
        let mut left = AIMessageChunk::new(json!(["ignored"]));
        left.tool_calls = vec![obj(json!({"name":"t"}))];
        let merged = left + AIMessageChunk::new("second");
        assert_eq!(merged.content, "second");
        assert_eq!(merged.tool_calls[0]["name"], "t");
    }
}
