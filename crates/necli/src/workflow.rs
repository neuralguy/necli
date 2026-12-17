//! Standalone Rust workflow SDK. This file is also compiled by rustc for
//! user-authored workflows; it must stay independent of Cargo dependencies.

use std::{
    fmt, io,
    io::{BufReader, Read, Write},
    net::TcpStream,
    ops::Index,
    sync::Mutex,
};

#[derive(Debug)]
pub enum WorkflowError {
    Failed(String),
    Invalid(String),
    Io(io::Error),
}

impl fmt::Display for WorkflowError {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Failed(s) | Self::Invalid(s) => out.write_str(s),
            Self::Io(e) => fmt::Display::fmt(e, out),
        }
    }
}

impl std::error::Error for WorkflowError {}
impl From<io::Error> for WorkflowError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

impl WorkflowError {
    /// Keep a caught error's text unchanged. Only the child-to-host failure
    /// envelope includes the exception class and the 4000-character limit.
    fn failure_message(&self) -> String {
        let prefix = match self {
            Self::Failed(_) => "",
            Self::Invalid(_) => "ValueError: ",
            Self::Io(_) => "OSError: ",
        };
        prefix
            .chars()
            .chain(self.to_string().chars())
            .take(4000)
            .collect()
    }

    fn read_failure(error: io::Error) -> Self {
        if error.kind() == io::ErrorKind::UnexpectedEof {
            Self::Failed("Workflow host closed the connection".into())
        } else {
            Self::Io(error)
        }
    }
}

/// A JSON-compatible SDK value. Decimal numbers travel without rounding.
#[derive(Clone, Debug, Default, PartialEq)]
pub enum Value {
    #[default]
    Null,
    Bool(bool),
    Number(String),
    String(String),
    Array(Vec<Value>),
    Object(Vec<(String, Value)>),
}
impl Value {
    pub fn object<const N: usize>(items: [(&str, Self); N]) -> Self {
        Self::Object(
            items
                .into_iter()
                .map(|(key, value)| (key.into(), value))
                .collect(),
        )
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Self::String(s) => Some(s),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Self::Bool(b) => Some(*b),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Self::Number(n) => n.parse().ok(),
            _ => None,
        }
    }

    pub fn as_f64(&self) -> Option<f64> {
        match self {
            Self::Number(n) => n.parse().ok(),
            _ => None,
        }
    }

    pub fn as_array(&self) -> Option<&[Self]> {
        match self {
            Self::Array(a) => Some(a),
            _ => None,
        }
    }

    pub fn as_object(&self) -> Option<&[(String, Self)]> {
        match self {
            Self::Object(o) => Some(o),
            _ => None,
        }
    }

    pub fn is_null(&self) -> bool {
        matches!(self, Self::Null)
    }
}
impl Index<&str> for Value {
    type Output = Self;
    fn index(&self, key: &str) -> &Self {
        self.as_object()
            .and_then(|entries| entries.iter().find(|(k, _)| k == key))
            .map_or(&Self::Null, |(_, value)| value)
    }
}
impl Index<usize> for Value {
    type Output = Self;
    fn index(&self, index: usize) -> &Self {
        self.as_array()
            .and_then(|items| items.get(index))
            .unwrap_or(&Self::Null)
    }
}
impl From<bool> for Value {
    fn from(b: bool) -> Self {
        Self::Bool(b)
    }
}
impl From<&str> for Value {
    fn from(s: &str) -> Self {
        Self::String(s.into())
    }
}
impl From<String> for Value {
    fn from(s: String) -> Self {
        Self::String(s)
    }
}
impl<T: Into<Value>> From<Option<T>> for Value {
    fn from(v: Option<T>) -> Self {
        v.map_or(Self::Null, Into::into)
    }
}
impl<T: Into<Value>> From<Vec<T>> for Value {
    fn from(values: Vec<T>) -> Self {
        Self::Array(values.into_iter().map(Into::into).collect())
    }
}
macro_rules! numbers {
    ($($t:ty),*) => { $(impl From<$t> for Value {
        fn from(n: $t) -> Self { Self::Number(n.to_string()) }
    })* };
}
numbers!(i8, i16, i32, i64, i128, isize, u8, u16, u32, u64, u128, usize);
impl From<f64> for Value {
    fn from(n: f64) -> Self {
        Self::Number(format!("{n:?}"))
    }
}

