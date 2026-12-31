use crate::{
    core::{
        json_parser::{fix_invalid_json_escapes, loads_lenient},
        model_mapper::{json_dumps, truthy, value_text},
        models::{
            primitives::JsonMap,
            provider_messages::{_tc_chunks_to_tool_calls, AIMessage, AIMessageChunk},
            streaming::{ModelRetryAttempted, ModelRetryScheduled},
        },
        ports::events::EventSink,
    },
    infrastructure::persistence::settings_store,
};
use futures::{future::BoxFuture, Stream, StreamExt};
use indexmap::IndexMap;
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashSet, fmt, future::Future, sync::LazyLock, time::Duration};
use tokio::time::{sleep, timeout, Instant};

pub const _RETRY_DELAYS: [f64; 6] = [2., 3., 5., 10., 15., 15.];
pub const _MAX_RETRIES: usize = _RETRY_DELAYS.len() + 1;
pub const _IDLE_ATTEMPT_LIMIT: usize = 3;
pub const _MAX_DELAY: f64 = _RETRY_DELAYS[_RETRY_DELAYS.len() - 1];
pub const _MIN_RETRY_DELAY: f64 = 2.;

pub fn _stream_idle_timeout() -> f64 {
    settings_store::get("stream_idle_timeout", 180.into())
        .as_f64()
        .filter(|v| (1.0..=3600.).contains(v))
        .unwrap_or(180.)
}
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum ErrorKind {
    CancelledError,
    PermanentAPIError,
    RouterRoutesUnavailable,
    ProxyResponseError,
    StreamIdleTimeout,
    StreamIncompleteError,
    RetryableStreamError,
    TransportError,
    ValueError,
    RuntimeError,
    Named(String),
}
#[derive(Clone, Debug, PartialEq)]
pub struct ProviderError {
    pub kind: ErrorKind,
    pub message: String,
    pub status_code: Option<i64>,
    pub headers: JsonMap,
    pub cause: Option<Box<ProviderError>>,
}
impl ProviderError {
    pub fn new(kind: ErrorKind, message: impl Into<String>) -> Self {
        Self {
            kind,
            message: message.into(),
            status_code: None,
            headers: JsonMap::new(),
            cause: None,
        }
    }
    pub fn permanent(message: impl Into<String>) -> Self {
        Self::new(ErrorKind::PermanentAPIError, message)
    }
    pub fn incomplete(message: impl Into<String>) -> Self {
        Self::new(ErrorKind::StreamIncompleteError, message)
    }
    pub fn retryable(status: i64, message: impl Into<String>) -> Self {
        Self {
            status_code: Some(status),
            ..Self::new(ErrorKind::RetryableStreamError, message)
        }
    }
    pub fn with_cause(mut self, cause: Self) -> Self {
        self.cause = Some(Box::new(cause));
        self
    }
    pub fn is_permanent(&self) -> bool {
        matches!(
            self.kind,
            ErrorKind::PermanentAPIError
                | ErrorKind::RouterRoutesUnavailable
                | ErrorKind::CancelledError
        )
    }
    pub fn name(&self) -> String {
        match &self.kind {
            ErrorKind::Named(n) => n.clone(),
            ErrorKind::RetryableStreamError => "_RetryableStreamError".into(),
            kind => format!("{kind:?}"),
        }
    }
}
impl fmt::Display for ProviderError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}
impl std::error::Error for ProviderError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        self.cause.as_deref().map(|e| e as _)
    }
}
impl From<String> for ProviderError {
    fn from(s: String) -> Self {
        Self::new(ErrorKind::ValueError, s)
    }
}
impl From<&str> for ProviderError {
    fn from(s: &str) -> Self {
        Self::from(s.to_owned())
    }
}
impl From<serde_json::Error> for ProviderError {
    fn from(e: serde_json::Error) -> Self {
        Self::from(e.to_string())
    }
}
impl From<reqwest::Error> for ProviderError {
    fn from(e: reqwest::Error) -> Self {
        if e.is_builder() {
            let message = std::error::Error::source(&e).map_or_else(
                || e.to_string(),
                |source| format!("Invalid request: {source}"),
            );
            return Self::new(ErrorKind::PermanentAPIError, message);
        }
        let mut failure = Self::new(
            if e.is_timeout() {
                ErrorKind::Named("ReadTimeout".into())
            } else {
                ErrorKind::TransportError
            },
            e.to_string(),
        );
        let mut current = &mut failure;
        let mut source = std::error::Error::source(&e);
        for _ in 1..6 {
            let Some(error) = source else { break };
            let name = match error.downcast_ref::<std::io::Error>().map(|e| e.kind()) {
                Some(std::io::ErrorKind::ConnectionReset) => {
                    ErrorKind::Named("ConnectionResetError".into())
                }
                Some(_) => ErrorKind::Named("OSError".into()),
                None => ErrorKind::TransportError,
            };
            current = current
                .cause
                .insert(Box::new(Self::new(name, error.to_string())));
            source = error.source();
        }
        failure
    }
}
pub type ProviderResult<T> = Result<T, ProviderError>;
fn retry_after_header(exc: &ProviderError) -> Option<f64> {
    exc.headers
        .iter()
        .find(|(key, _)| key.eq_ignore_ascii_case("retry-after"))
        .and_then(|(_, value)| super::config::number(value))
        .filter(|seconds| seconds.is_finite() && *seconds >= 0.)
}

