use super::{
    _retry::{ErrorKind, ProviderError, ProviderResult},
    config::{number, ApiConfiguration},
    model_catalog::get_pricing,
    sse::{Decoder, Event, ParseJson},
    stream_response::finalize_openai_chat_stream,
    tool_schemas::project_tools,
};
use crate::infrastructure::configuration::logger::{api_raw_enabled, log_api_raw};
use crate::{
    application::model_request_scope::{current_model_request_scope, network_timeout},
    core::{
        json_parser::{decode_error_text, loads_bytes_strict, loads_lenient, loads_strict},
        model_mapper::{float_text, json_dumps, truthy, value_repr, value_text},
        models::{
            primitives::JsonMap,
            provider_messages::{AIMessage, AIMessageChunk, BaseMessage},
            providers::{ModelCapabilities, PromptCacheCapability},
            usage::int_value,
        },
    },
};
use async_stream::try_stream;
use futures::{future::BoxFuture, stream::BoxStream, StreamExt};
use indexmap::IndexMap;
use parking_lot::{Mutex, RwLock};
use reqwest::{Client, Response};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fmt::Write,
    sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    sync::{OwnedSemaphorePermit, Semaphore},
    time::{sleep, timeout, Instant},
};

pub type ChunkStream = BoxStream<'static, ProviderResult<AIMessageChunk>>;
pub type Headers = IndexMap<String, String>;
pub type RawFinalizer = Arc<dyn Fn(&[Value]) -> Value + Send + Sync>;

struct RawStreamCapture {
    events: Option<Vec<Value>>,
    finalize: RawFinalizer,
    terminal: bool,
}
impl RawStreamCapture {
    fn new(enabled: bool, finalize: RawFinalizer) -> Self {
        Self {
            events: enabled.then(Vec::new),
            finalize,
            terminal: false,
        }
    }
    fn log(&mut self) {
        if let Some(events) = self.events.take() {
            log_api_raw(&(self.finalize)(&events), None);
        }
    }
}
impl Drop for RawStreamCapture {
    fn drop(&mut self) {
        // A native inline finish may cancel its consumer as soon as it sees
        // the terminal choice, before the SSE [DONE] frame is polled.
        if self.terminal && !std::thread::panicking() {
            self.log();
        }
    }
}
pub const _SUPPORTED_PROXY_SCHEMES: [&str; 4] = ["http://", "https://", "socks5://", "socks5h://"];
pub const _RETRYABLE_STATUS_CODES: [i64; 8] = [429, 500, 502, 503, 504, 520, 524, 529];
pub const _CREDENTIAL_ROTATE_STATUS_CODES: [i64; 2] = [402, 429];

pub fn normalize_proxy_url(proxy: &str) -> Result<String, String> {
    let value = proxy.trim();
    let lowered = value.to_ascii_lowercase();
    if lowered.starts_with("socks://") {
        return Ok(format!("socks5h://{}", &value[8..]));
    }
    if value.is_empty()
        || _SUPPORTED_PROXY_SCHEMES
            .iter()
            .any(|s| lowered.starts_with(s))
    {
        return Ok(value.into());
    }
    Err(format!(
        "Invalid proxy URL: supported schemes are {}",
        _SUPPORTED_PROXY_SCHEMES.join(", ")
    ))
}
pub fn _format_api_error(provider: &str, code: i64, body: &str, content_type: &str) -> String {
    let text = body.trim();
    let low = text.to_lowercase();
    let html = content_type.to_ascii_lowercase().contains("text/html")
        || low.starts_with("<!doctype html")
        || low.starts_with("<html");
    let detail = if html {
        if low.contains("cloudflare") || low.contains("cf-error") {
            let mut msg = String::from("Cloudflare returned an HTML error page");
            if let Some((_, tail)) = text.split_once("Cloudflare Ray ID:") {
                let ray = tail
                    .split("</")
                    .next()
                    .unwrap_or_default()
                    .replace("<strong class=\"font-semibold\">", "")
                    .replace("</strong>", "")
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                if !ray.is_empty() {
                    let _ = write!(msg, " (Ray ID: {ray})");
                }
            }
            if (500..=599).contains(&code) {
                msg.push_str("; the upstream host is failing, try again later");
            }
            msg
        } else {
            "server returned HTML instead of JSON/SSE; check base_url/path".into()
        }
    } else if let Some((i, _)) = text.char_indices().nth(1000) {
        format!("{}...", text[..i].trim_end())
    } else {
        text.into()
    };
    format!("{provider} API Error {code}: {detail}")
}
pub(crate) fn retryable(code: i64) -> bool {
    _RETRYABLE_STATUS_CODES.contains(&code) || _CREDENTIAL_ROTATE_STATUS_CODES.contains(&code)
}
pub(crate) fn map(v: Value) -> JsonMap {
    if let Value::Object(object) = v {
        object
    } else {
        JsonMap::new()
    }
}
pub(crate) fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub(crate) fn or(v: &Value, fallback: impl Into<Value>) -> Value {
    if truthy(v) {
        v.clone()
    } else {
        fallback.into()
    }
}
pub(crate) fn get(data: &JsonMap, key: &str) -> Value {
    data.get(key).cloned().unwrap_or_default()
}
pub(crate) fn json_ascii(v: &Value) -> String {
    let json = json_dumps(v, false);
    if json.as_bytes().iter().all(|&b| b <= 0x7e) {
        return json;
    }
    let mut out = String::with_capacity(json.len());
    for c in json.chars() {
        if c <= '\u{7e}' {
            out.push(c);
        } else {
            for unit in c.encode_utf16(&mut [0; 2]) {
                let _ = write!(out, "\\u{unit:04x}");
            }
        }
    }
    out
}
pub(crate) fn tools_for(options: &JsonMap, model: &str) -> Vec<JsonMap> {
    let tools: Vec<_> = options
        .get("tools")
        .map(array)
        .unwrap_or_default()
        .iter()
        .filter_map(|v| v.as_object().cloned())
        .collect();
    project_tools(tools, model)
}
pub(crate) fn reasoning(message: &Value) -> Value {
    or(&message["reasoning_content"], or(&message["reasoning"], ""))
}
pub(crate) fn duration(seconds: f64) -> Duration {
    Duration::try_from_secs_f64(seconds).unwrap_or_default()
}