/// An ordered, dependency-free encoding of JSON values for the private SDK
/// channel. Bounds apply to both sides of the channel. The fixed version
/// prefix makes incompatibility diagnosable for separately built authors.
pub(crate) mod wire {
    use super::*;
    pub(crate) const VERSION: &[u8] = b"necli-workflow-v1";
    pub(crate) const LIMIT: usize = 32_000_000;
    const MAX_DEPTH: usize = 128;

    fn error(text: &str) -> io::Error {
        io::Error::new(io::ErrorKind::InvalidData, text)
    }

    fn emit(out: &mut Vec<u8>, bytes: &[u8]) -> io::Result<()> {
        if out.len().saturating_add(bytes.len()) > LIMIT {
            return Err(error("Workflow message exceeded the stream limit"));
        }
        out.extend_from_slice(bytes);
        Ok(())
    }

    fn length(out: &mut Vec<u8>, n: usize) -> io::Result<()> {
        if n > LIMIT {
            return Err(error("Workflow message exceeded the stream limit"));
        }
        emit(out, &(n as u32).to_le_bytes())
    }

    fn string(out: &mut Vec<u8>, text: &str) -> io::Result<()> {
        length(out, text.len())?;
        emit(out, text.as_bytes())
    }

    fn write_value(out: &mut Vec<u8>, value: &Value, depth: usize) -> io::Result<()> {
        if depth > MAX_DEPTH {
            return Err(error("Workflow value nesting limit exceeded"));
        }
        match value {
            Value::Null => emit(out, &[0]),
            Value::Bool(false) => emit(out, &[1]),
            Value::Bool(true) => emit(out, &[2]),
            Value::Number(n) => {
                emit(out, &[3])?;
                string(out, n)
            }
            Value::String(s) => {
                emit(out, &[4])?;
                string(out, s)
            }
            Value::Array(values) => {
                emit(out, &[5])?;
                length(out, values.len())?;
                for value in values {
                    write_value(out, value, depth + 1)?;
                }
                Ok(())
            }
            Value::Object(entries) => {
                emit(out, &[6])?;
                length(out, entries.len())?;
                for (key, value) in entries {
                    string(out, key)?;
                    write_value(out, value, depth + 1)?;
                }
                Ok(())
            }
        }
    }

