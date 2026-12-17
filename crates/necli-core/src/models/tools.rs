use super::effects::ArtifactRef;
use super::effects::ContextRetention;
use super::effects::ResourceEffect;
use super::effects::ToolMetrics;
use super::mode::AgentMode;
use super::primitives::JsonMap;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::Arc;

/// Stores one tool invocation parsed from a model response
#[derive(Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolCall {
    pub command: String,
    pub tool_name: String,
    pub args: JsonMap,
    pub id: String,
}

impl Default for ToolCall {
    fn default() -> Self {
        Self {
            command: Default::default(),
            tool_name: "shell".into(),
            args: Default::default(),
            id: Default::default(),
        }
    }
}

/// Stores the outcome of one tool invocation
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolResult {
    pub name: String,
    /// Literal['ok', 'error']
    pub status: String,
    pub output: String,
    pub exit_code: i64,
    pub command: String,
    pub image_path: Option<PathBuf>,
    pub image_paths: Option<Vec<PathBuf>>,
    pub elapsed: f64,
    pub full_content: bool,
    pub fatal: bool,
    pub line_starts: Option<Vec<i64>>,
    pub patch_changes: Option<Vec<JsonMap>>,
    pub result_kind: String,
    pub data: JsonMap,
    pub effects: Vec<ResourceEffect>,
    pub artifacts: Vec<ArtifactRef>,
    pub metrics: ToolMetrics,
    pub source_call_id: String,
    pub model_output: Option<String>,
}

impl Default for ToolResult {
    fn default() -> Self {
        Self {
            name: Default::default(),
            status: Default::default(),
            output: Default::default(),
            exit_code: Default::default(),
            command: Default::default(),
            image_path: Default::default(),
            image_paths: Default::default(),
            elapsed: Default::default(),
            full_content: Default::default(),
            fatal: Default::default(),
            line_starts: Default::default(),
            patch_changes: Default::default(),
            result_kind: "text".into(),
            data: Default::default(),
            effects: Default::default(),
            artifacts: Default::default(),
            metrics: Default::default(),
            source_call_id: Default::default(),
            model_output: Default::default(),
        }
    }
}

/// Describes tool execution and context policies
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolPolicy {
    pub allowed_modes: HashSet<AgentMode>,
    /// Literal['parallel_safe', 'serial']
    pub scheduling: String,
    /// Literal['inline', 'after_stream']
    pub stream_phase: String,
    pub background_capable: bool,
    pub background_inspection: bool,
    pub context_retention: ContextRetention,
    pub read_only: bool,
    pub allowed_roles: HashSet<String>,
    pub always_enabled: bool,
    pub streamed_write_capable: bool,
    pub delegation: bool,
}

impl Default for ToolPolicy {
    fn default() -> Self {
        Self {
            allowed_modes: Default::default(),
            scheduling: Default::default(),
            stream_phase: Default::default(),
            background_capable: Default::default(),
            background_inspection: Default::default(),
            context_retention: ContextRetention::NORMAL,
            read_only: Default::default(),
            allowed_roles: Default::default(),
            always_enabled: Default::default(),
            streamed_write_capable: Default::default(),
            delegation: Default::default(),
        }
    }
}

/// Describes a tool's neutral semantic contract
#[derive(Clone)]
pub struct ToolDescriptor {
    pub name: String,
    pub description: String,
    pub input_schema: JsonMap,
    pub policy: ToolPolicy,
    pub category: String,
    pub result_kind: String,
    pub nonblank_arguments: Vec<String>,
    pub model_input_schema: Option<JsonMap>,
    pub compact_model_schema: bool,
    pub argument_error: Option<Arc<dyn ToolArgumentCheck>>,
}

impl Default for ToolDescriptor {
    fn default() -> Self {
        Self {
            name: Default::default(),
            description: Default::default(),
            input_schema: Default::default(),
            policy: Default::default(),
            category: Default::default(),
            result_kind: "text".into(),
            nonblank_arguments: Default::default(),
            model_input_schema: Default::default(),
            compact_model_schema: Default::default(),
            argument_error: Default::default(),
        }
    }
}

/// Store a canonical invocation and its actual outcome for history policies
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolExecutionRecord {
    pub call: ToolCall,
    pub result: ToolResult,
    pub round_index: i64,
    pub retention: ContextRetention,
}

impl Default for ToolExecutionRecord {
    fn default() -> Self {
        Self {
            call: Default::default(),
            result: Default::default(),
            round_index: Default::default(),
            retention: ContextRetention::NORMAL,
        }
    }
}

use serde_json::{json, Value};