struct HttpPool {
    client: Client,
    slots: Arc<Semaphore>,
}
impl HttpPool {
    fn new(proxy: &str) -> ProviderResult<Self> {
        let mut builder = Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .pool_max_idle_per_host(2)
            .pool_idle_timeout(Duration::from_secs(5))
            .connect_timeout(duration(network_timeout(30.)));
        if !proxy.is_empty() {
            builder = builder.proxy(reqwest::Proxy::all(proxy)?);
        }
        Ok(Self {
            client: builder.build()?,
            slots: Arc::new(Semaphore::new(5)),
        })
    }
}
/// Hold the server connection slot until the body finishes or is dropped.
pub(crate) struct HttpBody {
    pub response: Response,
    read_timeout: Duration,
    _slot: OwnedSemaphorePermit,
}
fn read_timeout() -> ProviderError {
    ProviderError::new(ErrorKind::Named("ReadTimeout".into()), "")
}

fn response_json(raw: &[u8]) -> ProviderResult<Value> {
    loads_bytes_strict(raw).map_err(|error| {
        if error.is_data() {
            return ProviderError::from(error);
        }
        let utf8 = raw.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(raw);
        let message = match std::str::from_utf8(utf8) {
            Ok(text) => decode_error_text(text, &error),
            Err(_) => error.to_string(),
        };
        ProviderError::new(ErrorKind::Named("JSONDecodeError".into()), message)
    })
}

fn response_error_text(raw: &[u8], streaming: bool) -> String {
    if streaming {
        // The streaming path explicitly uses decode(errors="ignore"). Do not
        // remove actual U+FFFD characters that were present on the wire.
        raw.utf8_chunks().map(|chunk| chunk.valid()).collect()
    } else {
        String::from_utf8_lossy(raw).into_owned()
    }
}
// Only retain the parsed delay, never arbitrary server headers or cookies.
fn retry_after_seconds(value: &str) -> Option<u64> {
    let value = value.trim();
    if !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit()) {
        // Even an overflowing delay is a request to wait, not to retry early.
        return Some(value.parse().unwrap_or(u64::MAX));
    }
    let deadline = chrono::DateTime::parse_from_rfc2822(value).ok()?;
    Some((deadline.timestamp() - chrono::Utc::now().timestamp()).max(0) as u64)
}

pub(super) fn http_failure(response: &Response, message: String, retryable: bool) -> ProviderError {
    if !retryable {
        return ProviderError::permanent(message);
    }
    let status = i64::from(response.status().as_u16());
    let mut error = ProviderError::retryable(status, message);
    let delay = response
        .headers()
        .get_all(reqwest::header::RETRY_AFTER)
        .iter()
        .filter_map(|value| retry_after_seconds(value.to_str().ok()?))
        .max();
    if let Some(seconds) = delay {
        error.headers.insert("retry-after".into(), seconds.into());
    }
    error
}

impl HttpBody {
    fn header(&self, name: &str) -> &str {
        self.response
            .headers()
            .get(name)
            .and_then(|v| v.to_str().ok())
            .unwrap_or_default()
    }
    async fn chunk(&mut self) -> ProviderResult<Option<impl AsRef<[u8]>>> {
        Ok(timeout(self.read_timeout, self.response.chunk())
            .await
            .map_err(|_| read_timeout())??)
    }
    pub(crate) async fn bytes(&mut self) -> ProviderResult<Vec<u8>> {
        let mut bytes = Vec::new();
        while let Some(chunk) = self.chunk().await? {
            bytes.extend_from_slice(chunk.as_ref());
        }
        Ok(bytes)
    }
    pub(crate) async fn json(&mut self) -> ProviderResult<Value> {
        response_json(&self.bytes().await?)
    }
    pub(super) fn sse(&mut self, parse: ParseJson) -> BoxStream<'_, ProviderResult<Event>> {
        Box::pin(try_stream! {
            let mut decoder = Decoder::new(parse);
            while let Some(bytes) = self.chunk().await? {
                for event in decoder.feed(bytes.as_ref()) {
                    yield event?;
                }
            }
            decoder.finish()?;
        })
    }
}
pub(crate) async fn _finish_http_body(body: &mut HttpBody) {
    if current_model_request_scope().is_none()
        || body.header("connection").eq_ignore_ascii_case("close")
        || !(body.response.headers().contains_key("content-length")
            || body.response.headers().contains_key("transfer-encoding"))
    {
        return;
    }
    let drain = async {
        while body.chunk().await?.is_some() {}
        Ok::<_, ProviderError>(())
    };
    if !matches!(timeout(Duration::from_secs(1), drain).await, Ok(Ok(()))) {
        log::debug!("Completed SSE stream could not release a reusable connection");
    }
}