    fn take<'a>(input: &mut &'a [u8], n: usize) -> io::Result<&'a [u8]> {
        if input.len() < n {
            return Err(error("Incomplete workflow value"));
        }
        let (prefix, rest) = input.split_at(n);
        *input = rest;
        Ok(prefix)
    }

    fn count(input: &mut &[u8]) -> io::Result<usize> {
        let n = u32::from_le_bytes(take(input, 4)?.try_into().unwrap()) as usize;
        if n > input.len() {
            return Err(error("Invalid workflow value length"));
        }
        Ok(n)
    }

    fn text(input: &mut &[u8]) -> io::Result<String> {
        let size = count(input)?;
        String::from_utf8(take(input, size)?.to_vec())
            .map_err(|_| error("Workflow text must be UTF-8"))
    }

    fn read_value(input: &mut &[u8], depth: usize) -> io::Result<Value> {
        if depth > MAX_DEPTH {
            return Err(error("Workflow value nesting limit exceeded"));
        }
        Ok(match take(input, 1)?[0] {
            0 => Value::Null,
            1 => Value::Bool(false),
            2 => Value::Bool(true),
            3 => Value::Number(text(input)?),
            4 => Value::String(text(input)?),
            5 => {
                let size = count(input)?;
                let mut values = Vec::new();
                for _ in 0..size {
                    values.push(read_value(input, depth + 1)?);
                }
                Value::Array(values)
            }
            6 => {
                let size = count(input)?;
                let mut entries = Vec::new();
                for _ in 0..size {
                    entries.push((text(input)?, read_value(input, depth + 1)?));
                }
                Value::Object(entries)
            }
            _ => return Err(error("Unknown workflow value")),
        })
    }

    pub(crate) fn encode(value: &Value) -> io::Result<Vec<u8>> {
        let mut bytes = Vec::new();
        write_value(&mut bytes, value, 0)?;
        Ok(bytes)
    }

    pub(crate) fn decode(mut bytes: &[u8]) -> io::Result<Value> {
        let value = read_value(&mut bytes, 0)?;
        if !bytes.is_empty() {
            return Err(error("Trailing data in workflow message"));
        }
        Ok(value)
    }

    pub(crate) fn frame_size(bytes: [u8; 4]) -> io::Result<usize> {
        let n = u32::from_le_bytes(bytes) as usize;
        if n > LIMIT {
            return Err(error("Workflow message exceeded the stream limit"));
        }
        Ok(n)
    }
}

/// Describe a reusable worker profile without starting a worker.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Agent {
    pub role: String,
    pub model: String,
    pub provider: String,
    pub effort: String,
}

impl Agent {
    pub fn role(role: impl Into<String>) -> Self {
        Self {
            role: role.into(),
            ..Self::default()
        }
    }
}
impl Default for Agent {
    fn default() -> Self {
        Self {
            role: "implement".into(),
            model: "default".into(),
            provider: "default".into(),
            effort: "default".into(),
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TaskStatus {
    Ok,
    Error,
    Skipped,
    Cancelled,
}
impl TaskStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::Error => "error",
            Self::Skipped => "skipped",
            Self::Cancelled => "cancelled",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Verdict {
    Pass,
    Fail,
}
impl Verdict {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Pass => "pass",
            Self::Fail => "fail",
        }
    }
}

/// Expose the worker outcome and its independent verification verdict.
#[derive(Clone, Debug, PartialEq)]
pub struct TaskResult {
    pub task_id: String,
    pub status: TaskStatus,
    pub report: String,
    pub error: Option<String>,
    pub verdict: Option<Verdict>,
    pub criterion_results: Vec<(String, String)>,
    pub acceptance: Vec<String>,
    pub files_changed: Vec<String>,
    pub changed_ranges: Vec<(String, Vec<String>)>,
    pub branch: Option<String>,
    pub worktree_path: Option<String>,
    pub commit_sha: Option<String>,
    pub commits_count: i64,
    pub diff_stat: String,
    pub has_changes: bool,
    pub output: Value,
}
impl TryFrom<Value> for TaskResult {
    type Error = WorkflowError;
    fn try_from(v: Value) -> Result<Self, Self::Error> {
        fn text(v: &Value) -> Option<String> {
            v.as_str().map(str::to_owned)
        }
        fn strings(v: &Value) -> Vec<String> {
            v.as_array()
                .unwrap_or_default()
                .iter()
                .filter_map(text)
                .collect()
        }
        let invalid = || WorkflowError::Invalid("Invalid workflow task response".into());
        let status = match v["status"].as_str() {
            Some("ok") => TaskStatus::Ok,
            Some("error") => TaskStatus::Error,
            Some("skipped") => TaskStatus::Skipped,
            Some("cancelled") => TaskStatus::Cancelled,
            _ => return Err(invalid()),
        };
        let verdict = match v["verdict"].as_str() {
            Some("pass") => Some(Verdict::Pass),
            Some("fail") => Some(Verdict::Fail),
            None => None,
            _ => return Err(invalid()),
        };
        Ok(Self {
            task_id: text(&v["task_id"]).ok_or_else(invalid)?,
            status,
            report: text(&v["report"]).unwrap_or_default(),
            error: text(&v["error"]),
            verdict,
            criterion_results: v["criterion_results"]
                .as_object()
                .unwrap_or_default()
                .iter()
                .filter_map(|(key, v)| Some((key.clone(), text(v)?)))
                .collect(),
            acceptance: strings(&v["acceptance"]),
            files_changed: strings(&v["files_changed"]),
            changed_ranges: v["changed_ranges"]
                .as_object()
                .unwrap_or_default()
                .iter()
                .map(|(key, v)| (key.clone(), strings(v)))
                .collect(),
            branch: text(&v["branch"]),
            worktree_path: text(&v["worktree_path"]),
            commit_sha: text(&v["commit_sha"]),
            commits_count: v["commits_count"].as_i64().unwrap_or_default(),
            diff_stat: text(&v["diff_stat"]).unwrap_or_default(),
            has_changes: v["has_changes"].as_bool().unwrap_or_default(),
            output: v["output"].clone(),
        })
    }
}

/// Describe a single worker. Task result references are validated by the host.
#[derive(Clone, Debug)]
pub struct Task {
    pub agent: Agent,
    pub label: String,
    pub prompt: String,
    pub acceptance: Vec<String>,
    pub code: bool,
    pub depends_on: Vec<TaskResult>,
    pub workspace_from: Vec<TaskResult>,
    pub schema: Option<Value>,
}

fn ids(results: &[TaskResult]) -> Value {
    results
        .iter()
        .map(|r| r.task_id.clone())
        .collect::<Vec<_>>()
        .into()
}
impl Task {
    pub fn new(agent: Agent, label: impl Into<String>, prompt: impl Into<String>) -> Self {
        Self {
            agent,
            label: label.into(),
            prompt: prompt.into(),
            acceptance: vec![],
            code: false,
            depends_on: vec![],
            workspace_from: vec![],
            schema: None,
        }
    }