pub fn _retry_after_seconds(exc: &ProviderError) -> Option<f64> {
    if let Some(delay) = retry_after_header(exc) {
        return Some(delay);
    }
    static RE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)retry[- ]?after["'\s:=]+(\d+(?:\.\d+)?)"#).unwrap());
    RE.captures(&exc.message)?[1].parse().ok()
}
pub fn _backoff_delay(attempt: usize, exc: &ProviderError) -> f64 {
    let backoff = _RETRY_DELAYS[attempt.min(_RETRY_DELAYS.len() - 1)];
    _retry_after_seconds(exc)
        .unwrap_or_default()
        .max(backoff)
        .min(_MAX_DELAY)
}
pub fn _raise_proxy_error(text: &str) -> ProviderResult<()> {
    let low = text.trim().to_lowercase();
    let http = low.contains("http error") && ["502", "503", "524"].iter().any(|c| low.contains(c));
    if low.contains("ask_proxy") && (low.contains("request aborted") || http) {
        return Err(ProviderError::new(ErrorKind::ProxyResponseError, text));
    }
    Ok(())
}
use crate::infrastructure::configuration::logger::_redact_sensitive_text as redact;
pub fn _retry_reason(exc: &ProviderError) -> String {
    std::iter::successors(Some(exc), |v| v.cause.as_deref())
        .take(6)
        .map(|err| {
            let message = redact(&err.message);
            let name = err.name();
            if message.is_empty() {
                name
            } else {
                format!("{name}: {message}")
            }
        })
        .collect::<Vec<_>>()
        .join(" <- ")
}

