//! Process-isolated logging, API transcripts, scoped correlation and slow-operation monitoring.
//! The Rust log facade supplies typed formatting and captures the call site for plain records.
use super::super::persistence::settings_store::{expanduser, resolve_non_strict};
use crate::core::{
    model_mapper::{value_text, truthy},
    models::{primitives::JsonMap, usage::int_value},
};
use chrono::Local;
use parking_lot::Mutex;
use regex::Regex;
use serde_json::{json, Value};
use std::{
    cell::RefCell,
    collections::HashMap,
    env,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    panic::Location,
    path::{Path, PathBuf},
    sync::{LazyLock, OnceLock},
    time::{Duration, Instant},
};
use tokio::task::{Id, JoinHandle};
use uuid::Uuid;
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

pub fn _resolve_log_dir() -> PathBuf {
    if let Some(value) = env::var_os("NECLI_LOG_DIR").filter(|s| !s.is_empty()) {
        let p = PathBuf::from(value);
        return expanduser(&p)
            .and_then(|p| resolve_non_strict(&p))
            .unwrap_or(p);
    }
    if let Some(checkout) = super::super::persistence::settings_store::developer_checkout_dir() {
        return checkout.join("logs");
    }
    env::var_os("NECLI_HOME")
        .filter(|s| !s.is_empty())
        .map(|p| expanduser(Path::new(&p)).unwrap_or_else(|_| p.into()))
        .unwrap_or_else(|| env::home_dir().unwrap_or_default().join(".necli"))
        .join("logs")
}
pub static LOG_DIR: LazyLock<PathBuf> = LazyLock::new(_resolve_log_dir);
pub const SLOW_TOOL_THRESHOLD: f64 = 2.0;
pub const SLOW_CONTEXT_THRESHOLD: f64 = 0.5;
pub const SLOW_FS_THRESHOLD: f64 = 0.5;
pub const SLOW_API_TTFB_THRESHOLD: f64 = 10.0;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct CorrelationContext {
    pub session_id: String,
    pub turn: i64,
    pub round: i64,
    pub request: i64,
    pub subagent: String,
    pub tool_call: String,
    pub extra: JsonMap,
}
thread_local! {static THREAD_CONTEXT:RefCell<CorrelationContext>=RefCell::default();}
static TASK_CONTEXTS: LazyLock<Mutex<HashMap<Id, CorrelationContext>>> =
    LazyLock::new(Default::default);
pub fn _get_ctx() -> CorrelationContext {
    if let Some(id) = tokio::task::try_id() {
        return TASK_CONTEXTS.lock().get(&id).cloned().unwrap_or_default();
    }
    THREAD_CONTEXT.with_borrow(Clone::clone)
}
fn set_ctx(value: CorrelationContext, task: Option<Id>) {
    if let Some(id) = task {
        let mut contexts = TASK_CONTEXTS.lock();
        if value == CorrelationContext::default() {
            contexts.remove(&id);
        } else {
            contexts.insert(id, value);
        }
    } else {
        THREAD_CONTEXT.set(value)
    }
}

