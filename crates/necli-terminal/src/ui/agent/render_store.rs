pub use crate::application::sessions::transcript::{
    deserialize_tool_call, deserialize_tool_result,
};
use crate::{
    application::sessions::transcript::{serialize_tool_call, serialize_tool_result},
    core::models::{
        archive::{ArchiveReference, ArchivedMapping, PayloadMapping},
        primitives::JsonMap,
        tools::{ToolCall, ToolResult},
    },
};
use serde_json::{json, Value};
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

type Archiver = Arc<dyn Fn(Vec<JsonMap>) -> Result<Vec<ArchiveReference>, String> + Send + Sync>;

fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn object(value: Value) -> JsonMap {
    value.as_object().cloned().unwrap_or_default()
}

#[derive(Clone, Debug)]
pub struct RenderItem {
    pub kind: String,
    pub payload: PayloadMapping,
    pub ts: f64,
}
impl RenderItem {
    pub fn to_dict(&self) -> Result<JsonMap, String> {
        Ok(object(
            json!({"kind":self.kind,"payload":self.payload.materialize()?,"ts":self.ts}),
        ))
    }
    pub fn from_dict(value: &JsonMap) -> Self {
        Self {
            kind: value
                .get("kind")
                .and_then(Value::as_str)
                .unwrap_or("unknown")
                .into(),
            payload: PayloadMapping::Resident(
                value
                    .get("payload")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default(),
            ),
            ts: value.get("ts").and_then(Value::as_f64).unwrap_or_else(now),
        }
    }
}

#[derive(Default)]
pub struct RenderStore {
    pub items: Vec<RenderItem>,
    pub archive_session: Option<Archiver>,
}
impl RenderStore {
    pub fn add(&mut self, kind: &str, payload: JsonMap) -> Result<usize, String> {
        let payload = if let Some(archive) = &self.archive_session {
            let mut refs = archive(vec![payload])?;
            if refs.len() != 1 {
                return Err("Expected one render-payload address".into());
            }
            PayloadMapping::Archived(ArchivedMapping::new(JsonMap::new(), refs.remove(0)))
        } else {
            PayloadMapping::Resident(payload)
        };
        let index = self.items.len();
        self.items.push(RenderItem {
            kind: kind.into(),
            payload,
            ts: now(),
        });
        Ok(index)
    }
    pub fn add_user(&mut self, text: &str, time: &str) -> Result<usize, String> {
        self.add("user", object(json!({"text":text,"time":time})))
    }
    pub fn add_assistant_block(
        &mut self,
        text: &str,
        subtitle: &str,
        message_num: i64,
    ) -> Result<usize, String> {
        self.add(
            "assistant",
            object(json!({"text":text,"subtitle":subtitle,"message_num":message_num})),
        )
    }
    pub fn add_tool(
        &mut self,
        call: &ToolCall,
        result: Option<&ToolResult>,
        subtitle: &str,
    ) -> Result<usize, String> {
        self.add("tool",object(json!({"call":serialize_tool_call(call),"result":result.map(serialize_tool_result),"subtitle":subtitle})))
    }
    pub fn add_scan_group(&mut self, pairs: &[(&ToolCall, &ToolResult)]) -> Result<usize, String> {
        let pairs=pairs.iter().map(|(call,result)|json!({"call":serialize_tool_call(call),"result":serialize_tool_result(result)})).collect::<Vec<_>>();
        self.add("scan_group", object(json!({"pairs":pairs})))
    }
    pub fn add_command_only(&mut self, call: &ToolCall, subtitle: &str) -> Result<usize, String> {
        self.add(
            "command_only",
            object(json!({"call":serialize_tool_call(call),"subtitle":subtitle})),
        )
    }
    pub fn add_plan(
        &mut self,
        plan: JsonMap,
        action: &str,
        focus_index: Option<i64>,
    ) -> Result<usize, String> {
        let mut payload = object(json!({"plan":plan}));
        if !action.is_empty() {
            payload.insert("action".into(), action.into());
        }
        if let Some(value) = focus_index {
            payload.insert("focus_index".into(), value.into());
        }
        self.add("plan", payload)
    }
    pub fn add_reasoning(&mut self, text: &str) -> Result<usize, String> {
        self.add("reasoning", object(json!({"text":text})))
    }
    pub fn update_reasoning(&mut self, index: usize, text: &str) -> Result<(), String> {
        let item = self
            .items
            .get_mut(index)
            .ok_or("Render item no longer available")?;
        let payload = object(json!({"text":text}));
        item.payload = if matches!(item.payload, PayloadMapping::Archived(_)) {
            let archive = self
                .archive_session
                .as_ref()
                .ok_or("No render archiver configured")?;
            let mut refs = archive(vec![payload])?;
            if refs.len() != 1 {
                return Err("Expected one render-payload address".into());
            }
            PayloadMapping::Archived(ArchivedMapping::new(JsonMap::new(), refs.remove(0)))
        } else {
            PayloadMapping::Resident(payload)
        };
        Ok(())
    }
    pub fn to_dict(&self) -> Result<JsonMap, String> {
        let items = self
            .items
            .iter()
            .map(RenderItem::to_dict)
            .collect::<Result<Vec<_>, _>>()?;
        Ok(object(json!({"version":1,"items":items})))
    }
    pub fn from_dict(value: &Value) -> Self {
        let items = value
            .get("items")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_object)
            .map(RenderItem::from_dict)
            .collect();
        Self {
            items,
            archive_session: None,
        }
    }
    pub async fn archive(&mut self, archive: Archiver) -> Result<(), String> {
        let pending = self
            .items
            .iter()
            .enumerate()
            .filter_map(|(i, item)| {
                if let PayloadMapping::Resident(value) = &item.payload {
                    Some((i, value.clone()))
                } else {
                    None
                }
            })
            .collect::<Vec<_>>();
        if !pending.is_empty() {
            let (items, values): (Vec<_>, Vec<_>) = pending.into_iter().unzip();
            let writer = archive.clone();
            let references = tokio::task::spawn_blocking(move || writer(values))
                .await
                .map_err(|e| e.to_string())??;
            if references.len() != items.len() {
                return Err("Render-payload archive count mismatch".into());
            }
            for (i, reference) in items.into_iter().zip(references) {
                self.items[i].payload =
                    PayloadMapping::Archived(ArchivedMapping::new(JsonMap::new(), reference));
            }
        }
        self.archive_session = Some(archive);
        Ok(())
    }
    pub fn clear(&mut self) {
        self.items.clear();
        self.archive_session = None;
    }
    pub fn len(&self) -> usize {
        self.items.len()
    }
    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }
}