    pub fn request(&self) -> Value {
        Value::object([
            (
                "task",
                Value::object([
                    ("role", self.agent.role.as_str().into()),
                    ("model", self.agent.model.as_str().into()),
                    ("provider", self.agent.provider.as_str().into()),
                    ("effort", self.agent.effort.as_str().into()),
                    ("label", self.label.as_str().into()),
                    ("prompt", self.prompt.as_str().into()),
                    ("acceptance", self.acceptance.clone().into()),
                    ("code", self.code.into()),
                    ("schema", self.schema.clone().into()),
                ]),
            ),
            ("depends_on", ids(&self.depends_on)),
            ("workspace_from", ids(&self.workspace_from)),
        ])
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Completion {
    publish: Value,
    summary: Value,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum StartFrom {
    Latest,
    Working,
}

#[derive(Default)]
struct Configuration {
    isolate: bool,
    start_from: Option<StartFrom>,
    applied: bool,
}

struct Channel {
    stream: BufReader<TcpStream>,
    configuration: Configuration,
}

/// Control the current workflow over its private ordered request channel.
/// Worker concurrency is exposed by Phase::parallel, not concurrent RPC calls.
pub struct Workflow {
    channel: Mutex<Channel>,
    source: std::path::PathBuf,
}

impl Workflow {
    fn connect(port: u16, token: &str) -> Result<Self, WorkflowError> {
        let mut stream = TcpStream::connect(("127.0.0.1", port))?;
        writeln!(
            stream,
            "{token} {}",
            std::str::from_utf8(wire::VERSION).unwrap()
        )?;
        let source = std::env::var_os("NECLI_WORKFLOW_SOURCE")
            .map(std::path::PathBuf::from)
            .ok_or_else(|| WorkflowError::Invalid("Missing workflow source path".into()))?;
        Ok(Self {
            source,
            channel: Mutex::new(Channel {
                stream: BufReader::new(stream),
                configuration: Configuration::default(),
            }),
        })
    }

    /// The original approved workflow filename, not a temporary staged copy.
    pub fn source_path(&self) -> &std::path::Path {
        &self.source
    }

    fn channel(&self) -> Result<std::sync::MutexGuard<'_, Channel>, WorkflowError> {
        self.channel.try_lock().map_err(|_| {
            WorkflowError::Invalid(
                "Concurrent SDK calls are not supported; use phase.parallel".into(),
            )
        })
    }

    pub fn configure(
        &self,
        isolate: bool,
        start_from: Option<StartFrom>,
    ) -> Result<(), WorkflowError> {
        let mut channel = self.channel()?;
        if channel.configuration.applied {
            return Err(WorkflowError::Invalid(
                "Configure the workflow before its first phase".into(),
            ));
        }
        channel.configuration = Configuration {
            isolate,
            start_from,
            applied: false,
        };
        Ok(())
    }

    fn apply_configuration(&self) -> Result<(), WorkflowError> {
        let mut channel = self.channel()?;
        let config = &channel.configuration;
        if config.applied {
            return Ok(());
        }
        let mut fields = vec![("isolate".into(), config.isolate.into())];
        if let Some(start) = config.start_from {
            fields.push((
                "start_from".into(),
                match start {
                    StartFrom::Latest => "latest",
                    StartFrom::Working => "working",
                }
                .into(),
            ));
        }
        channel.request("configure", fields)?;
        channel.configuration.applied = true;
        Ok(())
    }

    pub fn phase(&self, name: impl Into<String>, brief: impl Into<String>) -> Phase<'_> {
        Phase {
            workflow: self,
            name: name.into(),
            brief: brief.into(),
            id: None,
        }
    }

    pub fn in_phase<T>(
        &self,
        name: impl Into<String>,
        brief: impl Into<String>,
        work: impl FnOnce(&Phase<'_>) -> Result<T, WorkflowError>,
    ) -> Result<T, WorkflowError> {
        let mut phase = self.phase(name, brief);
        phase.enter()?;
        let result = work(&phase);
        let closed = phase.close();
        result.and_then(|outcome| {
            closed?;
            Ok(outcome)
        })
    }

    pub fn complete(&self, publish: &[TaskResult], summary: impl Into<Value>) -> Completion {
        Completion {
            publish: ids(publish),
            summary: summary.into(),
        }
    }

    fn request<const N: usize>(
        &self,
        op: &str,
        fields: [(&str, Value); N],
    ) -> Result<Value, WorkflowError> {
        self.channel()?
            .request(op, fields.into_iter().map(|(k, v)| (k.into(), v)).collect())
    }
}

impl Channel {
    fn request(&mut self, op: &str, fields: Vec<(String, Value)>) -> Result<Value, WorkflowError> {
        let mut entries = vec![("op".into(), op.into())];
        entries.extend(fields);
        let bytes = wire::encode(&Value::Object(entries))?;
        let writer = self.stream.get_mut();
        writer.write_all(&(bytes.len() as u32).to_le_bytes())?;
        writer.write_all(&bytes)?;
        writer.flush()?;
        let mut length = [0; 4];
        self.stream
            .read_exact(&mut length)
            .map_err(WorkflowError::read_failure)?;
        let mut bytes = vec![0; wire::frame_size(length)?];
        self.stream
            .read_exact(&mut bytes)
            .map_err(WorkflowError::read_failure)?;
        let reply = wire::decode(&bytes)?;
        if let Some(error) = reply["error"].as_str() {
            return Err(WorkflowError::Invalid(error.into()));
        }
        reply
            .as_object()
            .unwrap_or_default()
            .iter()
            .find(|(k, _)| k == "value")
            .map(|(_, v)| v.clone())
            .ok_or_else(|| WorkflowError::Invalid("Missing response value".into()))
    }
}

/// Explicit phase access (including invalid-reference checks), or use in_phase
/// to close the phase automatically after any returned Result.
pub struct Phase<'a> {
    workflow: &'a Workflow,
    name: String,
    brief: String,
    id: Option<i64>,
}
impl Phase<'_> {
    pub fn enter(&mut self) -> Result<(), WorkflowError> {
        self.workflow.apply_configuration()?;
        let result = self.workflow.request(
            "begin",
            [
                ("name", self.name.as_str().into()),
                ("brief", self.brief.as_str().into()),
            ],
        )?;
        self.id = Some(
            result
                .as_i64()
                .ok_or_else(|| WorkflowError::Invalid("Invalid workflow phase".into()))?,
        );
        Ok(())
    }

