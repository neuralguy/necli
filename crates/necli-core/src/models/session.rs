use super::archive::ArchiveReference;
use super::archive::ArchivedMapping;
use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};

/// Identify an archived message and its matching text excerpt
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SessionSearchMatch {
    pub session_id: String,
    pub title: String,
    pub working_dir: String,
    pub history_path: String,
    pub message_id: String,
    pub role: String,
    pub timestamp: f64,
    pub snippet: String,
}

/// Return one search page with continuation and archive read failures
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SessionSearchResult {
    pub matches: Vec<SessionSearchMatch>,
    pub has_more: bool,
    pub warnings: Vec<String>,
}

/// Hold the archived task and frontend logs from one completion checkpoint
#[derive(Clone, Debug)]
pub struct SubagentRunArchive {
    pub task: ArchivedMapping,
    pub terminal: Option<JsonMap>,
    /// Lazy references for numeric positions in terminal["buffers"].
    pub terminal_buffers: indexmap::IndexMap<usize, ArchivedMapping>,
    pub telegram: Vec<ArchiveReference>,
}

/// Capture archived messages and session metadata
#[derive(Clone, Debug, Default)]
pub struct SessionSnapshot {
    pub session_id: String,
    pub messages: Vec<Message>,
    /// Immutable payload references keyed by metadata array and index.
    /// The matching metadata entry contains navigation facts only.
    pub archived_mappings: indexmap::IndexMap<(String, usize), ArchivedMapping>,
    pub metadata: JsonMap,
}

use super::usage::int_value;
use crate::json_parser::coerce_json_float;
use crate::model_mapper::{value_repr, value_text, truthy};
use serde_json::{json, Value};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::Uuid;

pub type Usage = JsonMap;

fn now() -> f64 {
    match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs_f64(),
        Err(e) => -e.duration().as_secs_f64(),
    }
}
fn uuid_hex() -> String {
    Uuid::new_v4().simple().to_string()
}
fn value_type_name(v: &Value) -> &'static str {
    match v {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
        Value::Number(n) => {
            if n.is_f64() {
                "float"
            } else {
                "int"
            }
        }
    }
}
fn float_value(v: &Value) -> Result<f64, String> {
    coerce_json_float(v).ok_or_else(|| match v {
        Value::Number(_) => "number out of range".to_string(),
        Value::String(_) => format!("could not convert string to float: {}", value_repr(v)),
        _ => format!(
            "float() argument must be a string or a real number, not '{}'",
            value_type_name(v)
        ),
    })
}
fn int_field(v: &Value) -> Result<i64, String> {
    int_value(v).ok_or_else(|| {
        if v.is_string() {
            format!("invalid literal for int() with base 10: {}", value_repr(v))
        } else {
            format!(
                "int() argument must be a string, a bytes-like object or a real number, not '{}'",
                value_type_name(v)
            )
        }
    })
}
fn optional_string(d: &JsonMap, k: &str) -> Option<String> {
    d.get(k).filter(|v| truthy(v)).map(value_text)
}
fn dict_list(value: Option<&Value>, field: &str) -> Result<Vec<JsonMap>, String> {
    let Some(value) = value.filter(|v| !v.is_null()) else {
        return Ok(vec![]);
    };
    let msg = || format!("message {field} must be a list of objects");
    value
        .as_array()
        .ok_or_else(msg)?
        .iter()
        .map(|item| item.as_object().cloned().ok_or_else(msg))
        .collect()
}