/// Optional retry callbacks. Text delivery supports backpressure; tool
/// callbacks distinguish a preview from a confirmed call.
pub trait RetryObserver: Send + Sync {
    fn try_on_chunk(&self, text: String) -> BoxFuture<'_, ProviderResult<()>> {
        Box::pin(async move {
            self.on_chunk(text).await;
            Ok(())
        })
    }
    fn on_chunk(&self, _text: String) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
    fn on_tool_chunk(&self, _tools: Vec<JsonMap>) {}
    fn on_reasoning_chunk(&self, _text: String) {}
    fn on_retry_attempt(&self, _attempt: usize, _total: usize, _error: &ProviderError) {}
    fn on_retry(&self) {}
    fn on_diagnostic(&self, _name: &str, _fields: &JsonMap) {}
}
#[derive(Clone, Copy)]
pub struct RetryOptions<'a> {
    pub observer: Option<&'a dyn RetryObserver>,
    pub event_sink: Option<&'a dyn EventSink>,
    pub retry_on_error: bool,
    pub idle_timeout: Option<f64>,
    pub throttle_text: bool,
    pub tool_callback: bool,
    pub backoff: fn(usize, &ProviderError) -> f64,
    pub snapshot_clock: fn() -> Instant,
}
impl Default for RetryOptions<'_> {
    fn default() -> Self {
        Self {
            observer: None,
            event_sink: None,
            retry_on_error: true,
            idle_timeout: None,
            throttle_text: true,
            tool_callback: false,
            backoff: _backoff_delay,
            snapshot_clock: Instant::now,
        }
    }
}
impl RetryOptions<'_> {
    fn diagnostic(&self, name: &str, fields: JsonMap) {
        use crate::infrastructure::configuration::logger;
        if name == "api.request.error" {
            logger::error(name, &fields);
        } else {
            logger::warning(name, &fields);
        }
        if let Some(observer) = self.observer {
            observer.on_diagnostic(name, &fields);
        }
    }

    fn can_retry(&self, error: &ProviderError) -> bool {
        // Do not turn a server delay above our wait budget into an early retry.
        self.retry_on_error
            && !error.is_permanent()
            && retry_after_header(error).is_none_or(|delay| delay <= _MAX_DELAY)
    }

    async fn notify(&self, e: &ProviderError, attempt: usize, limit: usize) {
        let delay = (self.backoff)(attempt, e)
            .max(retry_after_header(e).unwrap_or_default())
            .min(_MAX_DELAY);
        let attempt = attempt + 1;
        let total = limit - 1;
        self.diagnostic(
            "api.request.retry",
            map(json!({"attempt":attempt,"total":total,"reason":_retry_reason(e),"delay":delay})),
        );
        if let Some(sink) = self.event_sink {
            sink.emit(
                &ModelRetryScheduled {
                    attempt: attempt as i64,
                    total: total as i64,
                    error: e.to_string(),
                    error_name: Some(e.name()),
                    delay,
                }
                .into(),
            )
        }
        if let Some(callback) = self.observer {
            callback.on_retry_attempt(attempt, total, e);
            callback.on_retry();
        }
        sleep(Duration::try_from_secs_f64(delay).unwrap_or_default()).await;
        if let Some(sink) = self.event_sink {
            sink.emit(
                &ModelRetryAttempted {
                    attempt: attempt as i64,
                    total: total as i64,
                    error: e.to_string(),
                }
                .into(),
            )
        }
    }
}
pub trait RetryValue {
    fn content_text(&self) -> Option<&str> {
        None
    }
}
impl RetryValue for AIMessage {
    fn content_text(&self) -> Option<&str> {
        self.content.as_str()
    }
}
impl RetryValue for AIMessageChunk {
    fn content_text(&self) -> Option<&str> {
        self.content.as_str()
    }
}
impl RetryValue for String {}
impl RetryValue for &str {}
impl RetryValue for Value {}
impl RetryValue for () {}
impl RetryValue for i64 {}
pub async fn with_throttle_retry<T: RetryValue, F, Fut>(
    mut factory: F,
    options: RetryOptions<'_>,
) -> ProviderResult<T>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = ProviderResult<T>>,
{
    for attempt in 0.._MAX_RETRIES {
        let result = factory().await.and_then(|v| {
            if let Some(text) = v.content_text() {
                _raise_proxy_error(text)?;
            }
            Ok(v)
        });
        let error = match result {
            Ok(value) => return Ok(value),
            Err(e) => e,
        };
        if !options.can_retry(&error) {
            return Err(error);
        }
        if attempt + 1 == _MAX_RETRIES {
            options.diagnostic(
                "api.request.error",
                map(json!({"exception":_retry_reason(&error),"attempts":attempt+1})),
            );
            return Err(error);
        }
        options.notify(&error, attempt, _MAX_RETRIES).await;
    }
    Err(ProviderError::new(
        ErrorKind::RuntimeError,
        "with_throttle_retry: retries exhausted without result",
    ))
}