pub fn bind(fields: &JsonMap) {
    let mut ctx = _get_ctx();
    for (key, value) in fields {
        let text = || {
            if truthy(value) {
                value_text(value)
            } else {
                String::new()
            }
        };
        match key.as_str() {
            "session" => ctx.session_id = text(),
            "turn" => ctx.turn = int_value(value).unwrap_or_default(),
            "round" => ctx.round = int_value(value).unwrap_or_default(),
            "request" => ctx.request = int_value(value).unwrap_or_default(),
            "subagent" => ctx.subagent = text(),
            "tool_call" => ctx.tool_call = text(),
            _ => {
                ctx.extra.insert(key.clone(), value.clone());
            }
        }
    }
    set_ctx(ctx, tokio::task::try_id())
}
#[must_use]
pub struct CorrelationScope(CorrelationContext, Option<Id>);
pub fn correlation_scope() -> CorrelationScope {
    CorrelationScope(_get_ctx(), tokio::task::try_id())
}
impl Drop for CorrelationScope {
    fn drop(&mut self) {
        set_ctx(std::mem::take(&mut self.0), self.1)
    }
}
pub fn unbind(keys: &[&str]) {
    let mut ctx = _get_ctx();
    for key in keys {
        match *key {
            "session" => ctx.session_id.clear(),
            "turn" => ctx.turn = 0,
            "round" => ctx.round = 0,
            "request" => ctx.request = 0,
            "subagent" => ctx.subagent.clear(),
            "tool_call" => ctx.tool_call.clear(),
            _ => {}
        }
        ctx.extra.shift_remove(*key);
    }
    set_ctx(ctx, tokio::task::try_id())
}
pub fn current_request_id() -> i64 {
    _get_ctx().request
}
pub fn _patch_context(extra: &mut JsonMap) {
    let context = _get_ctx();
    extra.entry("request_id").or_insert(json!(context.request));
    for (field, val) in [
        ("session", json!(context.session_id)),
        ("turn", json!(context.turn)),
        ("round", json!(context.round)),
        ("subagent", json!(context.subagent)),
        ("tool_call", json!(context.tool_call)),
    ] {
        if truthy(&val) {
            extra.entry(field).or_insert(val);
        }
    }
    for (key, val) in context.extra {
        extra.entry(key).or_insert(val);
    }
}
pub fn _build_fields(event_name: &str, fields: &JsonMap) -> JsonMap {
    let context = _get_ctx();
    let mut values = JsonMap::new();
    values.insert("event".to_owned(), json!(event_name));
    for (field, val) in [
        ("session", json!(context.session_id)),
        ("turn", json!(context.turn)),
        ("round", json!(context.round)),
        ("request", json!(context.request)),
        ("subagent", json!(context.subagent)),
        ("tool_call", json!(context.tool_call)),
    ] {
        if truthy(&val) {
            values.insert(field.to_owned(), val);
        }
    }
    values.extend(context.extra);
    values.extend(fields.clone());
    values
}
/// Convert file-based call sites to the same logical prefix as Rust log targets.
fn source_module(file: &str) -> String {
    let path = Path::new(file);
    let crates = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    if let Ok(relative) = path
        .strip_prefix(crates)
        .or_else(|_| path.strip_prefix("crates"))
    {
        if let Some((name, module)) = relative
            .to_string_lossy()
            .replace('\\', "/")
            .split_once("/src/")
        {
            return format!(
                "{}.{}",
                name.replace('-', "_"),
                module.trim_end_matches(".rs").replace('/', ".")
            );
        }
    }
    let relative = path.strip_prefix("src").ok();
    let name = relative
        .unwrap_or(path)
        .to_string_lossy()
        .trim_end_matches(".rs")
        .replace(['/', '\\'], ".");
    if relative.is_some() && !name.starts_with("necli.") {
        format!("necli.{name}")
    } else {
        name
    }
}

#[track_caller]
pub fn _emit_event(level: &str, event_name: &str, fields: &JsonMap) {
    if !diagnostic_enabled(level) {
        return;
    }
    let args = _build_fields(event_name, fields)
        .into_iter()
        .filter(|(k, _)| {
            !matches!(
                k.as_str(),
                "event" | "session" | "turn" | "round" | "request" | "subagent" | "tool_call"
            )
        })
        .map(|(key, v)| format!("{key}={}", value_text(&v)))
        .collect::<Vec<_>>()
        .join(" ; ");
    let location = Location::caller();
    let name = source_module(location.file());
    diagnostic(
        level,
        &name,
        location.file(),
        location.line(),
        name.rsplit('.').next().unwrap_or(""),
        event_name,
        &args,
    );
}
macro_rules! event_emitters{($($method:ident => $level:literal),*)=>{$(
    #[track_caller]pub fn $method(event_name:&str,fields:&JsonMap){_emit_event($level,event_name,fields)}
)*}}
event_emitters!(info=>"INFO",warning=>"WARNING",error=>"ERROR",debug=>"DEBUG");