/// A fork of a provider keeps its network, session and throttling resources,
/// but owns an independent request-local credential cursor and route selection.
pub trait Provider: Send + Sync {
    fn base(&self) -> &BaseProvider;
    fn base_mut(&mut self) -> &mut BaseProvider;
    fn pin_credentials(&mut self, credentials: Vec<Value>, _requires_auth: bool) {
        let base = self.base_mut();
        *base._api_credentials.write() = credentials;
        base._credentials_pinned = true;
    }
    fn fork(&self) -> Arc<dyn Provider>;
    fn fork_with_routing(
        &self,
        _state: Option<crate::core::models::request::SharedRoutingState>,
    ) -> Arc<dyn Provider> {
        self.fork()
    }
    fn selected_model(&self) -> String {
        self.base().model.clone()
    }
    fn selected_provider_id(&self) -> String {
        self.base()._provider_id.clone()
    }
    fn router_id(&self) -> Option<&str> {
        None
    }
    fn model_capabilities(&self) -> ModelCapabilities {
        self.base().model_capabilities()
    }
    fn try_model_capabilities(&self) -> ProviderResult<ModelCapabilities> {
        Ok(self.model_capabilities())
    }
    fn cache_cost_factors(&self) -> (f64, f64) {
        self.base().cache_cost_factors()
    }
    fn spend_usage(&self, usage: &JsonMap) -> ProviderResult<()> {
        self.base().spend_usage(usage)
    }
    fn refresh_credentials(&self) {
        self.base().refresh_credentials();
    }
    fn _get_headers(&self) -> Headers {
        self.base()._get_headers()
    }
    fn _build_params(&self, kwargs: &JsonMap) -> JsonMap {
        self.base()._build_params(kwargs)
    }
    fn _build_request_url(&self) -> String {
        self.base()._api_url.clone()
    }
    fn prepare(&self, messages: &[BaseMessage], kwargs: &JsonMap, streaming: bool) -> JsonMap {
        self.refresh_credentials();
        let base = self.base();
        let mut params = self._build_params(kwargs);
        params.insert(
            "messages".into(),
            Value::Array(base._convert_messages(messages)),
        );
        if streaming {
            params.insert("stream".into(), true.into());
            params.insert("stream_options".into(), json!({"include_usage":true}));
            if let Some(stop) = kwargs.get("stop").filter(|v| truthy(v)) {
                params.insert("stop".into(), stop.clone());
            }
        }
        if kwargs.get("tools").is_some_and(truthy) {
            let tools = tools_for(kwargs, &base.model);
            params.insert(
                "tools".into(),
                Value::Array(tools.into_iter().map(Value::Object).collect()),
            );
            params.insert(
                "tool_choice".into(),
                kwargs
                    .get("tool_choice")
                    .cloned()
                    .unwrap_or_else(|| json!("auto")),
            );
        }
        base._apply_openai_compatible_cache_control(&mut params);
        params
    }
    fn ainvoke(
        &self,
        messages: &[BaseMessage],
        kwargs: &JsonMap,
    ) -> BoxFuture<'static, ProviderResult<AIMessage>> {
        let params = self.prepare(messages, kwargs, false);
        let base = self.base().clone();
        let url = self._build_request_url();
        let headers = self._get_headers();
        Box::pin(async move { base._http_post(params, &url, headers).await })
    }
    fn astream(&self, messages: &[BaseMessage], kwargs: &JsonMap) -> ChunkStream {
        let params = self.prepare(messages, kwargs, true);
        self.base()
            ._astream_attempt(params, self._build_request_url(), self._get_headers())
    }
}
#[derive(Clone)]
pub struct BaseProvider {
    pub configuration: Option<Arc<ApiConfiguration>>,
    pub model: String,
    pub temperature: Option<f64>,
    pub max_tokens: Option<i64>,
    pub timeout: i64,
    pub streaming: bool,
    pub reasoning_effort: Option<String>,
    pub pro: bool,
    pub fast: bool,
    pub thinking: Option<bool>,
    pub _api_url: String,
    pub _provider_name: String,
    pub _provider_id: String,
    pub _proxy: String,
    pub _api_credentials: Arc<RwLock<Vec<Value>>>,
    pub _credentials_pinned: bool,
    credential_index: Arc<AtomicUsize>,
    pub _prompt_cache_enabled: bool,
    request_timestamps: Arc<Mutex<HashMap<usize, Vec<Instant>>>>,
    pub _cache_creation_factor: f64,
    pub _cache_read_factor: f64,
}
impl Default for BaseProvider {
    fn default() -> Self {
        Self {
            configuration: None,
            model: String::new(),
            temperature: None,
            max_tokens: None,
            timeout: 120,
            streaming: true,
            reasoning_effort: None,
            pro: false,
            fast: false,
            thinking: None,
            _api_url: String::new(),
            _provider_name: "Provider".into(),
            _provider_id: String::new(),
            _proxy: String::new(),
            _api_credentials: Default::default(),
            _credentials_pinned: false,
            credential_index: Default::default(),
            _prompt_cache_enabled: false,
            request_timestamps: Default::default(),
            _cache_creation_factor: 1.25,
            _cache_read_factor: 0.1,
        }
    }
}
impl Provider for BaseProvider {
    fn base_mut(&mut self) -> &mut BaseProvider {
        self
    }
    fn base(&self) -> &BaseProvider {
        self
    }
    fn fork(&self) -> Arc<dyn Provider> {
        Arc::new(self.request_copy())
    }
}
impl BaseProvider {
    pub fn new(model: impl Into<String>) -> Self {
        Self {
            model: model.into(),
            ..Self::default()
        }
    }
    pub fn request_copy(&self) -> Self {
        Self {
            credential_index: Arc::new(AtomicUsize::new(self._credential_index())),
            ..self.clone()
        }
    }
    pub fn apply_options(&mut self, options: &JsonMap) {
        self.temperature = options.get("temperature").and_then(number);
        self.max_tokens = options.get("max_tokens").and_then(int_value);
        self.reasoning_effort = options
            .get("reasoning_effort")
            .and_then(Value::as_str)
            .map(str::to_owned);
        self.pro = options.get("pro").is_some_and(truthy);
        self.fast = options.get("fast").is_some_and(truthy);
        self.thinking = options.get("thinking").and_then(Value::as_bool);
    }
    pub fn _calc_timeout(&self, params: &JsonMap, base: i64) -> f64 {
        if self.timeout >= 300 || base >= 300 {
            return network_timeout(300.);
        }
        let mut pending: Vec<&Value> = params
            .get("messages")
            .map(array)
            .unwrap_or_default()
            .iter()
            .collect();
        let mut chars = 0i64;
        while base + chars / 1000 < 300 {
            let Some(v) = pending.pop() else { break };
            match v {
                Value::String(s) => chars += s.chars().count() as i64,
                Value::Object(m) => {
                    chars += m.keys().map(|k| k.chars().count() as i64).sum::<i64>();
                    pending.extend(m.values());
                }
                Value::Array(a) => pending.extend(a),
                other => chars += value_text(other).chars().count() as i64,
            }
        }
        network_timeout((base + chars / 1000).max(self.timeout).min(300) as f64)
    }
    pub fn _credential_index(&self) -> usize {
        self.credential_index.load(Ordering::Acquire)
    }
    pub fn set_credential_index(&self, index: usize) {
        self.credential_index.store(index, Ordering::Release)
    }
    pub fn refresh_credentials(&self) {
        if !self._provider_id.is_empty() && !self._credentials_pinned {
            if let Some(c) = &self.configuration {
                *self._api_credentials.write() = c.get_api_credentials(&self._provider_id);
            }
        }
    }
    pub fn _get_api_key(&self) -> String {
        let credentials = self._api_credentials.read();
        if credentials.is_empty() {
            return String::new();
        }
        credentials[self._credential_index() % credentials.len()]["key"]
            .as_str()
            .unwrap_or_default()
            .into()
    }
    pub fn _get_proxy(&self) -> String {
        let credentials = self._api_credentials.read();
        if !credentials.is_empty() {
            if let Some(s) = credentials[self._credential_index() % credentials.len()]["proxy"]
                .as_str()
                .filter(|s| !s.is_empty())
            {
                return s.into();
            }
        }
        self._proxy.clone()
    }
    pub fn _main_credential_index(&self) -> usize {
        self._api_credentials
            .read()
            .iter()
            .position(|v| truthy(&v["main"]))
            .unwrap_or_default()
    }
    pub fn _reset_api_credential_index(&self) {
        if !self._api_credentials.read().is_empty() {
            self.set_credential_index(self._main_credential_index())
        }
    }
    pub fn _rotate_api_credential(&self, reason: &str) {
        let count = self._api_credentials.read().len();
        if count <= 1 {
            return;
        }
        let index = (self._credential_index() % count + 1) % count;
        self.set_credential_index(index);
        log::warn!(
            "{} rotating API key | reason={reason} | key={}/{count}",
            self._provider_name,
            index + 1
        );
    }
    pub async fn _throttle_rpm(&self) {
        let (index, count, rpm) = {
            let records = self._api_credentials.read();
            let count = records.len();
            if count == 0 {
                return;
            }
            let i = self._credential_index() % count;
            (i, count, number(&records[i]["rpm"]).unwrap_or(0.))
        };
        if !rpm.is_finite() || rpm <= 0. {
            return;
        }
        let now = Instant::now();
        let scheduled = {
            let mut map = self.request_timestamps.lock();
            let stamps = map.entry(index).or_default();
            stamps.retain(|&t| now.saturating_duration_since(t) < Duration::from_secs(60));
            let next = stamps
                .last()
                .and_then(|t| t.checked_add(duration(60. / rpm)))
                .unwrap_or(now)
                .max(now);
            stamps.push(next);
            next
        };
        let delay = scheduled.saturating_duration_since(now);
        if !delay.is_zero() {
            log::info!(
                "{} rpm limit {rpm}/min | key={}/{count} | wait {:.1}s",
                self._provider_name,
                index + 1,
                delay.as_secs_f64()
            );
            sleep(delay).await;
        }
    }
    pub fn cache_cost_factors(&self) -> (f64, f64) {
        (self._cache_creation_factor, self._cache_read_factor)
    }
    pub fn _usage_cost(&self, usage: &JsonMap) -> ProviderResult<f64> {
        let read = |a: &str, b: &str| -> ProviderResult<f64> {
            match usage
                .get(a)
                .filter(|v| truthy(v))
                .or_else(|| usage.get(b).filter(|v| truthy(v)))
            {
                Some(v) => number(v).ok_or_else(|| {
                    if v.is_array() || v.is_object() {
                        let kind = if v.is_array() { "list" } else { "dict" };
                        return ProviderError::new(
                            ErrorKind::Named("TypeError".into()),
                            format!(
                                "float() argument must be a string or a real number, not '{kind}'"
                            ),
                        );
                    }
                    ProviderError::from(format!(
                        "could not convert string to float: {}",
                        value_repr(v)
                    ))
                }),
                None => Ok(0.),
            }
        };
        let input = read("input_tokens", "input")?;
        let output = read("output_tokens", "output")?;
        let cache = read("cache_read_input_tokens", "cache_read")?;
        let creation = read("cache_creation_input_tokens", "cache_creation")?;
        let cached = cache + creation;
        if cached > input {
            return Err(format!(
                "Cache tokens ({}) exceed input tokens ({})",
                float_text(cached),
                float_text(input)
            )
            .into());
        }
        let providers = self
            .configuration
            .as_ref()
            .map(|c| c.list_api_configs())
            .unwrap_or_default();
        let (in_price, out_price) = providers
            .iter()
            .find(|provider| provider["id"] == self._provider_id)
            .and_then(|provider| provider["models"].as_array())
            .and_then(|models| models.iter().find(|model| model["id"] == self.model))
            .map(|model| {
                (
                    model["input_price"].as_f64().unwrap_or_default(),
                    model["output_price"].as_f64().unwrap_or_default(),
                )
            })
            .filter(|rates| *rates != (0., 0.))
            .unwrap_or_else(|| get_pricing(&self.model, &[]));
        let input_cost = (input - cached
            + creation * self._cache_creation_factor
            + cache * self._cache_read_factor)
            * in_price;
        Ok((input_cost + output * out_price) / 1_000_000.)
    }
    pub fn spend_usage(&self, usage: &JsonMap) -> ProviderResult<()> {
        if self._api_credentials.read().is_empty() {
            return Ok(());
        }
        let cost = self._usage_cost(usage)?;
        let Some(config) = self.configuration.as_ref() else {
            return Ok(());
        };
        let key = self._get_api_key();
        if let Some(balance) = config.spend_api_credential(&self._provider_id, &key, cost)? {
            let mut entries = self._api_credentials.write();
            let len = entries.len();
            if len > 0 {
                let i = self._credential_index() % len;
                if entries[i]["key"] == key {
                    entries[i]["balance"] = balance.into();
                }
                log::info!(
                    "{} balance −{cost:.2}$ → {balance:.2}$ (key {}/{len})",
                    self._provider_name,
                    i + 1
                );
            }
        }
        Ok(())
    }
    pub fn _get_headers(&self) -> Headers {
        Headers::from([
            (
                "Authorization".into(),
                format!("Bearer {}", self._get_api_key()),
            ),
            ("Content-Type".into(), "application/json".into()),
        ])
    }
    pub fn _build_params(&self, kwargs: &JsonMap) -> JsonMap {
        self.build_params(kwargs, Value::Null)
    }
    pub(crate) fn build_params(&self, kwargs: &JsonMap, persistent_effort: Value) -> JsonMap {
        let mut params = map(json!({"model":self.model}));
        let arg = |k: &str, default: Value| kwargs.get(k).cloned().unwrap_or(default);
        for (k, v) in [
            ("temperature", json!(self.temperature)),
            ("max_tokens", json!(self.max_tokens)),
        ] {
            let value = arg(k, v);
            if !value.is_null() {
                params.insert(k.into(), value);
            }
        }
        let mut effort = arg("reasoning_effort", json!(self.reasoning_effort));
        if effort == "default" {
            effort = Value::Null;
        } else if effort == "persistent" {
            effort = persistent_effort;
        }
        if truthy(&arg("pro", self.pro.into())) {
            let mut reasoning = json!({"mode":"pro"});
            if truthy(&effort) {
                reasoning["effort"] = effort;
            }
            params.insert("reasoning".into(), reasoning);
        } else if truthy(&effort) {
            params.insert("reasoning_effort".into(), effort);
        }
        if truthy(&arg("fast", self.fast.into())) {
            params.insert("service_tier".into(), json!("priority"));
        }
        let thinking = arg("thinking", json!(self.thinking));
        if !thinking.is_null() {
            params.insert(
                "chat_template_kwargs".into(),
                json!({"enable_thinking":thinking}),
            );
        }
        if let Some(format) = kwargs.get("response_format").filter(|v| !v.is_null()) {
            params.insert("response_format".into(), format.clone());
        }
        params
    }
    pub fn model_capabilities(&self) -> ModelCapabilities {
        ModelCapabilities {
            prompt_cache: if self._uses_anthropic_cache_control() {
                PromptCacheCapability::EXPLICIT
            } else {
                PromptCacheCapability::NONE
            },
            ..Default::default()
        }
    }
    pub fn _uses_anthropic_cache_control(&self) -> bool {
        self._prompt_cache_enabled
    }
    pub fn _as_text_blocks(value: &Value) -> Vec<Value> {
        if let Some(parts) = value.as_array() {
            parts.iter().filter_map(|part|match part{
                Value::String(s)if !s.is_empty()=>Some(json!({"type":"text","text":s})),
                Value::Object(_)if part["type"]=="text"=>Some(json!({"type":"text","text":part.get("text").cloned().unwrap_or_else(||json!(""))})),
                Value::Object(_)=>Some(part.clone()),_=>None,
            }).collect()
        } else {
            vec![
                json!({"type":"text","text":if value.is_null(){String::new()}else{value_text(value)}}),
            ]
        }
    }
    pub fn _apply_openai_compatible_cache_control(&self, params: &mut JsonMap) {
        if !self._uses_anthropic_cache_control() {
            return;
        }
        let Some(messages) = params
            .get_mut("messages")
            .and_then(Value::as_array_mut)
            .filter(|a| !a.is_empty())
        else {
            return;
        };
        let mark = |message: &mut Value| {
            let mut blocks = Self::_as_text_blocks(&message["content"]);
            let Some(last) = blocks.last_mut() else {
                return false;
            };
            last["cache_control"] = json!({"type":"ephemeral"});
            message["content"] = Value::Array(blocks);
            true
        };
        let mut marked = 0;
        for message in &mut *messages {
            if message["role"] == "system" && mark(message) {
                marked += 1;
                break;
            }
        }
        let end = messages.len().saturating_sub(2);
        for message in messages[..end].iter_mut().rev() {
            if marked >= 4 {
                break;
            }
            if message.is_object() && message["role"] != "system" && mark(message) {
                marked += 1;
            }
        }
        if marked < 4 {
            let message = messages.last_mut().unwrap();
            if message.is_object() && message["role"] != "system" {
                mark(message);
            }
        }
    }
    pub fn _convert_usage(usage: &Value) -> JsonMap {
        if !usage.is_object() {
            return JsonMap::new();
        }
        let input_details = or(&usage["prompt_tokens_details"], json!({}));
        let cached = int_value(&input_details["cached_tokens"]).unwrap_or(0);
        let tokens = |k: &str| usage.get(k).cloned().unwrap_or_else(|| json!(0));
        let mut result = map(
            json!({"input_tokens":tokens("prompt_tokens"),"output_tokens":tokens("completion_tokens"),"total_tokens":tokens("total_tokens"),
            "input_token_details":input_details,"output_token_details":or(&usage["completion_tokens_details"],json!({}))}),
        );
        if cached != 0 {
            result.insert("cache_read_input_tokens".into(), cached.into());
        }
        result
    }
    pub fn _convert_messages(&self, messages: &[BaseMessage]) -> Vec<Value> {
        messages.iter().map(|message|{
            let role=if message.role.is_empty(){"user"}else{&message.role};
            let content=match &message.content{
                Value::Null=>json!(""),
                Value::Array(parts)if parts.iter().any(|part|part["type"]=="image_url")=>{
                    Value::Array(parts.iter().filter_map(|part|match part{
                        Value::String(s)if !s.is_empty()=>Some(json!({"type":"text","text":s})),
                        Value::Object(_)=>Some(part.clone()),_=>None,
                    }).collect())
                }
                Value::Array(parts)=>Value::String(parts.iter().filter_map(|v|v.as_str().or_else(||v["text"].as_str())).collect()),
                v=>value_text(v).into()
            };
            let mut item=Value::Object(JsonMap::from_iter([
                ("role".into(), Value::from(role)),
                ("content".into(), content),
            ]));
            if role==AIMessage::ROLE{
                if let Some(reasoning)=message.additional_kwargs.get("reasoning_content").filter(|v|truthy(v))
                    .or_else(||message.response_metadata.get("reasoning_content").filter(|v|truthy(v))){
                    item["reasoning_content"]=reasoning.clone();
                }
                if !message.tool_calls.is_empty(){
                    item["tool_calls"]=Value::Array(message.tool_calls.iter().map(|tc|json!({
                        "id":tc.get("id"),"type":"function","function":{"name":tc.get("name"),"arguments":json_ascii(tc.get("args").unwrap_or(&Value::Null))}
                    })).collect());
                }
            }
            if role=="tool"{item["tool_call_id"]=message.tool_call_id.clone().into();}
            item
        }).collect()
    }
    pub fn _parse_streaming_tool_calls(&self, raw: &Value) -> Vec<JsonMap> {
        array(raw).iter().filter(|v|v.is_object()).map(|tc|{
            let f=&tc["function"];
            map(json!({"name":or(&f["name"],Value::Null),"args":or(&f["arguments"],""),"id":or(&tc["id"],Value::Null),"index":tc.get("index").cloned().unwrap_or_else(||json!(0))}))
        }).collect()
    }
    pub fn _parse_tool_calls(&self, raw: &Value) -> Vec<JsonMap> {
        array(raw).iter().filter(|tc|tc.is_object()).map(|tc|{
            let f=&tc["function"];
            let args=match &f["arguments"]{
                Value::String(s)if !s.trim().is_empty()=>match loads_lenient(s){
                    Ok(v)if v.is_object()=>v,Ok(_)=>json!({}),
                    Err(e)=>json!({"_invalid_json":true,"_raw_args":s,"_parse_error":decode_error_text(s,&e)}),
                },
                v if v.is_object()=>v.clone(),
                _=>json!({})
            };
            map(json!({"name":f.get("name").cloned().unwrap_or_else(||json!("")),"args":args,
                "id":tc.get("id").cloned().unwrap_or_else(||json!("")),"type":"tool_call"}))
        }).collect()
    }
    pub fn _parse_response(&self, data: &Value) -> ProviderResult<AIMessage> {
        let Some(choice) = array(&data["choices"]).first() else {
            let error = format!(
                "{}: failed to parse response: ValueError: No choices in response",
                self._provider_name
            );
            log::error!("{error}");
            return Err(error.into());
        };
        let message = &choice["message"];
        let reasoning = reasoning(message);
        let mut result = AIMessage::new(or(&message["content"], ""));
        result.tool_calls = self._parse_tool_calls(&message["tool_calls"]);
        result.usage_metadata = Self::_convert_usage(data.get("usage").unwrap_or(&json!({})));
        result.response_metadata = map(
            json!({"model_name":data.get("model").cloned().unwrap_or_else(||json!(self.model)),"finish_reason":or(&choice["finish_reason"],"stop"),"reasoning_content":reasoning}),
        );
        if truthy(&reasoning) {
            result
                .additional_kwargs
                .insert("reasoning_content".into(), reasoning);
        }
        Ok(result)
    }
    pub(crate) async fn send(
        &self,
        url: &str,
        headers: Headers,
        params: &JsonMap,
        api_format: &str,
        dynamic_timeout: f64,
    ) -> ProviderResult<HttpBody> {
        let proxy = normalize_proxy_url(&self._get_proxy())?;
        let pool = if let Some(scope) = current_model_request_scope() {
            let key = ("httpx", api_format.to_owned(), proxy.clone());
            let lease = scope.acquire(
                key,
                || HttpPool::new(&proxy).map(Arc::new),
                |_| async { Ok(()) },
            )?;
            lease.as_ref().clone()?
        } else {
            Arc::new(HttpPool::new(&proxy)?)
        };
        let wait = duration(dynamic_timeout);
        let slot = timeout(wait, pool.slots.clone().acquire_owned())
            .await
            .map_err(|_| read_timeout())?
            .map_err(|e| ProviderError::from(e.to_string()))?;
        let mut request = pool.client.post(url);
        // A long but active generation must not time out during rendering.
        // Only the alternate transport uses a total deadline, except for
        // streams with an owner-supplied minimum network timeout.
        let scoped_stream = params.get("stream") == Some(&Value::Bool(true))
            && current_model_request_scope().is_some_and(|s| s.min_network_timeout != 0);
        if api_format == "anthropic_alternate" && !scoped_stream {
            request = request.timeout(wait);
        }
        for (k, v) in headers {
            request = request.header(k, v);
        }
        // reqwest's header() appends, whereas json() supplies Content-Type
        // only if absent. Set provider headers first to avoid sending it twice.
        let response = timeout(wait, request.json(params).send())
            .await
            .map_err(|_| read_timeout())??;
        Ok(HttpBody {
            response,
            read_timeout: wait,
            _slot: slot,
        })
    }
    pub(crate) async fn checked_body(
        &self,
        url: &str,
        headers: Headers,
        params: &JsonMap,
        format: &str,
    ) -> ProviderResult<HttpBody> {
        self._throttle_rpm().await;
        let mut body = self
            .send(url, headers, params, format, self._calc_timeout(params, 20))
            .await?;
        let status = i64::from(body.response.status().as_u16());
        let content_type = body.header("content-type").to_ascii_lowercase();
        if status != 200 || content_type.contains("text/html") {
            let raw = body.bytes().await?;
            let text = response_error_text(&raw, params.get("stream") == Some(&Value::Bool(true)));
            let message = _format_api_error(&self._provider_name, status, &text, &content_type);
            return Err(http_failure(&body.response, message, retryable(status)));
        }
        Ok(body)
    }
    pub async fn _http_post(
        &self,
        params: JsonMap,
        url: &str,
        headers: Headers,
    ) -> ProviderResult<AIMessage> {
        let mut body = self
            .checked_body(url, headers, &params, "openai_compatible")
            .await?;
        let value = body.json().await?;
        log_api_raw(&value, None);
        self._parse_response(&value)
    }
    fn stream_error(&self, err: &Value) -> ProviderError {
        let msg = err
            .get("message")
            .map(value_text)
            .unwrap_or_else(|| value_text(err));
        let code = ["code", "status", "status_code"]
            .iter()
            .map(|k| &err[*k])
            .find(|v| truthy(v))
            .and_then(int_value);
        let message = format!("{} stream error: {msg}", self._provider_name);
        match code {
            Some(n) if retryable(n) => ProviderError::retryable(n, message),
            None if msg.to_lowercase().contains("upstream stream failed") => {
                ProviderError::incomplete(message)
            }
            _ => ProviderError::permanent(message),
        }
    }
    pub fn _astream_attempt(&self, params: JsonMap, url: String, headers: Headers) -> ChunkStream {
        self._astream_attempt_with_raw(
            params,
            url,
            headers,
            api_raw_enabled(),
            Arc::new(finalize_openai_chat_stream),
        )
    }
    pub fn _astream_attempt_with_raw(
        &self,
        params: JsonMap,
        url: String,
        headers: Headers,
        enabled: bool,
        finalize: RawFinalizer,
    ) -> ChunkStream {
        let this = self.clone();
        Box::pin(try_stream! {
            let mut saw_model_event = false;
            let mut raw = RawStreamCapture::new(enabled, finalize);
            let mut body = this.checked_body(&url, headers, &params, "openai_compatible").await?;
            let mut stream = body.sse(loads_strict);
            while let Some(event) = stream.next().await {
                let Event::Data { value: chunk, is_error } = event? else {
                    if !saw_model_event {
                        Err(ProviderError::incomplete(format!(
                            "{} returned no model response before [DONE]", this._provider_name
                        )))?;
                    }
                    raw.log();
                    let mut done = AIMessageChunk::new("");
                    done.response_metadata.insert("stream_complete".into(), true.into());
                    yield done;
                    drop(stream);
                    _finish_http_body(&mut body).await;
                    return;
                };
                if is_error || chunk["error"].is_object() || chunk["error"].is_string() {
                    let err = chunk.get("error").unwrap_or(&chunk);
                    raw.events.take();
                    log_api_raw(&json!({"error": err}), None);
                    Err(this.stream_error(err))?;
                }
                let usage = &chunk["usage"];
                let choice = array(&chunk["choices"]).first().filter(|v| v.is_object());
                let emit = choice.is_some() || truthy(usage);
                let mut out = AIMessageChunk::new("");
                if let Some(choice) = choice {
                    saw_model_event = true;
                    let finish = &choice["finish_reason"];
                    raw.terminal |= !finish.is_null();
                    let delta = &choice["delta"];
                    let reason = reasoning(delta);
                    out.content = or(&delta["content"], "");
                    out.tool_call_chunks = this._parse_streaming_tool_calls(&delta["tool_calls"]);
                    if truthy(&reason) {
                        out.additional_kwargs.insert("reasoning_content".into(), reason);
                    }
                    out.response_metadata = map(json!({
                        "finish_reason": finish,
                        "stream_complete": !finish.is_null(),
                    }));
                }
                if truthy(usage) {
                    out.usage_metadata = Self::_convert_usage(usage);
                }
                if let Some(events) = raw.events.as_mut() {
                    events.push(chunk);
                }
                if emit {
                    yield out;
                }
            }
            raw.log();
            if !raw.terminal {
                if !saw_model_event {
                    Err(ProviderError::incomplete(format!(
                        "{} returned HTTP 200 with no model SSE events", this._provider_name
                    )))?;
                }
                log::warn!("{} stream ended without [DONE] or finish_reason", this._provider_name);
                let mut chunk = AIMessageChunk::new("");
                chunk.response_metadata = map(json!({
                    "finish_reason": null,
                    "stream_complete": false,
                    "stream_incomplete": true,
                    "stream_eof_clean": true,
                }));
                yield chunk;
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::{
        io::{AsyncReadExt, AsyncWriteExt},
        net::TcpListener,
        sync::oneshot,
    };

    #[test]
    fn response_bytes_preserve_bom_decoding_and_json_error_details() {
        assert_eq!(response_json(b"\xef\xbb\xbf{}").unwrap(), json!({}));
        let error = response_json("{\"тест\": ]".as_bytes()).unwrap_err();
        assert_eq!(error.name(), "JSONDecodeError");
        assert_eq!(
            error.to_string(),
            "Expecting value: line 1 column 10 (char 9)"
        );
        let body = b"\xffbad\xed\xa0\x80 text \xef\xbf\xbd";
        assert_eq!(response_error_text(body, true), "bad text �");
        assert_eq!(response_error_text(body, false), "�bad��� text �");
    }

    #[test]
    fn invalid_billing_values_keep_conversion_and_cache_error_details() {
        let error = |usage| {
            BaseProvider::default()
                ._usage_cost(&map(usage))
                .unwrap_err()
        };
        assert_eq!(
            error(json!({"input":"bad value"})).to_string(),
            "could not convert string to float: 'bad value'"
        );
        assert_eq!(error(json!({"input":[1]})).name(), "TypeError");
        assert_eq!(
            error(json!({"cache_read":"1e-5"})).to_string(),
            "Cache tokens (1e-05) exceed input tokens (0.0)"
        );
    }

    #[tokio::test]
    async fn openai_stream_timeout_is_per_read_not_total_generation_time() {
        let server = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}/chat/completions", server.local_addr().unwrap());
        let (resume, next) = oneshot::channel();
        let task = tokio::spawn(async move {
            let (mut client, _) = server.accept().await.unwrap();
            let mut request = Vec::new();
            let mut buffer = [0; 1024];
            while !request.windows(4).any(|s| s == b"\r\n\r\n") {
                let read = client.read(&mut buffer).await.unwrap();
                assert_ne!(read, 0);
                request.extend_from_slice(&buffer[..read]);
            }
            client.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 2\r\nConnection: close\r\n\r\na"
            ).await.unwrap();
            next.await.unwrap();
            client.write_all(b"b").await.unwrap();
        });
        let mut response = BaseProvider::default()
            .send(
                &url,
                Headers::new(),
                &map(json!({"stream":true})),
                "openai_compatible",
                0.5,
            )
            .await
            .unwrap();
        assert_eq!(response.chunk().await.unwrap().unwrap().as_ref(), b"a");
        // No read is active while the consumer processes the first chunk.
        sleep(Duration::from_millis(650)).await;
        resume.send(()).unwrap();
        assert_eq!(response.chunk().await.unwrap().unwrap().as_ref(), b"b");
        assert!(response.chunk().await.unwrap().is_none());
        task.await.unwrap();
    }
}
