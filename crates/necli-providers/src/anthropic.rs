use super::{
    _retry::ProviderResult,
    base::{
        _finish_http_body, array, get, http_failure, json_ascii, map, or, retryable, tools_for,
        BaseProvider, ChunkStream, Headers, HttpBody, Provider, _RETRYABLE_STATUS_CODES,
    },
    config::ApiConfiguration,
    sse::Event,
    stream_response::finalize_anthropic_stream,
};
use crate::{
    core::{
        model_mapper::{value_repr, value_text, truthy},
        models::{
            primitives::JsonMap,
            provider_definitions::ApiProviderDefinition,
            provider_messages::{AIMessage, AIMessageChunk, BaseMessage},
            usage::int_value,
        },
    },
    infrastructure::configuration::logger::{api_raw_enabled, log_api_raw},
};
use futures::{future::BoxFuture, StreamExt};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    ops::{Deref, DerefMut},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use uuid::Uuid;

pub const _ANTHROPIC_VERSION: &str = "2023-06-01";
fn env(name: &str) -> String {
    std::env::var(name).unwrap_or_default().trim().to_owned()
}
#[derive(Clone)]
pub struct AnthropicProvider {
    pub base: BaseProvider,
    pub _base_url: String,
    pub _extra_headers: Headers,
    pub _append_query: String,
    pub _session_id_header: String,
    pub _billing_header: String,
    pub _inject_metadata: JsonMap,
    pub _use_aiohttp: bool,
    pub _system_as_first_message: bool,
    pub _use_bearer_auth: Arc<AtomicBool>,
    pub _stable_session_id: String,
}
impl Deref for AnthropicProvider {
    type Target = BaseProvider;
    fn deref(&self) -> &Self::Target {
        &self.base
    }
}
impl DerefMut for AnthropicProvider {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.base
    }
}
impl AnthropicProvider {
    pub fn new(model: impl Into<String>) -> Self {
        Self {
            base: BaseProvider::new(model),
            _base_url: "https://api.anthropic.com".into(),
            _extra_headers: Headers::new(),
            _append_query: String::new(),
            _session_id_header: String::new(),
            _billing_header: String::new(),
            _inject_metadata: JsonMap::new(),
            _use_aiohttp: false,
            _system_as_first_message: false,
            _use_bearer_auth: Default::default(),
            _stable_session_id: Uuid::new_v4().to_string(),
        }
    }
    pub fn _convert_messages_anthropic(
        &self,
        messages: &[BaseMessage],
    ) -> (Option<String>, Vec<Value>) {
        let mut system = vec![];
        let mut output = vec![];
        for message in messages {
            let mut role = "user";
            let blocks = match message.role.as_str() {
                "system" => {
                    if let Some(s) = message.content.as_str().filter(|s| !s.is_empty()) {
                        system.push(s);
                    }
                    continue;
                }
                "user" => Self::_to_content_blocks(&message.content),
                "assistant" => {
                    role = "assistant";
                    let mut blocks = match &message.content {
                        Value::String(s) if !s.is_empty() => vec![json!({"type":"text","text":s})],
                        Value::Array(values) => values
                            .iter()
                            .filter_map(|v| match v {
                                Value::String(s) if !s.is_empty() => {
                                    Some(json!({"type":"text","text":s}))
                                }
                                Value::Object(_) if v["type"] == "text" && truthy(&v["text"]) => {
                                    Some(json!({"type":"text","text":v["text"]}))
                                }
                                _ => None,
                            })
                            .collect(),
                        _ => vec![],
                    };
                    for call in &message.tool_calls {
                        blocks.push(json!({"type":"tool_use","id":or(&get(call,"id"),""),"name":or(&get(call,"name"),""),"input":or(&get(call,"args"),json!({}))}));
                    }
                    blocks
                }
                "tool" => {
                    let content = message
                        .content
                        .as_str()
                        .map(str::to_owned)
                        .unwrap_or_else(|| json_ascii(&message.content));
                    vec![
                        json!({"type":"tool_result","tool_use_id":message.tool_call_id,"content":content}),
                    ]
                }
                _ => Self::_to_content_blocks(&value_text(&message.content).into()),
            };
            if !blocks.is_empty() {
                output.push(json!({"role":role,"content":blocks}));
            }
        }
        ((!system.is_empty()).then(|| system.join("\n\n")), output)
    }
    pub fn _to_content_blocks(content: &Value) -> Vec<Value> {
        match content {
            Value::String(s) => {
                if s.is_empty() {
                    vec![]
                } else {
                    vec![json!({"type":"text","text":s})]
                }
            }
            Value::Array(parts) => parts
                .iter()
                .filter_map(|part| {
                    if let Some(s) = part.as_str().filter(|s| !s.is_empty()) {
                        return Some(json!({"type":"text","text":s}));
                    }
                    match part["type"].as_str() {
                        Some("text") if truthy(&part["text"]) => {
                            Some(json!({"type":"text","text":part["text"]}))
                        }
                        Some("image_url") => {
                            let url = part["image_url"]["url"].as_str().unwrap_or_default();
                            let source = if let Some(rest) = url.strip_prefix("data:") {
                                let (header, data) = rest.split_once(',')?;
                                let media = header
                                    .split(';')
                                    .next()
                                    .filter(|s| !s.is_empty())
                                    .unwrap_or("image/png");
                                json!({"type":"base64","media_type":media,"data":data})
                            } else {
                                json!({"type":"url","url":url})
                            };
                            Some(json!({"type":"image","source":source}))
                        }
                        _ => None,
                    }
                })
                .collect(),
            _ => vec![json!({"type":"text","text":value_text(content)})],
        }
    }
    pub fn _convert_tools_to_anthropic(tools: &[JsonMap]) -> Vec<Value> {
        tools.iter().filter_map(|tool|{
            let function=tool.get("function").filter(|v|truthy(v)).and_then(Value::as_object).unwrap_or(tool);
            let name=function.get("name").filter(|v|truthy(v))?;
            Some(json!({"name":name,"description":or(&get(function,"description"),""),"input_schema":or(&get(function,"parameters"),json!({"type":"object","properties":{}}))}))
        }).collect()
    }
    pub fn _map_tool_choice(choice: &Value) -> Option<Value> {
        match choice.as_str()? {
            "auto" => Some(json!({"type":"auto"})),
            "any" | "required" => Some(json!({"type":"any"})),
            "none" => None,
            name => Some(json!({"type":"tool","name":name})),
        }
    }
    pub fn _inject_extra_metadata(&self, params: &mut JsonMap) {
        if self._inject_metadata.is_empty() {
            return;
        }
        let mut extra = self._inject_metadata.clone();
        if let Some(user) = extra.get("user_id").and_then(Value::as_str) {
            if let Ok(mut uid @ Value::Object(_)) = serde_json::from_str::<Value>(user) {
                if !truthy(&uid["session_id"]) {
                    uid["session_id"] = self._stable_session_id.clone().into();
                    extra.insert("user_id".into(), json_ascii(&uid).into());
                }
            }
        }
        if let Some(existing) = params.get("metadata").and_then(Value::as_object) {
            extra.extend(existing.clone());
        }
        params.insert("metadata".into(), Value::Object(extra));
    }
    pub fn _inject_billing_header(&self, params: &mut JsonMap) {
        if self._billing_header.is_empty() {
            return;
        }
        let block = json!({"type":"text","text":self._billing_header});
        let system = params.entry("system").or_insert(Value::Null);
        match system {
            Value::Null => *system = Value::Array(vec![block]),
            Value::String(s) => *system = json!([block,{"type":"text","text":s}]),
            Value::Array(blocks) => blocks.insert(0, block),
            _ => {}
        }
    }
    pub fn _apply_system_as_message(
        &self,
        system: Option<String>,
        mut messages: Vec<Value>,
    ) -> (Option<String>, Vec<Value>) {
        let Some(text) = system.filter(|s| !s.is_empty()) else {
            return (None, messages);
        };
        let block = json!({"type":"text","text":text});
        if let Some(first) = messages.first_mut().filter(|m| m["role"] == "user") {
            let contents = &mut first["content"];
            if let Some(values) = contents.as_array_mut() {
                values.insert(0, block);
            } else {
                *contents = json!([block,{"type":"text","text":value_text(contents)}]);
            }
        } else {
            messages.insert(0, json!({"role":"user","content":[block]}));
        }
        (None, messages)
    }
    pub fn _build_params_anthropic(&self, kwargs: &JsonMap) -> JsonMap {
        let max_tokens = kwargs
            .get("max_tokens")
            .map(int_value)
            .unwrap_or(self.max_tokens)
            .filter(|n| *n != 0)
            .unwrap_or(4096);
        let mut params = map(json!({"model":self.model,"max_tokens":max_tokens}));
        let temperature = kwargs
            .get("temperature")
            .cloned()
            .unwrap_or_else(|| json!(self.temperature));
        if !temperature.is_null() {
            params.insert("temperature".into(), temperature);
        }
        let effort = kwargs
            .get("reasoning_effort")
            .cloned()
            .unwrap_or_else(|| json!(self.reasoning_effort));
        if truthy(&effort) && effort != "default" && effort != "persistent" {
            params.insert("output_config".into(), json!({"effort":effort}));
        }
        params
    }
    pub fn _apply_cache_control(&self, params: &mut JsonMap) {
        if !self._prompt_cache_enabled {
            return;
        }
        let mut used = 0;
        if let Some(system) = params.get_mut("system") {
            match system {
                Value::String(s) if !s.is_empty() => {
                    *system =
                        json!([{"type":"text","text":s,"cache_control":{"type":"ephemeral"}}]);
                    used += 1;
                }
                Value::Array(items) => {
                    if let Some(last) = items.last_mut().filter(|v| v.is_object()) {
                        last["cache_control"] = json!({"type":"ephemeral"});
                        used += 1;
                    }
                }
                _ => {}
            }
        }
        let Some(messages) = params
            .get_mut("messages")
            .and_then(Value::as_array_mut)
            .filter(|m| !m.is_empty())
        else {
            return;
        };
        let mark = |message: &mut Value| {
            let Some(content) = message.get_mut("content") else {
                return false;
            };
            if let Some(s) = content.as_str().filter(|s| !s.is_empty()) {
                *content = json!([{"type":"text","text":s}]);
            }
            let Some(last) = content
                .as_array_mut()
                .and_then(|items| items.iter_mut().rev().find(|v| v.is_object()))
            else {
                return false;
            };
            last["cache_control"] = json!({"type":"ephemeral"});
            true
        };
        let end = messages.len().saturating_sub(2);
        for message in messages[..end].iter_mut().rev() {
            if used >= 4 {
                break;
            }
            if mark(message) {
                used += 1;
            }
        }
        if used < 4 {
            mark(messages.last_mut().unwrap());
        }
    }
    pub fn _convert_usage_anthropic(usage: &Value) -> JsonMap {
        if !usage.is_object() {
            return JsonMap::new();
        }
        let count = |key: &str| int_value(&usage[key]).unwrap_or_default();
        let cache_read = count("cache_read_input_tokens");
        let creation = count("cache_creation_input_tokens");
        let input = count("input_tokens") + cache_read + creation;
        let output = count("output_tokens");
        if cache_read != 0 || creation != 0 {
            let ratio = if input == 0 {
                0.
            } else {
                cache_read as f64 / input as f64 * 100.
            };
            log::debug!("anthropic prompt-cache | read={cache_read} created={creation} fresh_input={} (hit_ratio={ratio:.0}%)",count("input_tokens"));
        }
        map(
            json!({"input_tokens":input,"output_tokens":output,"total_tokens":input+output,"cache_read_input_tokens":cache_read,"cache_creation_input_tokens":creation}),
        )
    }
    pub fn _parse_anthropic_response(&self, data: &Value) -> ProviderResult<AIMessage> {
        let blocks = array(&data["content"]);
        if blocks.is_empty() && data["stop_reason"] != "end_turn" {
            return Err(format!(
                "{} empty Anthropic response: stop_reason={}, model={}",
                self._provider_name,
                value_repr(&data["stop_reason"]),
                value_repr(&data["model"])
            )
            .into());
        }
        let mut text = String::new();
        let mut thinking = String::new();
        let mut calls = vec![];
        for block in blocks {
            match block["type"].as_str(){
                Some("text")=>text.push_str(block["text"].as_str().unwrap_or_default()),
                Some("thinking")=>thinking.push_str(block["thinking"].as_str().ok_or("Missing thinking text")?),
                Some("tool_use")=>calls.push(map(json!({"id":or(&block["id"],""),"name":or(&block["name"],""),"args":or(&block["input"],json!({})),"type":"tool_call"}))),_=>{}
            }
        }
        let mut result = AIMessage::with_calls(
            text,
            calls,
            Self::_convert_usage_anthropic(&or(&data["usage"], json!({}))),
        );
        result.additional_kwargs = map(json!({"reasoning_content":thinking}));
        result.response_metadata = map(
            json!({"model_name":data.get("model").cloned().unwrap_or_else(||json!(self.model)),"finish_reason":or(&data["stop_reason"],"stop")}),
        );
        Ok(result)
    }
    // The alternate client uses a separately pooled transport, with its own
    // header, event and status handling.
    async fn body(&self, params: &JsonMap, streaming: bool) -> ProviderResult<HttpBody> {
        if !self._use_aiohttp || !streaming {
            self._throttle_rpm().await;
        }
        let format = if self._use_aiohttp {
            "anthropic_alternate"
        } else {
            "anthropic"
        };
        let mut body = self
            .send(
                &self._build_request_url(),
                self._get_headers(),
                params,
                format,
                self._calc_timeout(params, 20),
            )
            .await?;
        let status = i64::from(body.response.status().as_u16());
        if status != 200 {
            let bytes = body.bytes().await?;
            let text = String::from_utf8_lossy(&bytes);
            let retry = if streaming {
                _RETRYABLE_STATUS_CODES.contains(&status)
            } else {
                retryable(status)
            };
            let message = if self._use_aiohttp {
                let limit = if !streaming && retry { 200 } else { 400 };
                format!(
                    "{} HTTP {status}: {}",
                    self._provider_name,
                    text.chars().take(limit).collect::<String>()
                )
            } else {
                format!("{} API Error {status}: {text}", self._provider_name)
            };
            return Err(http_failure(&body.response, message, retry));
        }
        Ok(body)
    }
    pub async fn _http_post_raw(&self, params: &JsonMap) -> ProviderResult<Value> {
        let mut body = self.body(params, false).await?;
        let data = body.json().await?;
        log_api_raw(&data, None);
        Ok(data)
    }
    pub fn _astream_anthropic(&self, params: JsonMap) -> ChunkStream {
        self._astream_anthropic_with_raw(
            params,
            api_raw_enabled(),
            Arc::new(finalize_anthropic_stream),
        )
    }
    pub fn _astream_anthropic_with_raw(
        &self,
        params: JsonMap,
        enabled: bool,
        finalize: super::base::RawFinalizer,
    ) -> ChunkStream {
        let this = self.clone();
        Box::pin(async_stream::try_stream! {
            let mut raw_events = enabled.then(Vec::new);
            let mut body = this.body(&params, true).await?;
            let mut stream = body.sse(|s| serde_json::from_str(s));
            let mut state = AnthropicEvents::default();
            while let Some(frame) = stream.next().await {
                let Event::Data { value: event, is_error } = frame? else { continue };
                if is_error && event["type"] != "error" {
                    Err(super::sse::invalid_error())?;
                }
                let stop = event["type"] == "message_stop";
                let chunk = state.push(&event, &this._provider_name, this._use_aiohttp)?;
                if let Some(events) = raw_events.as_mut() {
                    events.push(event);
                    if stop {
                        log_api_raw(&finalize(events), None);
                    }
                }
                if let Some(chunk) = chunk {
                    yield chunk;
                }
                if stop {
                    drop(stream);
                    _finish_http_body(&mut body).await;
                    return;
                }
            }
            if let Some(raw) = raw_events {
                log_api_raw(&finalize(&raw), None);
            }
            let mut incomplete = AIMessageChunk::new("");
            incomplete.response_metadata = map(json!({
                "finish_reason": null,
                "stream_complete": false,
                "stream_incomplete": true,
            }));
            yield incomplete;
        })
    }
}
#[derive(Default)]
pub struct AnthropicEvents {
    blocks: HashMap<i64, (String, String, String)>,
    usage: JsonMap,
    finish: Option<String>,
}
impl AnthropicEvents {
    pub fn push(
        &mut self,
        event: &Value,
        provider_name: &str,
        alternate: bool,
    ) -> ProviderResult<Option<AIMessageChunk>> {
        let index = int_value(&event["index"]).unwrap_or(0);
        let mut result = AIMessageChunk::new("");
        match event["type"].as_str() {
            Some("error") => {
                let error = &event["error"];
                log_api_raw(&json!({"type":"error","error":error}), None);
                let kind = value_text(&or(&error["type"], "error"));
                let message = value_text(&or(&error["message"], value_text(event)));
                return Err(format!("{provider_name} stream error [{kind}]: {message}").into());
            }
            Some("message_start") => {
                if let Some(usage) = event["message"]["usage"].as_object() {
                    self.usage.extend(usage.clone());
                }
                return Ok(None);
            }
            Some("content_block_start") => {
                let block = &event["content_block"];
                if block["type"] != "tool_use" {
                    if block["type"] != "text" && !alternate {
                        log::warn!("{provider_name} unknown content_block type {} at index {index} — block content may be dropped",value_repr(&block["type"]));
                    }
                    return Ok(None);
                }
                let id = value_text(&or(&block["id"], ""));
                let name = value_text(&or(&block["name"], ""));
                result
                    .tool_call_chunks
                    .push(map(json!({"index":index,"id":id,"name":name,"args":""})));
                self.blocks.insert(index, (id, name, String::new()));
            }
            Some("content_block_delta") => {
                let delta = &event["delta"];
                match delta["type"].as_str() {
                    Some("text_delta") if truthy(&delta["text"]) => {
                        result.content = delta["text"].clone()
                    }
                    Some("thinking_delta") if truthy(&delta["thinking"]) => {
                        result
                            .additional_kwargs
                            .insert("reasoning_content".into(), delta["thinking"].clone());
                    }
                    Some("input_json_delta") => {
                        let args = delta["partial_json"].as_str().unwrap_or_default();
                        let block = self.blocks.get_mut(&index);
                        if alternate && block.is_none() || !alternate && args.is_empty() {
                            return Ok(None);
                        }
                        let (mut id, mut name) = (Value::Null, Value::Null);
                        if let Some((block_id, block_name, arguments)) = block {
                            arguments.push_str(args);
                            if !alternate {
                                id = block_id.clone().into();
                                name = block_name.clone().into();
                            }
                        }
                        result
                            .tool_call_chunks
                            .push(map(json!({"index":index,"id":id,"name":name,"args":args})));
                    }
                    _ => return Ok(None),
                }
            }
            Some("content_block_stop") if self.blocks.contains_key(&index) => {
                result
                    .tool_call_chunks
                    .push(map(json!({"index":index,"confirmed":true})));
            }
            Some("message_delta") => {
                let reason = &event["delta"]["stop_reason"];
                if truthy(reason) {
                    self.finish = Some(value_text(reason));
                }
                if let Some(usage) = event["usage"].as_object() {
                    self.usage.extend(usage.clone());
                }
                return Ok(None);
            }
            Some("message_stop") => {
                result.usage_metadata =
                    AnthropicProvider::_convert_usage_anthropic(&Value::Object(self.usage.clone()));
                result.response_metadata = map(
                    json!({"finish_reason":self.finish.as_deref().unwrap_or("stop"),"stream_complete":true}),
                );
            }
            _ => return Ok(None),
        }
        Ok(Some(result))
    }
}
impl Provider for AnthropicProvider {
    fn base(&self) -> &BaseProvider {
        &self.base
    }
    fn base_mut(&mut self) -> &mut BaseProvider {
        &mut self.base
    }
    fn fork(&self) -> Arc<dyn Provider> {
        Arc::new(Self {
            base: self.base.request_copy(),
            ..self.clone()
        })
    }
    fn refresh_credentials(&self) {
        self.base.refresh_credentials();
        if self._provider_id == "anthropic" {
            self._use_bearer_auth
                .store(!env("ANTHROPIC_AUTH_TOKEN").is_empty(), Ordering::Release);
        }
    }
    fn _build_request_url(&self) -> String {
        let mut url = format!("{}/v1/messages", self._base_url.trim_end_matches('/'));
        if !self._append_query.is_empty() {
            url.push('?');
            url.push_str(&self._append_query);
        }
        url
    }
    fn _get_headers(&self) -> Headers {
        let mut headers = Headers::from([
            ("anthropic-version".into(), _ANTHROPIC_VERSION.into()),
            ("anthropic-beta".into(), "prompt-caching-2024-07-31".into()),
            ("Content-Type".into(), "application/json".into()),
        ]);
        let key = self._get_api_key();
        if self._use_bearer_auth.load(Ordering::Acquire) {
            headers.insert("Authorization".into(), format!("Bearer {key}"));
        } else {
            headers.insert("x-api-key".into(), key);
        }
        headers.extend(self._extra_headers.clone());
        if !self._session_id_header.is_empty() {
            headers.insert(
                self._session_id_header.clone(),
                self._stable_session_id.clone(),
            );
        }
        headers
    }
    fn prepare(&self, messages: &[BaseMessage], kwargs: &JsonMap, streaming: bool) -> JsonMap {
        self.refresh_credentials();
        let mut params = self._build_params_anthropic(kwargs);
        let (mut system, mut converted) = self._convert_messages_anthropic(messages);
        if self._system_as_first_message {
            (system, converted) = self._apply_system_as_message(system, converted);
        }
        if let Some(prompt) = system {
            params.insert("system".into(), prompt.into());
        }
        params.insert("messages".into(), Value::Array(converted));
        if streaming {
            params.insert("stream".into(), true.into());
        }
        if kwargs.get("tools").is_some_and(truthy) {
            let choice = kwargs
                .get("tool_choice")
                .cloned()
                .unwrap_or_else(|| json!("auto"));
            if choice != "none" {
                params.insert(
                    "tools".into(),
                    Value::Array(Self::_convert_tools_to_anthropic(&tools_for(
                        kwargs,
                        &self.model,
                    ))),
                );
                if let Some(tc) = Self::_map_tool_choice(&choice) {
                    params.insert("tool_choice".into(), tc);
                }
            }
        }
        self._inject_extra_metadata(&mut params);
        self._inject_billing_header(&mut params);
        self._apply_cache_control(&mut params);
        let label = if streaming {
            "CACHE DEBUG STREAM"
        } else {
            "CACHE DEBUG"
        };
        log::debug!("[{label}] Sending to {}", self._base_url);
        log::debug!(
            "[{label}] system blocks: {}",
            params
                .get("system")
                .map(|v| v
                    .as_str()
                    .map(|s| s.chars().count())
                    .unwrap_or_else(|| array(v).len()))
                .unwrap_or_default()
        );
        log::debug!(
            "[{label}] messages count: {}",
            array(&params["messages"]).len()
        );
        for (i, message) in array(&params["messages"]).iter().enumerate() {
            log::debug!(
                "[{label}]   msg[{i}] role={} blocks={}",
                value_text(&message["role"]),
                array(&message["content"]).len()
            );
        }
        params
    }
    fn ainvoke(
        &self,
        messages: &[BaseMessage],
        kwargs: &JsonMap,
    ) -> BoxFuture<'static, ProviderResult<AIMessage>> {
        let this = self.clone();
        let params = self.prepare(messages, kwargs, false);
        Box::pin(async move {
            let data = this._http_post_raw(&params).await?;
            this._parse_anthropic_response(&data)
        })
    }
    fn astream(&self, messages: &[BaseMessage], kwargs: &JsonMap) -> ChunkStream {
        self._astream_anthropic(self.prepare(messages, kwargs, true))
    }
}
pub fn create_anthropic_provider(
    definition: &ApiProviderDefinition,
    model_id: &str,
    configuration: Arc<ApiConfiguration>,
    kwargs: &JsonMap,
) -> Result<AnthropicProvider, String> {
    let auth = definition.id == "anthropic" && !env("ANTHROPIC_AUTH_TOKEN").is_empty();
    if !auth && configuration.get_api_key(&definition.id).is_empty() && definition.requires_auth {
        return Err(format!(
            "ValueError: API key not set for provider '{}'. Use /api → provider → Set key.",
            definition.id
        ));
    }
    let model = definition
        .get_model_info(model_id)
        .map(|m| m.id.as_str())
        .unwrap_or(model_id);
    let mut provider = AnthropicProvider::new(model);
    provider.configuration = Some(configuration.clone());
    provider.apply_options(kwargs);
    if !kwargs.contains_key("max_tokens") {
        provider.max_tokens = Some(4096);
    }
    provider.pro = false;
    provider.fast = false;
    provider.thinking = None;
    provider.timeout = if definition.timeout != 0 {
        definition.timeout
    } else {
        300
    };
    provider._provider_name = definition.name.clone();
    provider._provider_id = definition.id.clone();
    provider._proxy = definition.proxy.clone();
    *provider._api_credentials.write() = configuration.get_api_credentials(&definition.id);
    let local = if definition.id == "anthropic" {
        env("ANTHROPIC_BASE_URL")
    } else {
        String::new()
    };
    let base = if local.is_empty() {
        &definition.base_url
    } else {
        &local
    };
    if !base.is_empty() {
        provider._base_url = base.trim_end_matches('/').into();
    }
    provider._extra_headers = definition.default_headers.clone();
    let extra = &definition.extra;
    provider._prompt_cache_enabled = match extra.get("prompt_cache") {
        None => true,
        Some(Value::String(v)) => !v.eq_ignore_ascii_case("off"),
        Some(Value::Bool(v)) => *v,
        Some(v) => {
            return Err(format!(
                "ValueError: Provider {} has invalid prompt_cache value: {}",
                definition.id,
                value_repr(v)
            ))
        }
    };
    let string = |key: &str| {
        extra
            .get(key)
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned()
    };
    provider._append_query = string("append_query");
    provider._session_id_header = string("session_id_header");
    provider._billing_header = string("billing_header");
    provider._inject_metadata = map(get(extra, "inject_metadata"));
    provider._use_aiohttp = extra.get("use_aiohttp").is_some_and(truthy);
    provider._system_as_first_message = extra.get("system_as_first_message").is_some_and(truthy);
    provider._use_bearer_auth.store(
        extra.get("use_bearer_auth").map(truthy).unwrap_or(auth),
        Ordering::Release,
    );
    provider.streaming = definition.streaming;
    log::debug!("Created Anthropic provider: {} / {model}", definition.name);
    Ok(provider)
}