pub fn _redact_sensitive_text(text: &str) -> String {
    static PATTERNS: LazyLock<Vec<(Regex, &'static str)>> = LazyLock::new(|| {
        vec![
        (Regex::new(r"(?im)^(\s*(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*)[^\r\n]*").unwrap(),"$1<redacted>"),
        (Regex::new(r#"(?i)((?:["']?)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|password|passwd|proxy[_-]?password|secret)(?:["']?)\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;}]*)"#).unwrap(),"$1<redacted>"),
        (Regex::new(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s/:@]+:)[^\s/@]+(@)").unwrap(),"$1<redacted>$2"),
        (Regex::new(r"\bsk-[A-Za-z0-9_-]{12,}\b").unwrap(),"<redacted>"),
        (Regex::new(r"\b\d{5,}:[A-Za-z0-9_-]{20,}\b").unwrap(),"<redacted>"),
    ]
    });
    let mut result = std::borrow::Cow::Borrowed(text);
    for (pattern, replacement) in PATTERNS.iter() {
        if let std::borrow::Cow::Owned(next) = pattern.replace_all(&result, *replacement) {
            result = std::borrow::Cow::Owned(next);
        }
    }
    result.into_owned()
}
pub fn payload_preview(text: &str, max_chars: usize) -> String {
    if env::var("NECLI_LOG_PAYLOADS").as_deref() != Ok("1") {
        return "<payload hidden>".to_owned();
    }
    let s = _redact_sensitive_text(text);
    let len = s.chars().count();
    if len <= max_chars {
        s
    } else {
        format!(
            "{}...({} more)",
            s.chars().take(max_chars).collect::<String>(),
            len - max_chars
        )
    }
}
fn _date_time() -> String {
    Local::now().format("%Y-%m-%d|%H:%M:%S%.3f").to_string()
}
fn prefix(request_id: Option<i64>) -> String {
    format!(
        "{}|{}|",
        _date_time(),
        request_id.unwrap_or_else(current_request_id)
    )
}
pub fn log_api_user(full_text: &str, request_id: Option<i64>) {
    category(
        "api",
        &format!("{}👤user|{full_text}\n", prefix(request_id)),
    )
}
pub fn log_api_agent(
    full_text: &str,
    cache_tokens: i64,
    input_tokens: i64,
    tools_num: i64,
    request_id: Option<i64>,
    provider: &str,
    model: &str,
) {
    let provider = if provider.is_empty() {
        "unknown"
    } else {
        provider
    };
    let model = if model.is_empty() { "unknown" } else { model };
    category(
        "api",
        &format!(
            "{}🤖{provider}:{model}|{cache_tokens}/{input_tokens}|{tools_num}|{full_text}\n",
            prefix(request_id)
        ),
    )
}
const PREVIEW_LEN: usize = 200;

/// Join lines with spaces and truncate to 200 characters, treating CRLF as a
/// single delimiter and omitting only the final line break. Don't scan a large
/// file just to format the start of its contents.
fn concise(text: &str) -> String {
    let mut out = String::with_capacity(text.len().min(PREVIEW_LEN));
    let mut chars = text.chars().peekable();
    for _ in 0..PREVIEW_LEN {
        let Some(c) = chars.next() else { break };
        match c {
            '\n'
            | '\r'
            | '\x0b'
            | '\x0c'
            | '\x1c'..='\x1e'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}' => {
                if c == '\r' {
                    chars.next_if_eq(&'\n');
                }
                if chars.peek().is_none() {
                    break;
                }
                out.push(' ');
            }
            _ => out.push(c),
        }
    }
    out
}