#[derive(Default, Debug)]
pub struct _StreamTextBuffer {
    buffer: String,
    chars: usize,
}
impl _StreamTextBuffer {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn append(&mut self, piece: &str) {
        let suffix = piece.strip_prefix(self.buffer.as_str()).unwrap_or(piece);
        self.chars += suffix.chars().count();
        self.buffer.push_str(suffix)
    }
    pub fn snapshot(&self) -> String {
        self.buffer.clone()
    }
    pub fn len(&self) -> usize {
        self.chars
    }
    pub fn is_empty(&self) -> bool {
        self.buffer.is_empty()
    }
}
#[derive(Default)]
struct ToolParts {
    id: Value,
    name: Value,
    arguments: String,
    last_offset: usize,
}
const TEXT_INTERVAL: Duration = Duration::from_millis(50);

#[derive(Default)]
struct State {
    text: _StreamTextBuffer,
    reasoning: _StreamTextBuffer,
    text_update: Option<Instant>,
    reasoning_update: Option<Instant>,
    emitted_reasoning: usize,
    tools: IndexMap<i64, ToolParts>,
    confirmed: HashSet<i64>,
    preview_started: bool,
    metadata: JsonMap,
    extra: JsonMap,
    usage: JsonMap,
    direct: Vec<JsonMap>,
    saw_chunk: bool,
    deadline: Option<Instant>,
}
fn index(tool: &JsonMap) -> i64 {
    tool.get("index").and_then(Value::as_i64).unwrap_or(0)
}
fn map(value: Value) -> JsonMap {
    if let Value::Object(m) = value {
        m
    } else {
        JsonMap::new()
    }
}
impl State {
    fn accumulate(&mut self, tools: &[JsonMap]) {
        for tool in tools {
            let slot = self.tools.entry(index(tool)).or_default();
            if !truthy(&slot.id) {
                if let Some(v) = tool.get("id").filter(|v| truthy(v)) {
                    slot.id = v.clone();
                }
            }
            if !truthy(&slot.name) {
                if let Some(v) = tool.get("name").filter(|v| truthy(v)) {
                    slot.name = v.clone();
                }
            }
            let serialized;
            let piece = match tool.get("args") {
                Some(Value::String(s)) if !s.is_empty() => s.as_str(),
                Some(v @ Value::Object(_)) => {
                    serialized = json_dumps(v, false);
                    &serialized
                }
                _ => continue,
            };
            let last = &slot.arguments[slot.last_offset..];
            if last.trim_start().starts_with('{') && piece.starts_with(last) {
                slot.arguments.clear();
            }
            slot.last_offset = slot.arguments.len();
            slot.arguments.push_str(piece);
        }
    }
    fn publish_tools(&mut self, options: &RetryOptions<'_>, indexes: Vec<i64>) {
        let Some(observer) = options.observer.filter(|_| options.tool_callback) else {
            return;
        };
        let mut accepted = Vec::new();
        for index in indexes {
            if self.confirmed.contains(&index) {
                continue;
            }
            let Some(tool) = self.tools.get(&index) else {
                continue;
            };
            if !truthy(&tool.name) || !loads_lenient(&tool.arguments).is_ok_and(|v| v.is_object()) {
                continue;
            }
            self.confirmed.insert(index);
            accepted.push(map(json!({"index":index,"id":tool.id,"name":tool.name,"args":tool.arguments,"confirmed":true})));
        }
        if !accepted.is_empty() {
            observer.on_tool_chunk(accepted);
        }
    }
    fn result(&self, confirmed_only: bool) -> AIMessageChunk {
        let mut result = AIMessageChunk::new(self.text.snapshot());
        if !self.saw_chunk {
            return result;
        }
        let incomplete = self.metadata.get("stream_incomplete").is_some_and(truthy);
        result.tool_call_chunks = self
            .tools
            .iter()
            .filter_map(|(index, slot)| {
                if confirmed_only && !self.confirmed.contains(index) {
                    return None;
                }
                let args = if incomplete {
                    if !loads_lenient(&slot.arguments).is_ok_and(|v| v.is_object()) {
                        return None;
                    }
                    fix_invalid_json_escapes(&slot.arguments)
                } else {
                    slot.arguments.clone()
                };
                Some(map(
                    json!({"index":index,"id":slot.id,"name":slot.name,"args":args}),
                ))
            })
            .collect();
        result.tool_calls = _tc_chunks_to_tool_calls(&result.tool_call_chunks);
        if !confirmed_only && result.tool_calls.is_empty() {
            result.tool_calls = self.direct.clone();
        }
        result.usage_metadata = self.usage.clone();
        result.additional_kwargs = self.extra.clone();
        result.response_metadata = self.metadata.clone();
        if !self.reasoning.is_empty() {
            result
                .additional_kwargs
                .insert("reasoning_content".into(), self.reasoning.snapshot().into());
        }
        result
    }
    fn confirmed_partial(&mut self, error: &ProviderError) -> AIMessageChunk {
        crate::infrastructure::configuration::logger::warning(
            "api.stream.interrupted_after_tools",
            &map(json!({"reason":_retry_reason(error)})),
        );
        self.metadata
            .insert("stream_incomplete".into(), true.into());
        self.metadata
            .insert("stream_error".into(), error.to_string().into());
        self.result(true)
    }
    async fn publish_text(
        &mut self,
        options: &RetryOptions<'_>,
        emitted: &mut usize,
        force: bool,
    ) -> ProviderResult<()> {
        if self.text.len() <= *emitted {
            return Ok(());
        }
        let now = (options.snapshot_clock)();
        if options.throttle_text
            && !force
            && *emitted != 0
            && self
                .text_update
                .is_some_and(|last| now.duration_since(last) < TEXT_INTERVAL)
        {
            return Ok(());
        }
        self.publish_reasoning(options, true);
        *emitted = self.text.len();
        self.text_update = Some(now);
        if let Some(observer) = options.observer {
            observer.try_on_chunk(self.text.snapshot()).await?;
        }
        Ok(())
    }
    fn publish_reasoning(&mut self, options: &RetryOptions<'_>, force: bool) {
        let Some(observer) = options.observer else {
            return;
        };
        if self.reasoning.len() <= self.emitted_reasoning {
            return;
        }
        let now = (options.snapshot_clock)();
        if !force
            && self
                .reasoning_update
                .is_some_and(|last| now.duration_since(last) < TEXT_INTERVAL)
        {
            return;
        }
        observer.on_reasoning_chunk(self.reasoning.snapshot());
        self.emitted_reasoning = self.reasoning.len();
        self.reasoning_update = Some(now);
    }
    async fn consume(
        &mut self,
        chunk: AIMessageChunk,
        options: &RetryOptions<'_>,
        emitted: &mut usize,
    ) -> ProviderResult<()> {
        self.saw_chunk = true;
        let chunk = chunk.0;
        for (k, v) in chunk.additional_kwargs {
            if k != "reasoning_content" {
                self.extra.insert(k, v);
            } else if let Some(piece) = v.as_str().filter(|s| !s.is_empty()) {
                self.reasoning.append(piece);
                self.publish_reasoning(options, false);
            }
        }

        let text = match chunk.content {
            Value::String(text) => text,
            Value::Array(parts) => parts
                .iter()
                .filter_map(|p| p.as_str().or_else(|| p["text"].as_str()))
                .collect(),
            other => value_text(&other),
        };
        if !text.is_empty() {
            self.text.append(&text);
        }

        let mut chunks = chunk.tool_call_chunks;
        let has_tools = !chunks.is_empty() || !chunk.tool_calls.is_empty();
        self.publish_text(options, emitted, has_tools).await?;
        if !chunks.is_empty() {
            self.publish_reasoning(options, true);
            self.accumulate(&chunks);
            if let Some(observer) = options.observer.filter(|_| options.tool_callback) {
                // Capture confirmation before reusing the owned deltas as
                // previews. The preview must still arrive before confirmation.
                let mut completed = vec![];
                for tool in &mut chunks {
                    let idx = index(tool);
                    completed.extend(self.tools.keys().filter(|&&key| key < idx).copied());
                    if tool.get("confirmed").is_some_and(truthy) {
                        completed.push(idx);
                    }
                    tool.insert("confirmed".into(), false.into());
                }
                chunks[0].insert("reset".into(), (!self.preview_started).into());
                observer.on_tool_chunk(chunks);
                self.preview_started = true;
                self.publish_tools(options, completed);
            }
        }
        if !chunk.tool_calls.is_empty() {
            self.direct = chunk.tool_calls;
        }
        if self.deadline.is_none()
            && (chunk
                .response_metadata
                .get("stream_complete")
                .is_some_and(truthy)
                || chunk
                    .response_metadata
                    .get("finish_reason")
                    .is_some_and(|v| !v.is_null()))
        {
            self.deadline = Some(Instant::now() + Duration::from_secs(1));
        }
        self.metadata.extend(chunk.response_metadata);
        if !chunk.usage_metadata.is_empty() {
            self.usage = chunk.usage_metadata;
        }
        Ok(())
    }
}
fn store_longest(best: &mut Option<AIMessageChunk>, candidate: AIMessageChunk) {
    let len = |c: &AIMessageChunk| c.content.as_str().unwrap_or_default().chars().count();
    if best.as_ref().is_none_or(|old| len(&candidate) > len(old)) {
        *best = Some(candidate);
    }
}
fn has_calls(chunk: &AIMessageChunk) -> bool {
    !chunk.tool_calls.is_empty() || !chunk.tool_call_chunks.is_empty()
}