/// A message keeps its accounting resident. Use the payload accessors when
/// reading a message from an archive; they do not populate a second cache.
#[derive(Clone, Debug, PartialEq)]
pub struct Message {
    pub role: String,
    pub content: String,
    pub model: String,
    pub timestamp: f64,
    pub tokens: i64,
    pub duration: Option<f64>,
    pub usage: Option<Usage>,
    pub id: String,
    pub parent_id: Option<String>,
    pub attachments: Vec<Value>,
    pub reasoning: String,
    pub tool_results: Vec<JsonMap>,
    pub tool_calls: Vec<JsonMap>,
    pub synthetic: bool,
    pub intermediate: bool,
    pub archive_reference: Option<ArchiveReference>,
    pub archived_result_ids: Vec<Value>,
    pub archived_tool_call_count: Option<usize>,
}
impl Default for Message {
    fn default() -> Self {
        Self::new("", "")
    }
}
impl Message {
    pub fn new(role: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            role: role.into(),
            content: content.into(),
            model: String::new(),
            timestamp: now(),
            tokens: 0,
            duration: None,
            usage: None,
            id: uuid_hex(),
            parent_id: None,
            attachments: vec![],
            reasoning: String::new(),
            tool_results: vec![],
            tool_calls: vec![],
            synthetic: false,
            intermediate: false,
            archive_reference: None,
            archived_result_ids: vec![],
            archived_tool_call_count: None,
        }
    }

    pub fn from_value(v: &Value) -> Result<Self, String> {
        Self::from_dict(v.as_object().ok_or("message must be an object")?)
    }
    pub fn from_dict(d: &JsonMap) -> Result<Self, String> {
        let role = d.get("role").and_then(Value::as_str);
        let content = d.get("content").and_then(Value::as_str);
        let (Some(role), Some(content)) = (role, content) else {
            return Err("message role/content must be strings".into());
        };
        let numeric_error = |e: String| format!("invalid message numeric field: {e}");
        let timestamp = d
            .get("timestamp")
            .map(float_value)
            .transpose()
            .map_err(numeric_error)?
            .unwrap_or_else(now);
        let tokens = d
            .get("tokens")
            .filter(|v| !v.is_null())
            .map(int_field)
            .transpose()
            .map_err(numeric_error)?
            .unwrap_or(0);
        let duration = d
            .get("duration")
            .filter(|v| !v.is_null())
            .map(float_value)
            .transpose()
            .map_err(numeric_error)?;
        let usage = d
            .get("usage")
            .filter(|v| !v.is_null())
            .map(|v| {
                v.as_object()
                    .cloned()
                    .ok_or("message usage must be an object")
            })
            .transpose()?
            .filter(|u| !u.is_empty());
        let attachments = d
            .get("attachments")
            .filter(|v| !v.is_null())
            .map(|v| {
                v.as_array()
                    .cloned()
                    .ok_or("message attachments must be a list")
            })
            .transpose()?
            .unwrap_or_default();
        let tool_calls = dict_list(d.get("tool_calls"), "tool_calls")?;
        let tool_results = dict_list(d.get("tool_results"), "tool_results")?;
        Ok(Self {
            role: role.into(),
            content: content.into(),
            model: optional_string(d, "model").unwrap_or_default(),
            timestamp,
            tokens,
            duration,
            usage,
            id: optional_string(d, "id").unwrap_or_else(uuid_hex),
            parent_id: optional_string(d, "parent_id"),
            attachments,
            reasoning: optional_string(d, "reasoning").unwrap_or_default(),
            tool_results,
            tool_calls,
            synthetic: d.get("synthetic") == Some(&Value::Bool(true)),
            intermediate: d.get("intermediate") == Some(&Value::Bool(true)),
            archive_reference: None,
            archived_result_ids: vec![],
            archived_tool_call_count: None,
        })
    }

    fn resident_dict(&self) -> JsonMap {
        let mut d = JsonMap::from_iter([
            ("id".into(), json!(self.id)),
            ("role".into(), json!(self.role)),
            ("content".into(), json!(self.content)),
            ("model".into(), json!(self.model)),
            ("timestamp".into(), json!(self.timestamp)),
            ("tokens".into(), json!(self.tokens)),
        ]);
        if self.synthetic {
            d.insert("synthetic".into(), true.into());
        }
        if self.intermediate {
            d.insert("intermediate".into(), true.into());
        }
        if let Some(parent) = self.parent_id.as_ref().filter(|v| !v.is_empty()) {
            d.insert("parent_id".into(), json!(parent));
        }
        if !self.attachments.is_empty() {
            d.insert("attachments".into(), json!(self.attachments));
        }
        if !self.reasoning.is_empty() {
            d.insert("reasoning".into(), json!(self.reasoning));
        }
        if !self.tool_results.is_empty() {
            d.insert("tool_results".into(), json!(self.tool_results));
        }
        if !self.tool_calls.is_empty() {
            d.insert("tool_calls".into(), json!(self.tool_calls));
        }
        if let Some(t) = self.duration {
            // Fixed-point formatting rounds the binary input directly, avoiding
            // an extra rounding step from multiplying by 100 first.
            let rounded = format!("{t:.2}").parse::<f64>().unwrap_or(t);
            d.insert("duration".into(), json!(rounded));
        }
        if let Some(usage) = self.usage.as_ref().filter(|u| !u.is_empty()) {
            d.insert("usage".into(), json!(usage));
        }
        d
    }
    pub fn try_to_dict(&self) -> Result<JsonMap, String> {
        let Some(reference) = &self.archive_reference else {
            return Ok(self.resident_dict());
        };
        let mut payload = reference.load()?;
        payload.extend(
            self.archive_metadata()
                .into_iter()
                .filter(|(k, _)| k != "archived_result_ids" && k != "archived_tool_call_count"),
        );
        Ok(Self::from_dict(&payload)?.resident_dict())
    }
    pub fn to_dict(&self) -> JsonMap {
        self.try_to_dict().expect("failed to read archived message")
    }

    pub fn archive_metadata(&self) -> JsonMap {
        let mut metadata = JsonMap::from_iter([
            ("duration".into(), json!(self.duration)),
            ("id".into(), json!(self.id)),
            ("intermediate".into(), json!(self.intermediate)),
            ("model".into(), json!(self.model)),
            ("parent_id".into(), json!(self.parent_id)),
            ("role".into(), json!(self.role)),
            ("synthetic".into(), json!(self.synthetic)),
            ("timestamp".into(), json!(self.timestamp)),
            ("tokens".into(), json!(self.tokens)),
            ("usage".into(), json!(self.usage)),
            (
                "archived_result_ids".into(),
                json!(self.archived_result_ids),
            ),
        ]);
        if let Some(count) = self.archived_tool_call_count {
            metadata.insert("archived_tool_call_count".into(), json!(count));
        }
        metadata
    }

    fn archived_field<T: serde::de::DeserializeOwned + Default + Clone>(
        &self,
        key: &str,
        resident: &T,
    ) -> Result<T, String> {
        let Some(reference) = &self.archive_reference else {
            return Ok(resident.clone());
        };
        match reference.load()?.remove(key) {
            None => Ok(T::default()),
            Some(v) => serde_json::from_value(v).map_err(|e| e.to_string()),
        }
    }
    pub fn content(&self) -> Result<String, String> {
        self.archived_field("content", &self.content)
    }
    pub fn reasoning(&self) -> Result<String, String> {
        self.archived_field("reasoning", &self.reasoning)
    }
    pub fn attachments(&self) -> Result<Vec<Value>, String> {
        self.archived_field("attachments", &self.attachments)
    }
    pub fn tool_call_count(&self) -> Result<usize, String> {
        match (&self.archive_reference, self.archived_tool_call_count) {
            (None, _) => Ok(self.tool_calls.len()),
            (Some(_), Some(count)) => Ok(count),
            (Some(_), None) => Ok(self.tool_calls()?.len()),
        }
    }
    pub fn tool_calls(&self) -> Result<Vec<JsonMap>, String> {
        self.archived_field("tool_calls", &self.tool_calls)
    }
    pub fn tool_results(&self) -> Result<Vec<JsonMap>, String> {
        self.archived_field("tool_results", &self.tool_results)
    }

    /// Detach all payload fields together on the first explicit edit.
    pub fn materialize_for_edit(&mut self) -> Result<(), String> {
        let Some(reference) = &self.archive_reference else {
            return Ok(());
        };
        let mut payload = reference.load()?;
        macro_rules! field {
            ($name:ident) => {
                let $name = match payload.remove(stringify!($name)) {
                    Some(v) => serde_json::from_value(v).map_err(|e| e.to_string())?,
                    None => self.$name.clone(),
                };
            };
        }
        field!(content);
        field!(reasoning);
        field!(attachments);
        field!(tool_results);
        field!(tool_calls);
        self.content = content;
        self.reasoning = reasoning;
        self.attachments = attachments;
        self.tool_results = tool_results;
        self.tool_calls = tool_calls;
        self.archive_reference = None;
        self.archived_tool_call_count = None;
        Ok(())
    }
    pub fn set_content(&mut self, v: impl Into<String>) -> Result<(), String> {
        self.materialize_for_edit()?;
        self.content = v.into();
        Ok(())
    }
    pub fn set_reasoning(&mut self, v: impl Into<String>) -> Result<(), String> {
        self.materialize_for_edit()?;
        self.reasoning = v.into();
        Ok(())
    }
    pub fn set_attachments(&mut self, v: Vec<Value>) -> Result<(), String> {
        self.materialize_for_edit()?;
        self.attachments = v;
        Ok(())
    }
    pub fn set_tool_calls(&mut self, v: Vec<JsonMap>) -> Result<(), String> {
        self.materialize_for_edit()?;
        self.tool_calls = v;
        Ok(())
    }
    pub fn set_tool_results(&mut self, v: Vec<JsonMap>) -> Result<(), String> {
        self.materialize_for_edit()?;
        self.tool_results = v;
        Ok(())
    }
}
impl Serialize for Message {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        self.try_to_dict()
            .map_err(serde::ser::Error::custom)?
            .serialize(s)
    }
}
impl<'de> Deserialize<'de> for Message {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        let data = JsonMap::deserialize(d)?;
        Self::from_dict(&data).map_err(serde::de::Error::custom)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ArchivedMessage(pub Message);
impl ArchivedMessage {
    pub fn new(mut metadata: JsonMap, reference: ArchiveReference) -> Result<Self, String> {
        let archived_result_ids = metadata
            .remove("archived_result_ids")
            .map(|v| {
                v.as_array()
                    .cloned()
                    .ok_or("archived_result_ids must be a list")
            })
            .transpose()?
            .unwrap_or_default();
        metadata.insert("content".into(), "".into());
        if metadata.get("timestamp").is_some_and(|t| t.is_null()) {
            metadata.remove("timestamp");
        }
        let mut message = Message::from_dict(&metadata)?;
        message.archive_reference = Some(reference);
        message.archived_result_ids = archived_result_ids;
        message.archived_tool_call_count = metadata
            .remove("archived_tool_call_count")
            .map(serde_json::from_value)
            .transpose()
            .map_err(|e| e.to_string())?;
        Ok(Self(message))
    }
    pub fn deepcopy(&self) -> Result<Message, String> {
        if self.archive_reference.is_none() {
            return Message::from_dict(&self.try_to_dict()?);
        }
        Ok(self.0.clone())
    }
}
impl std::ops::Deref for ArchivedMessage {
    type Target = Message;
    fn deref(&self) -> &Message {
        &self.0
    }
}
impl std::ops::DerefMut for ArchivedMessage {
    fn deref_mut(&mut self) -> &mut Message {
        &mut self.0
    }
}
impl From<ArchivedMessage> for Message {
    fn from(msg: ArchivedMessage) -> Message {
        msg.0
    }
}

/// Compression summary and the archived message boundary it covers.
#[derive(Clone, Debug, PartialEq)]
pub struct CompressionBoundary {
    pub compression_type: String,
    pub id: String,
    pub model: String,
    pub round_count: i64,
    pub summary: String,
    pub through_message_id: String,
    pub timestamp: f64,
}
impl CompressionBoundary {
    pub fn new(
        summary: impl Into<String>,
        through_message_id: impl Into<String>,
        compression_type: impl Into<String>,
        round_count: i64,
        model: impl Into<String>,
        timestamp: Option<f64>,
        id: Option<String>,
    ) -> Result<Self, String> {
        let summary = summary.into();
        let through_message_id = through_message_id.into();
        let compression_type = compression_type.into();
        if !matches!(compression_type.as_str(), "full" | "partial") {
            return Err(format!(
                "invalid compression type: {}",
                value_repr(&Value::String(compression_type))
            ));
        }
        if summary.trim().is_empty() {
            return Err("compression summary must be a non-empty string".into());
        }
        if through_message_id.is_empty() {
            return Err("compression through_message_id must be a non-empty string".into());
        }
        if round_count < 0 {
            return Err("compression round_count must be a non-negative integer".into());
        }
        Ok(Self {
            summary,
            through_message_id,
            compression_type,
            round_count,
            model: model.into(),
            timestamp: timestamp.unwrap_or_else(now),
            id: id.unwrap_or_else(|| uuid_hex()[..12].into()),
        })
    }
    pub fn to_dict(&self) -> JsonMap {
        JsonMap::from_iter([
            ("id".into(), json!(self.id)),
            ("timestamp".into(), json!(self.timestamp)),
            ("model".into(), json!(self.model)),
            ("summary".into(), json!(self.summary)),
            ("type".into(), json!(self.compression_type)),
            ("through_message_id".into(), json!(self.through_message_id)),
            ("round_count".into(), json!(self.round_count)),
        ])
    }
    pub fn from_value(data: &Value) -> Result<Self, String> {
        Self::from_dict(
            data.as_object()
                .ok_or("compression record must be an object")?,
        )
    }
    pub fn from_dict(data: &JsonMap) -> Result<Self, String> {
        let id = data
            .get("id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or("compression id must be a non-empty string")?;
        let timestamp = float_value(data.get("timestamp").unwrap_or(&Value::Null))
            .map_err(|e| format!("invalid compression timestamp: {e}"))?;
        let kind = data.get("type").unwrap_or(&Value::Null);
        let Some(compression_type) = kind.as_str() else {
            return Err(format!("invalid compression type: {}", value_repr(kind)));
        };
        let summary = data
            .get("summary")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let through = data
            .get("through_message_id")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let rounds = data
            .get("round_count")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        Self::new(
            summary,
            through,
            compression_type,
            rounds,
            optional_string(data, "model").unwrap_or_default(),
            Some(timestamp),
            Some(id.into()),
        )
    }
}
impl Serialize for CompressionBoundary {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        self.to_dict().serialize(s)
    }
}
impl<'de> Deserialize<'de> for CompressionBoundary {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        let data = Value::deserialize(d)?;
        Self::from_value(&data).map_err(serde::de::Error::custom)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    #[test]
    fn localized_persisted_numbers_restore_in_messages_and_compressions() {
        let message = Message::from_value(&json!({
            "role":"assistant", "content":"ok", "timestamp":" １_２.５ ",
            "tokens":"３_０", "duration":"١.٢e-٢"
        }))
        .unwrap();
        assert_eq!(message.timestamp, 12.5);
        assert_eq!(message.tokens, 30);
        assert_eq!(message.duration, Some(0.012));
        let boundary = CompressionBoundary::from_value(&json!({
            "id":"a", "timestamp":"١.٢e٢", "type":"full", "summary":"ok",
            "through_message_id":"x", "round_count":1
        }))
        .unwrap();
        assert_eq!(boundary.timestamp, 120.0);
    }
    #[test]
    fn typed_history_roundtrips_and_rejects_bad_fields() {
        let src = json!({"id":"i","role":"assistant","content":"ok","timestamp":"2.25","tokens":"13","duration":2.675,
            "usage":{},"synthetic":1,"intermediate":true,"parent_id":5,"tool_results":[{"name":"a"}]});
        let msg = Message::from_value(&src).unwrap();
        assert_eq!(
            json!(msg),
            json!({"id":"i","role":"assistant","content":"ok","model":"","tokens":13,"timestamp":2.25,"duration":2.67,
            "intermediate":true,"parent_id":"5","tool_results":[{"name":"a"}]})
        );
        for (field, bad, msg) in [
            ("role", json!(false), "message role/content must be strings"),
            ("usage", json!([]), "message usage must be an object"),
            (
                "attachments",
                json!({}),
                "message attachments must be a list",
            ),
            (
                "tool_calls",
                json!([{}, ""]),
                "message tool_calls must be a list of objects",
            ),
            (
                "tool_results",
                json!([null]),
                "message tool_results must be a list of objects",
            ),
            (
                "tokens",
                json!("3.2"),
                "invalid message numeric field: invalid literal for int() with base 10: '3.2'",
            ),
        ] {
            let mut broken = src.clone();
            broken[field] = bad;
            assert_eq!(Message::from_value(&broken).unwrap_err(), msg);
        }
    }
    #[test]
    fn lazy_copy_edits_do_not_mutate_shared_address() {
        let count = Arc::new(AtomicUsize::new(0));
        let counter = count.clone();
        let addr = ArchiveReference::new(
            "s".into(),
            "k".into(),
            Arc::new(move |_, _| {
                counter.fetch_add(1, Ordering::SeqCst);
                Ok(json!({"role":"user","content":"body","reasoning":"why","tokens":99,"tool_calls":[{"id":"x"}]}).as_object().unwrap().clone())
            }),
        );
        let meta = json!({"id":"mid","role":"user","tokens":7,"archived_result_ids":["t1"]});
        let mut a = ArchivedMessage::new(meta.as_object().unwrap().clone(), addr).unwrap();
        let copy = a.deepcopy().unwrap();
        assert_eq!(count.load(Ordering::SeqCst), 0);
        assert_eq!(a.archive_metadata()["archived_result_ids"][0], "t1");
        assert_eq!(a.try_to_dict().unwrap()["tokens"], 7);
        assert_eq!(count.load(Ordering::SeqCst), 1);
        a.set_content("edited").unwrap();
        assert_eq!(a.reasoning().unwrap(), "why");
        assert_eq!(a.content().unwrap(), "edited");
        assert_eq!(a.tool_calls().unwrap()[0]["id"], "x");
        assert_eq!(count.load(Ordering::SeqCst), 2);
        assert_eq!(copy.content().unwrap(), "body");
        assert_eq!(count.load(Ordering::SeqCst), 3);
    }
    #[test]
    fn compression_records_validate_types_and_nonempty_fields() {
        let c = CompressionBoundary::new("s", "m", "partial", 0, "", Some(0.0), None).unwrap();
        assert_eq!(c.id.len(), 12);
        let mut record = c.to_dict();
        assert_eq!(CompressionBoundary::from_dict(&record).unwrap(), c);
        record.insert("round_count".into(), json!(true));
        assert_eq!(
            CompressionBoundary::from_dict(&record).unwrap_err(),
            "compression round_count must be a non-negative integer"
        );
        record.remove("type");
        assert_eq!(
            CompressionBoundary::from_dict(&record).unwrap_err(),
            "invalid compression type: None"
        );
        assert_eq!(
            CompressionBoundary::from_value(&Value::Null).unwrap_err(),
            "compression record must be an object"
        );
    }
}