fn concise_args(args: &JsonMap) -> String {
    // At most four UTF-8 bytes per displayed character (CRLF takes two).
    // Include one extra character so the last separator can be classified.
    let mut prefix = String::new();
    for (key, value) in args {
        if prefix.len() >= 4 * (PREVIEW_LEN + 1) {
            break;
        }
        if !prefix.is_empty() {
            prefix.push_str(" ; ");
        }
        prefix.extend(key.chars().take(2 * PREVIEW_LEN + 1));
        prefix.push('=');
        let serialized;
        let text = if let Value::String(s) = value {
            s.as_str()
        } else {
            serialized = value.to_string();
            &serialized
        };
        prefix.extend(text.chars().take(2 * PREVIEW_LEN + 1));
    }
    concise(&prefix)
}
pub fn log_tool_call(
    tool_name: &str,
    args: Option<&JsonMap>,
    output: &str,
    request_id: Option<i64>,
) {
    if SINKS.get().is_none() {
        return;
    }
    let name = if tool_name.is_empty() {
        "tool"
    } else {
        tool_name
    };
    let empty = JsonMap::new();
    let args = args.unwrap_or(&empty);
    let p = prefix(request_id);
    category(
        "tools",
        &format!("{p}🛠️{name}|{}|{}\n", concise_args(args), concise(output)),
    );
    #[derive(serde::Serialize)]
    struct RawToolCall<'a> {
        tool: &'a str,
        args: &'a JsonMap,
        output: &'a str,
    }
    let raw = RawToolCall {
        tool: name,
        args,
        output,
    };
    let mut bytes = p.into_bytes();
    if serde_json::to_writer_pretty(&mut bytes, &raw).is_ok() {
        bytes.push(b'\n');
        if let Ok(text) = std::str::from_utf8(&bytes) {
            category("tools_raw", text);
        }
    }
}
pub fn api_raw_enabled_with(command: &str, value: Option<&str>) -> bool {
    let default = if matches!(command, "run" | "serve" | "tg") {
        "0"
    } else {
        "1"
    };
    matches!(
        value.unwrap_or(default).trim().to_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}
pub fn api_raw_enabled() -> bool {
    let command = env::args_os()
        .nth(1)
        .and_then(|s| s.into_string().ok())
        .unwrap_or_default();
    api_raw_enabled_with(&command, env::var("NECLI_LOG_API_RAW").ok().as_deref())
}
pub fn log_api_raw(response: &Value, request_id: Option<i64>) {
    if api_raw_enabled() {
        category("api_raw", &format!("{}{response:#}\n", prefix(request_id)))
    }
}

#[must_use]
pub struct LogSpan {
    started_at: Instant,
    name: String,
    slow_threshold: Option<f64>,
    fields: JsonMap,
}
#[track_caller]
pub fn log_span(name: &str, slow_threshold: Option<f64>, fields: &JsonMap) -> LogSpan {
    let started_at = Instant::now();
    debug(&format!("{name}.start"), fields);
    LogSpan {
        started_at,
        name: name.to_string(),
        slow_threshold,
        fields: fields.clone(),
    }
}
impl Drop for LogSpan {
    fn drop(&mut self) {
        let duration = self.started_at.elapsed().as_secs_f64();
        let name = &self.name;
        let mut fields = JsonMap::new();
        fields.insert("duration".into(), json!(duration));
        fields.extend(self.fields.clone());
        debug(&format!("{name}.end"), &fields);
        let threshold = self.slow_threshold.or(match name.as_str() {
            "context.build" | "context.prune" => Some(SLOW_CONTEXT_THRESHOLD),
            "fs.snapshot" | "project.check" | "project.stats" | "git.refresh" => {
                Some(SLOW_FS_THRESHOLD)
            }
            "tools.batch" => Some(SLOW_TOOL_THRESHOLD),
            "api.request" => Some(60.0),
            _ => None,
        });
        if let Some(t) = threshold.filter(|t| duration > *t) {
            fields.insert("threshold".into(), json!(t));
            warning(&format!("perf.{name}.slow"), &fields)
        }
    }
}
static STALL_TASK: Mutex<Option<JoinHandle<()>>> = Mutex::new(None);
pub async fn _stall_monitor(interval: f64) {
    loop {
        let started_at = Instant::now();
        tokio::time::sleep(Duration::from_secs_f64(interval)).await;
        let actual_delay = started_at.elapsed().as_secs_f64() - interval;
        if actual_delay > 0.5 {
            warning(
                "event_loop.stall",
                json!({"duration":actual_delay,"expected":interval})
                    .as_object()
                    .unwrap(),
            )
        }
    }
}
pub fn start_stall_monitor() {
    let mut task = STALL_TASK.lock();
    if task.is_none() {
        *task = Some(tokio::spawn(_stall_monitor(0.25)));
    }
}
pub fn _cancel_stall_monitor() -> Option<JoinHandle<()>> {
    let task = STALL_TASK.lock().take()?;
    task.abort();
    Some(task)
}
pub async fn stop_stall_monitor_async() {
    if let Some(task) = _cancel_stall_monitor() {
        if Some(task.id()) != tokio::task::try_id() {
            let _ = task.await;
        }
    }
}

fn _debug_enabled() -> bool {
    let value = env::var("NECLI_DEBUG")
        .or_else(|_| env::var("NECLI_LOG_DEBUG"))
        .unwrap_or_default();
    matches!(
        value.trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on" | "debug"
    ) || matches!(
        env::var("NECLI_LOG_CONSOLE")
            .unwrap_or_default()
            .trim()
            .to_uppercase()
            .as_str(),
        "TRACE" | "DEBUG"
    )
}

type LogEntry = (String, Vec<u8>);
fn _load_log_archive_entries(path: &Path) -> io::Result<Vec<LogEntry>> {
    let mut archive = ZipArchive::new(File::open(path)?)?;
    let mut entries = Vec::new();
    for index in 0..archive.len() {
        let mut file = archive.by_index(index)?;
        let mut data = Vec::new();
        file.read_to_end(&mut data)?;
        entries.push((file.name().to_owned(), data));
    }
    Ok(entries)
}
fn _write_log_archive(path: &Path, entries: &[LogEntry]) -> io::Result<()> {
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().unwrap_or_else(|| Path::new(".")))?;
    {
        let mut archive = ZipWriter::new(tmp.as_file_mut());
        let options = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
        for (name, data) in &entries[entries.len().saturating_sub(3)..] {
            archive.start_file(name, options)?;
            archive.write_all(data)?;
        }
        archive.finish()?;
    }
    tmp.persist(path).map_err(|e| e.error)?;
    Ok(())
}
pub fn _compress_rotated_log(rotated: &Path, archive: &Path) -> io::Result<()> {
    let mut entries = if archive.exists() {
        _load_log_archive_entries(archive)?
    } else {
        Vec::new()
    };
    entries.push((
        rotated
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string(),
        fs::read(rotated)?,
    ));
    _write_log_archive(archive, &entries)?;
    fs::remove_file(rotated)
}
pub fn _should_rotate_log(message: &str, size: u64) -> bool {
    size > 0 && size.saturating_add(message.len() as u64) > 1_000_000
}