/// Keep independent accumulators per attempt. Once calls have been confirmed to
/// a consumer, never replay them even when a transport error follows.
pub async fn stream_with_throttle_retry<F, S>(
    mut factory: F,
    options: RetryOptions<'_>,
) -> ProviderResult<AIMessageChunk>
where
    F: FnMut() -> S,
    S: Stream<Item = ProviderResult<AIMessageChunk>>,
{
    let idle_timeout = options.idle_timeout.unwrap_or_else(_stream_idle_timeout);
    let idle = Duration::try_from_secs_f64(idle_timeout).unwrap_or_default();
    let mut emitted = 0;
    let mut best = None;
    for attempt in 0.._MAX_RETRIES {
        let mut state = State::default();
        let mut stream = Box::pin(factory());
        let mut stream_idle = false;
        let mut error = loop {
            let wait = state
                .deadline
                .map(|end| idle.min(end.saturating_duration_since(Instant::now())))
                .unwrap_or(idle);
            let next = timeout(wait, stream.next());
            tokio::pin!(next);
            let pending = state.text_update.filter(|_| state.text.len() > emitted);
            let result = if let Some(last) = pending {
                let elapsed = (options.snapshot_clock)().duration_since(last);
                match timeout(TEXT_INTERVAL.saturating_sub(elapsed), &mut next).await {
                    Ok(result) => result,
                    Err(_) => {
                        if let Err(e) = state.publish_text(&options, &mut emitted, true).await {
                            break Some(e);
                        }
                        next.await
                    }
                }
            } else {
                next.await
            };
            match result {
                Ok(Some(Ok(chunk))) => {
                    if let Err(e) = state.consume(chunk, &options, &mut emitted).await {
                        break Some(e);
                    }
                }
                Ok(Some(Err(e))) => break Some(e),
                Ok(None) => break None,
                Err(_) => {
                    stream_idle = state.deadline.is_none();
                    break None;
                }
            }
        };
        drop(stream);
        if let Err(e) = state.publish_text(&options, &mut emitted, true).await {
            error = Some(e);
        }
        state.publish_reasoning(&options, true);
        if stream_idle {
            if !state.saw_chunk {
                error = Some(ProviderError::new(
                    ErrorKind::StreamIdleTimeout,
                    format!("API stream stalled: no chunks for {idle_timeout:.0}s"),
                ));
            } else {
                state
                    .metadata
                    .insert("stream_incomplete".into(), true.into());
                log::warn!("API stream idle for {idle_timeout:.1}s after partial response");
            }
        }
        if error.is_none() {
            let result = state.result(false);
            if let Err(e) = _raise_proxy_error(result.content.as_str().unwrap_or_default()) {
                error = Some(e);
            } else if !state.metadata.get("stream_incomplete").is_some_and(truthy) {
                if state.tools.is_empty() && !state.direct.is_empty() {
                    let direct:Vec<_>=state.direct.iter().enumerate().map(|(i,call)|map(json!({"index":i,"id":call.get("id"),"name":call.get("name"),"args":call.get("args")}))).collect();
                    state.accumulate(&direct);
                }
                state.publish_tools(&options, state.tools.keys().copied().collect());
                return Ok(result);
            } else if !state.confirmed.is_empty() {
                return Ok(state.confirmed_partial(&ProviderError::incomplete(
                    "API stream ended after completed tool calls",
                )));
            } else if !options.retry_on_error {
                return Err(ProviderError::incomplete(
                    "API stream ended without a terminal event",
                ));
            } else if has_calls(&result) {
                log::warn!("Discarding unconfirmed streamed tool calls");
                if attempt + 1 == _MAX_RETRIES {
                    error = Some(ProviderError::incomplete(
                        "API stream ended without confirming tool calls",
                    ));
                } else {
                    options
                        .notify(
                            &ProviderError::incomplete("API stream ended before tool confirmation"),
                            attempt,
                            _MAX_RETRIES,
                        )
                        .await;
                    continue;
                }
            } else {
                store_longest(&mut best, result);
                if attempt + 1 == _MAX_RETRIES {
                    if best.as_ref().is_some_and(|chunk| !has_calls(chunk)) {
                        return Ok(best.unwrap());
                    }
                    error = Some(ProviderError::incomplete(
                        "API stream retries exhausted before tool confirmation",
                    ));
                } else {
                    options
                        .notify(
                            &ProviderError::incomplete("API stream ended without a terminal event"),
                            attempt,
                            _MAX_RETRIES,
                        )
                        .await;
                    continue;
                }
            }
        }
        let error = error.expect("stream ended without a result or error");
        if error.kind == ErrorKind::CancelledError {
            return Err(error);
        }
        if !state.confirmed.is_empty() {
            return Ok(state.confirmed_partial(&error));
        }
        // A transient status after visible output is not a failed initial
        // request. Replaying could mix two different responses in one stream.
        let partial = !state.text.is_empty() || !state.reasoning.is_empty();
        let interrupted = match &error.kind {
            ErrorKind::RetryableStreamError | ErrorKind::TransportError => true,
            ErrorKind::Named(name) => matches!(name.as_str(), "ReadTimeout" | "TimeoutError"),
            _ => false,
        };
        if !options.can_retry(&error) || (partial && interrupted) {
            return Err(error);
        }
        if state.saw_chunk && error.kind != ErrorKind::ProxyResponseError {
            state
                .metadata
                .insert("stream_incomplete".into(), true.into());
            store_longest(&mut best, state.result(false));
        }
        let limit = if error.kind == ErrorKind::StreamIdleTimeout {
            _IDLE_ATTEMPT_LIMIT
        } else {
            _MAX_RETRIES
        };
        if attempt + 1 < limit {
            options.notify(&error, attempt, limit).await;
            continue;
        }
        if let Some(partial) = best.filter(|c| !has_calls(c)) {
            options.diagnostic(
                "api.stream.retries_exhausted_partial",
                map(json!({"reason":_retry_reason(&error),"attempts":attempt+1})),
            );
            return Ok(partial);
        }
        options.diagnostic(
            "api.request.error",
            map(json!({"exception":_retry_reason(&error),"attempts":attempt+1})),
        );
        return Err(error);
    }
    Err(ProviderError::incomplete(
        "API stream retries exhausted before tool confirmation",
    ))
}