impl ToolCall {
    pub fn new(command: impl Into<String>) -> Self {
        Self {
            command: command.into(),
            ..Self::default()
        }
    }
    pub fn is_shell(&self) -> bool {
        self.tool_name == "shell"
    }
}
impl std::fmt::Debug for ToolCall {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let preview = self
            .command
            .chars()
            .take(80)
            .collect::<String>()
            .replace('\n', "\\n");
        write!(
            f,
            "ToolCall({}, command={})",
            self.tool_name,
            crate::model_mapper::string_repr(&preview)
        )
    }
}

impl ToolResult {
    /// Only fields used in a model-facing reply, not the full execution record.
    pub fn to_dict(&self) -> JsonMap {
        let mut d = JsonMap::from_iter([
            ("name".into(), json!(self.name)),
            ("status".into(), json!(self.status)),
            ("output".into(), json!(self.output)),
            ("exit_code".into(), json!(self.exit_code)),
            ("command".into(), json!(self.command)),
        ]);
        if self.full_content {
            d.insert("full_content".into(), true.into());
        }
        if let Some(lines) = self.line_starts.as_ref().filter(|v| !v.is_empty()) {
            d.insert("line_starts".into(), json!(lines));
        }
        if let Some(changes) = self.patch_changes.as_ref().filter(|v| !v.is_empty()) {
            d.insert("patch_changes".into(), json!(changes));
        }
        d
    }
}

pub trait ToolArgumentCheck: Send + Sync {
    fn call(&self, args: &JsonMap) -> Option<String>;
}
impl<F> ToolArgumentCheck for F
where
    F: Fn(&JsonMap) -> Option<String> + Send + Sync,
{
    fn call(&self, args: &JsonMap) -> Option<String> {
        self(args)
    }
}

impl std::fmt::Debug for ToolDescriptor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ToolDescriptor")
            .field("name", &self.name)
            .field("description", &self.description)
            .field("input_schema", &self.input_schema)
            .field("policy", &self.policy)
            .field("category", &self.category)
            .field("result_kind", &self.result_kind)
            .field("nonblank_arguments", &self.nonblank_arguments)
            .field("model_input_schema", &self.model_input_schema)
            .field("compact_model_schema", &self.compact_model_schema)
            .field("argument_error", &self.argument_error.is_some())
            .finish()
    }
}

impl ToolExecutionRecord {
    pub fn to_dict(&self) -> JsonMap {
        let mut result = json!(&self.result);
        if let Some(path) = &self.result.image_path {
            result["image_path"] = json!(path.to_string_lossy());
        }
        if let Some(paths) = &self.result.image_paths {
            result["image_paths"] = json!(paths
                .iter()
                .map(|p| p.to_string_lossy())
                .collect::<Vec<_>>());
        }
        JsonMap::from_iter([
            ("call".into(), json!(self.call)),
            ("result".into(), result),
            ("round_index".into(), json!(self.round_index)),
            ("retention".into(), json!(self.retention.value())),
        ])
    }
    pub fn from_dict(data: &JsonMap) -> Result<Self, String> {
        fn required<'a>(obj: &'a JsonMap, name: &str) -> Result<&'a Value, String> {
            obj.get(name).ok_or_else(|| format!("'{name}'"))
        }
        let result = required(data, "result")?
            .as_object()
            .ok_or("result must be an object")?;
        for key in [
            "image_path",
            "image_paths",
            "effects",
            "artifacts",
            "metrics",
            "name",
            "status",
            "output",
        ] {
            required(result, key)?;
        }
        let call = required(data, "call")?
            .as_object()
            .ok_or("call must be an object")?;
        required(call, "command")?;
        required(data, "round_index")?;
        required(data, "retention")?;
        serde_json::from_value(Value::Object(data.clone())).map_err(|e| e.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinguishes_complete_history_and_model_view() {
        let mut record = ToolExecutionRecord {
            call: ToolCall::new("x\ny"),
            result: ToolResult {
                name: "name".into(),
                status: "ok".into(),
                output: "out".into(),
                fatal: true,
                line_starts: Some(vec![]),
                image_path: Some("z.png".into()),
                image_paths: Some(vec!["w.png".into()]),
                effects: vec![ResourceEffect {
                    kind: "create".into(),
                    ..Default::default()
                }],
                ..Default::default()
            },
            round_index: 7,
            retention: ContextRetention::Persistent,
        };
        assert_eq!(
            format!("{:?}", record.call),
            r"ToolCall(shell, command='x\\ny')"
        );
        assert_eq!(record.result.to_dict().len(), 5);
        record.result.full_content = true;
        assert_eq!(record.result.to_dict()["full_content"], true);
        let mut history = record.to_dict();
        assert_eq!(history["result"]["image_path"], "z.png");
        assert_eq!(ToolExecutionRecord::from_dict(&history).unwrap(), record);
        history.remove("retention");
        assert!(ToolExecutionRecord::from_dict(&history).is_err());
    }
}