struct Sinks {
    root: PathBuf,
    console: Option<u8>,
    opened: Mutex<HashMap<PathBuf, File>>,
}

include!(concat!(env!("OUT_DIR"), "/necli_log_packages.rs"));

/// Keep both facade names (dots) and Rust log targets (double colons)
/// compatible. Only a static, build-time package can become a directory.
fn package_name(name: &str) -> &'static str {
    let name = name
        .strip_prefix("necli::")
        .filter(|tail| tail.starts_with("necli::"))
        .unwrap_or(name);
    let name = name.replace("::", "/").replace('.', "/");
    let root = name.split('/').next().unwrap();
    let routed;
    let mut package = if let Some((_, prefix)) = LOG_ROOTS.iter().find(|(key, _)| *key == root) {
        routed = format!("{prefix}{}", &name[root.len()..]);
        routed.as_str()
    } else {
        name.as_str()
    };
    loop {
        if let Ok(index) = LOG_PACKAGES.binary_search(&package) {
            return LOG_PACKAGES[index];
        }
        let Some((parent, _)) = package.rsplit_once('/') else {
            return "root";
        };
        package = parent;
    }
}

fn level_no(name: &str) -> Option<u8> {
    match name {
        "TRACE" => Some(5),
        "DEBUG" => Some(10),
        "INFO" => Some(20),
        "SUCCESS" => Some(25),
        "WARNING" | "WARN" => Some(30),
        "ERROR" => Some(40),
        "CRITICAL" => Some(50),
        _ => None,
    }
}
impl Sinks {
    fn new(root: PathBuf) -> Self {
        let console = env::var("NECLI_LOG_CONSOLE")
            .unwrap_or_default()
            .trim()
            .to_ascii_uppercase();
        let console = if matches!(console.as_str(), "" | "0" | "OFF" | "NONE" | "FALSE") {
            None
        } else {
            Some(level_no(&console).unwrap_or(30))
        };
        Self {
            root,
            console,
            opened: Mutex::new(HashMap::new()),
        }
    }
    fn publish(&self, relative: &str, text: &str) -> io::Result<()> {
        let path = self.root.join(relative);
        let mut opened = self.opened.lock();
        if !opened.contains_key(&path) {
            let mut builder = fs::DirBuilder::new();
            builder.recursive(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::DirBuilderExt;
                builder.mode(0o700);
            }
            builder.create(path.parent().unwrap())?;
            opened.insert(
                path.clone(),
                OpenOptions::new().create(true).append(true).open(&path)?,
            );
        }
        let size = opened[&path].metadata()?.len();
        if _should_rotate_log(text, size) {
            drop(opened.remove(&path));
            let stem = path.file_stem().unwrap_or_default().to_string_lossy();
            let rotated = path.with_file_name(format!(
                "{stem}.{}.log",
                Local::now().format("%Y-%m-%d_%H-%M-%S_%6f")
            ));
            fs::rename(&path, &rotated)?;
            _compress_rotated_log(&rotated, &path.with_extension("log.zip"))?;
            opened.insert(
                path.clone(),
                OpenOptions::new().create(true).append(true).open(&path)?,
            );
        }
        opened.get_mut(&path).unwrap().write_all(text.as_bytes())
    }
    fn write(&self, path: &str, text: &str) {
        if let Err(err) = self.publish(path, text) {
            eprintln!("Log error for {path}: {err}")
        }
    }
}
static SINKS: OnceLock<Sinks> = OnceLock::new();
fn category(name: &str, message: &str) {
    if let Some(sinks) = SINKS.get() {
        sinks.write(&format!("{name}.log"), message)
    }
}
fn diagnostic_enabled(level: &str) -> bool {
    let Some(sinks) = SINKS.get() else {
        return false;
    };
    let number = level_no(level).unwrap_or(30);
    number >= 30 || sinks.console.is_some_and(|min| number >= min) || _debug_enabled()
}
fn diagnostic(
    level: &str,
    module: &str,
    file: &str,
    line: u32,
    function: &str,
    message: &str,
    args: &str,
) {
    let Some(sinks) = SINKS.get() else { return };
    let level = if level == "WARN" { "WARNING" } else { level };
    let number = level_no(level).unwrap_or(30);
    if sinks.console.is_some_and(|value| number >= value) {
        eprintln!("{level:<8} | {message}")
    }
    if number < 30 && !_debug_enabled() {
        return;
    }
    let path = match number {
        40.. => "errors.log",
        30.. => "warnings.log",
        _ => "debug.log",
    };
    let file = Path::new(file)
        .file_name()
        .unwrap_or_default()
        .to_string_lossy();
    let prefix = prefix(None);
    let text = if number >= 30 {
        let tail = if args.is_empty() {
            String::new()
        } else {
            format!(" | {args}")
        };
        format!("{prefix}{file}:{line}|{message}{tail}\n")
    } else {
        format!("{prefix}{file}:{function}|{message}|{args}\n")
    };
    sinks.write(&format!("{}/{path}", package_name(module)), &text)
}
#[derive(Clone, Copy, Debug, Default)]
pub struct LoguruFacade;
#[allow(non_upper_case_globals)]
pub static logger: LoguruFacade = LoguruFacade;
impl LoguruFacade {
    #[track_caller]
    pub fn log(&self, level: &str, message: &str) {
        let location = Location::caller();
        let name = source_module(location.file());
        self.log_in(&name, level, message)
    }
    #[track_caller]
    pub fn log_in(&self, module: &str, level: &str, message: &str) {
        let location = Location::caller();
        diagnostic(
            &level.to_ascii_uppercase(),
            module,
            location.file(),
            location.line(),
            module.rsplit('.').next().unwrap_or_default(),
            message,
            "",
        )
    }
    #[track_caller]
    pub fn debug(&self, message: &str) {
        self.log("DEBUG", message)
    }
    #[track_caller]
    pub fn info(&self, message: &str) {
        self.log("INFO", message)
    }
    #[track_caller]
    pub fn success(&self, message: &str) {
        self.log("SUCCESS", message)
    }
    #[track_caller]
    pub fn warning(&self, message: &str) {
        self.log("WARNING", message)
    }
    #[track_caller]
    pub fn error(&self, message: &str) {
        self.log("ERROR", message)
    }
    #[track_caller]
    pub fn exception(&self, message: &str) {
        self.log(
            "ERROR",
            &format!("{message}\n{}", std::backtrace::Backtrace::force_capture()),
        )
    }
    pub fn remove(&self) {
        if let Some(sinks) = SINKS.get() {
            sinks.opened.lock().clear();
        }
    }
}
impl log::Log for LoguruFacade {
    fn enabled(&self, metadata: &log::Metadata<'_>) -> bool {
        diagnostic_enabled(metadata.level().as_str())
    }
    fn log(&self, record: &log::Record<'_>) {
        if !self.enabled(record.metadata()) {
            return;
        }
        let name = record.target();
        diagnostic(
            record.level().as_str(),
            name,
            record.file().unwrap_or_default(),
            record.line().unwrap_or_default(),
            name.rsplit("::").next().unwrap_or_default(),
            &record.args().to_string(),
            "",
        )
    }
    fn flush(&self) {
        if let Some(sinks) = SINKS.get() {
            for file in sinks.opened.lock().values_mut() {
                let _ = file.flush();
            }
        }
    }
}
pub fn setup_logging() {
    SINKS.get_or_init(|| {
        let stamp = Local::now().format("%Y-%m-%d_%H-%M-%S").to_string();
        let root = LOG_DIR.join(format!(
            "{stamp}_process-{}-{}",
            std::process::id(),
            &Uuid::new_v4().simple().to_string()[..8]
        ));
        let sinks = Sinks::new(root);
        if log::set_logger(&logger).is_ok() {
            log::set_max_level(log::LevelFilter::Trace);
        }
        sinks
    });
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn log_routing_uses_compiled_packages_and_their_nearest_parent() {
        assert!(LOG_PACKAGES.windows(2).all(|pair| pair[0] < pair[1]));
        for target in [
            "necli::necli::infrastructure::providers::_retry",
            "necli::infrastructure::providers::_retry",
            "necli.infrastructure.providers",
            "necli_providers::_retry",
        ] {
            assert_eq!(package_name(target), "necli/infrastructure/providers");
        }
        // This package uses mod.rs, so the previous scanner missed it.
        assert_eq!(
            package_name("necli::necli::application::frontend::session_service"),
            "necli/application/frontend"
        );
        for target in ["necli_core::models::usage", "necli.core.models.usage"] {
            assert_eq!(package_name(target), "necli/core/models");
        }
        assert_eq!(
            package_name("necli_core::ports::session"),
            "necli/core/ports"
        );
        let source = "src/infrastructure/providers/_retry.rs";
        let absolute = Path::new(env!("CARGO_MANIFEST_DIR"))
            .with_file_name("necli-providers")
            .join("src/_retry.rs");
        for path in [
            source,
            absolute.to_str().unwrap(),
            "crates/necli/src/infrastructure/providers/_retry.rs",
            "crates/necli-providers/src/_retry.rs",
            "src/necli/infrastructure/providers/_retry.rs",
        ] {
            assert_eq!(
                package_name(&source_module(path)),
                "necli/infrastructure/providers"
            );
        }
        assert_eq!(package_name("third_party::client"), "root");
        assert_eq!(package_name("../../tmp"), "root");
    }

    #[test]
    fn tool_preview_respects_line_and_unicode_character_boundaries() {
        assert_eq!(concise(""), "");
        assert_eq!(concise("\r\n"), "");
        assert_eq!(concise("первая\r\n第二\n\n"), "первая 第二 ");
        assert_eq!(
            concise("\x0b\x0c\x1c\x1d\x1e\u{85}\u{2028}\u{2029}x"),
            "        x"
        );
        let start = "🙂".repeat(199);
        assert_eq!(concise(&format!("{start}\r\n")), start);
        assert_eq!(concise(&format!("{start}\r\nхвост")), format!("{start} "));
        let args = json!({"x": "\r\n".repeat(5000), "next":true});
        assert_eq!(
            concise_args(args.as_object().unwrap()),
            format!("x={}", " ".repeat(198))
        );
        let args = json!({"flag":true, "names":["a","b"], "body":"a\r\nb\n"});
        assert_eq!(
            concise_args(args.as_object().unwrap()),
            r#"flag=true ; names=["a","b"] ; body=a b"#
        );
    }

    #[test]
    fn secrets_are_redacted_before_previews() {
        let text="Authorization: Bearer Xy\nCookie: secret\n\"api_key\": \"xyz\", password='my pass' https://alice:pw@www\nsk-123456789012\n123456:abcdefghijklmnopqrstu";
        assert_eq!(_redact_sensitive_text(text),"Authorization: <redacted>\nCookie: <redacted>\n\"api_key\": <redacted>, password=<redacted> https://alice:<redacted>@www\n<redacted>\n<redacted>");
    }
    #[tokio::test]
    async fn concurrent_scopes_do_not_leak() {
        let mut tasks = Vec::new();
        for n in 1..=4 {
            tasks.push(tokio::spawn(async move {
                let _scope = correlation_scope();
                bind(json!({"request":n,"item":"abc"}).as_object().unwrap());
                tokio::task::yield_now().await;
                assert_eq!(current_request_id(), n);
                {
                    let _inner = correlation_scope();
                    unbind(&["request", "item"]);
                    assert_eq!(current_request_id(), 0);
                }
                assert_eq!(current_request_id(), n);
            }));
        }
        for task in tasks {
            task.await.unwrap();
        }
        assert_eq!(current_request_id(), 0)
    }
    #[test]
    fn byte_limits_and_rotation() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let sinks = Sinks::new(d.path().join("private"));
        assert!(!_should_rotate_log("a", 999999));
        assert!(_should_rotate_log("я", 999999));
        for n in 0..6 {
            sinks.publish("api_raw.log", &format!("{n}{}", "ж".repeat(500001)))?;
        }
        let logs = _load_log_archive_entries(&sinks.root.join("api_raw.log.zip"))?;
        assert_eq!(
            logs.iter().map(|(_, data)| data[0]).collect::<Vec<_>>(),
            b"234"
        );
        assert_eq!(fs::read(sinks.root.join("api_raw.log"))?[0], b'5');
        Ok(())
    }
}