    pub fn close(&mut self) -> Result<(), WorkflowError> {
        self.workflow.request("end", [("phase", self.id.into())])?;
        self.id = None;
        Ok(())
    }

    pub fn run(&self, task: Task) -> Result<TaskResult, WorkflowError> {
        self.parallel(&[task])?
            .into_iter()
            .next()
            .ok_or_else(|| WorkflowError::Invalid("Workflow returned no results".into()))
    }

    pub fn parallel(&self, tasks: &[Task]) -> Result<Vec<TaskResult>, WorkflowError> {
        let value = self.workflow.request(
            "tasks",
            [
                ("phase", self.id.into()),
                (
                    "tasks",
                    Value::Array(tasks.iter().map(Task::request).collect()),
                ),
            ],
        )?;
        value
            .as_array()
            .ok_or_else(|| WorkflowError::Invalid("Invalid workflow task responses".into()))?
            .iter()
            .cloned()
            .map(TaskResult::try_from)
            .collect()
    }
}

/// Entry point wrapper for native binaries built independently of NeCLI.
/// The function owns completion, failure, the handshake and private I/O.
pub fn run_definition(
    run: impl FnOnce(&Workflow) -> Result<Completion, WorkflowError>,
) -> Result<(), WorkflowError> {
    let port = std::env::args()
        .nth(1)
        .and_then(|s| s.parse().ok())
        .ok_or_else(|| {
            WorkflowError::Invalid("Launch this workflow using necli in swarm mode".into())
        })?;
    let mut token = String::new();
    std::io::stdin().read_line(&mut token)?;
    let workflow = Workflow::connect(port, token.trim_end())?;
    let result = match run(&workflow) {
        Ok(completion) => workflow
            .request(
                "finish",
                [
                    ("publish", completion.publish),
                    ("summary", completion.summary),
                ],
            )
            .map(|_| ()),
        Err(error) => Err(error),
    };
    if let Err(error) = &result {
        workflow.request(
            "failed",
            [("message", Value::from(error.failure_message()))],
        )?;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn failure_reports_class_and_limits_characters_only_for_host() {
        let invalid = WorkflowError::Invalid("invalid response schema".into());
        assert_eq!(invalid.to_string(), "invalid response schema");
        assert_eq!(
            invalid.failure_message(),
            "ValueError: invalid response schema"
        );
        let explicit = WorkflowError::Failed("ж".repeat(4001));
        assert_eq!(explicit.failure_message(), "ж".repeat(4000));
        let disconnect = WorkflowError::read_failure(io::ErrorKind::UnexpectedEof.into());
        assert_eq!(
            disconnect.failure_message(),
            "Workflow host closed the connection"
        );
    }

    #[test]
    fn exact_ordered_wire_round_trip() {
        let value = Value::object([
            ("z", Value::Number("18446744073709551617".into())),
            (
                "b",
                Value::Array(vec![Value::Null, true.into(), "ж".into()]),
            ),
            ("a", Value::Object(vec![])),
        ]);
        let data = wire::encode(&value).unwrap();
        assert_eq!(wire::decode(&data).unwrap(), value);
        assert!(wire::decode(&data[..data.len() - 1]).is_err());
    }
}
