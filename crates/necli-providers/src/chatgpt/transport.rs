use super::{
    super::{
        _retry::{ErrorKind, ProviderError, ProviderResult},
        base::{
            _format_api_error, array, duration, get, http_failure, json_ascii, map,
            normalize_proxy_url, or, BaseProvider, ChunkStream, Headers, HttpBody, Provider,
            _RETRYABLE_STATUS_CODES,
        },
        sse::Event,
    },
    auth::CHATGPT_RESPONSES_URL,
    usage::{ChatGPTUsage, DEFAULT_USAGE},
};
use crate::{
    application::{agent::turn::current_agent_turn, model_request_scope::network_timeout},
    core::{
        model_mapper::{truthy, value_text},
        models::{
            primitives::JsonMap,
            provider_definitions::ApiProviderDefinition,
            provider_messages::{AIMessage, AIMessageChunk, BaseMessage},
            providers::ModelCapabilities,
            usage::int_value,
        },
    },
    infrastructure::configuration::logger::log_api_raw,
};
use async_stream::try_stream;
use chrono::{TimeDelta, Utc};
use futures::{future::BoxFuture, stream::BoxStream, SinkExt, StreamExt};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    ops::{Deref, DerefMut},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    sync::Mutex as AsyncMutex,
    time::{timeout, Instant},
};
use tokio_tungstenite::{
    tungstenite::{
        handshake::{client::generate_key, derive_accept_key},
        protocol::{frame::coding::CloseCode, Message, Role, WebSocketConfig},
    },
    WebSocketStream,
};
use uuid::Uuid;

pub type EventStream = BoxStream<'static, ProviderResult<Value>>;

fn transport_error(e: impl ToString) -> ProviderError {
    ProviderError::new(ErrorKind::TransportError, e.to_string())
}
fn ws_timeout(_: tokio::time::error::Elapsed) -> ProviderError {
    ProviderError::new(
        ErrorKind::Named("TimeoutError".into()),
        "ChatGPT websocket timed out",
    )
}
fn text(v: &Value) -> String {
    if truthy(v) {
        value_text(v)
    } else {
        String::new()
    }
}

// A provider rejection is not a failed WebSocket transport. Responses can
// carry errors directly, under `error`, or under `response.error`.
fn response_error(provider: &str, event: &Value) -> ProviderError {
    let detail = event
        .get("error")
        .filter(|value| !value.is_null())
        .or_else(|| event["response"].get("error"))
        .unwrap_or(event);
    let status = [detail, event].into_iter().find_map(|item| {
        ["status_code", "status", "code"]
            .into_iter()
            .find_map(|key| int_value(&item[key]).filter(|status| (400..600).contains(status)))
    });
    let kind = text(&detail["type"]).to_ascii_lowercase();
    let code = text(&detail["code"]);
    let description = detail["message"].as_str().unwrap_or_default();
    let reason = match (code.is_empty(), description.is_empty(), status) {
        (false, false, _) => format!("{code}: {description}"),
        (false, true, _) => code,
        (true, false, _) => description.to_owned(),
        (true, true, Some(status)) => format!("HTTP {status}"),
        (true, true, None)
            if matches!(
                kind.as_str(),
                "rate_limit_error" | "api_error" | "overloaded_error" | "server_error"
            ) =>
        {
            kind.clone()
        }
        _ => return super::super::sse::invalid_error(),
    };
    let message = format!("{provider} API Error: {reason}");
    if matches!(
        kind.as_str(),
        "invalid_request_error" | "permission_error" | "authentication_error"
    ) {
        return ProviderError::permanent(message);
    }
    if let Some(status) = status {
        return if _RETRYABLE_STATUS_CODES.contains(&status) {
            ProviderError::retryable(status, message)
        } else {
            ProviderError::permanent(message)
        };
    }
    match kind.as_str() {
        "rate_limit_error" => ProviderError::retryable(429, message),
        "api_error" | "overloaded_error" | "server_error" => ProviderError::retryable(500, message),
        _ => ProviderError::permanent(message),
    }
}

pub struct ResponsesWebSocket {
    connection: WebSocketStream<reqwest::Upgraded>,
    timeout: f64,
    next_ping: Instant,
    waiting_for_pong: bool,
}
impl ResponsesWebSocket {
    async fn send(&mut self, payload: &JsonMap) -> ProviderResult<()> {
        let message = Message::text(json_ascii(&Value::Object(payload.clone())));
        timeout(
            duration(network_timeout(self.timeout)),
            self.connection.send(message),
        )
        .await
        .map_err(ws_timeout)?
        .map_err(transport_error)
    }
    async fn next_event(&mut self) -> ProviderResult<Value> {
        let wait = duration(network_timeout(self.timeout));
        timeout(wait,async{
            loop{
                let packet=tokio::select!{
                    packet=self.connection.next()=>packet,
                    _=tokio::time::sleep_until(self.next_ping)=>{
                        if self.waiting_for_pong{return Err(transport_error("ChatGPT websocket ping timed out"))}
                        self.connection.send(Message::Ping(Default::default())).await.map_err(transport_error)?;
                        self.next_ping=Instant::now()+Duration::from_secs(20);
                        self.waiting_for_pong=true;
                        continue
                    }
                };
                match packet.transpose().map_err(transport_error)?{
                    Some(Message::Text(raw))=>{
                        if let Ok(value @ Value::Object(_))=serde_json::from_str::<Value>(raw.as_str()){return Ok(value)}
                    }
                    Some(Message::Binary(_))=>return Err("ChatGPT websocket returned a binary event".into()),
                    Some(Message::Close(Some(frame))) if frame.code == CloseCode::Policy => {
                        return Err(ProviderError::permanent("ChatGPT websocket rejected by server policy"));
                    }
                    Some(Message::Close(_))|None=>return Err(transport_error("ChatGPT websocket closed before a terminal event")),
                    Some(Message::Pong(_))=>self.waiting_for_pong=false,
                    // Tungstenite queues the reply to a ping during read.
                    Some(Message::Ping(_))=>self.connection.flush().await.map_err(transport_error)?,
                    Some(Message::Frame(_))=>()
                }
            }
        }).await.map_err(ws_timeout)?
    }
    pub async fn close(&mut self) {
        let _ = timeout(Duration::from_secs(5), self.connection.close(None)).await;
    }
}

#[derive(Clone, Debug, Default)]
pub struct WebSocketHistory {
    pub previous_response_id: Option<String>,
    pub previous_input: Option<Vec<Value>>,
    pub previous_output: Option<Vec<Value>>,
    pub previous_properties: Option<String>,
}

#[derive(Clone)]
pub struct ChatGPTProvider {
    pub base: BaseProvider,
    pub _session_id: String,
    pub _websocket_enabled: bool,
    pub _websocket_disabled: Arc<AtomicBool>,
    websocket: Arc<AsyncMutex<Option<ResponsesWebSocket>>>,
    pub history: Arc<Mutex<WebSocketHistory>>,
    pub usage: Arc<ChatGPTUsage>,
}
impl Deref for ChatGPTProvider {
    type Target = BaseProvider;
    fn deref(&self) -> &BaseProvider {
        &self.base
    }
}
impl DerefMut for ChatGPTProvider {
    fn deref_mut(&mut self) -> &mut BaseProvider {
        &mut self.base
    }
}
impl Provider for ChatGPTProvider {
    fn base(&self) -> &BaseProvider {
        &self.base
    }
    fn base_mut(&mut self) -> &mut BaseProvider {
        &mut self.base
    }
    fn model_capabilities(&self) -> ModelCapabilities {
        ModelCapabilities {
            persistent_clock: self.model == "gpt-6.3-astra",
            ..self.base.model_capabilities()
        }
    }
    fn _build_params(&self, kwargs: &JsonMap) -> JsonMap {
        if Provider::model_capabilities(self).persistent_clock {
            self.base.build_params(kwargs, "disabled".into())
        } else {
            self.base._build_params(kwargs)
        }
    }
    fn fork(&self) -> Arc<dyn Provider> {
        Arc::new(Self {
            base: self.base.request_copy(),
            ..self.clone()
        })
    }
    fn ainvoke(
        &self,
        messages: &[BaseMessage],
        kwargs: &JsonMap,
    ) -> BoxFuture<'static, ProviderResult<AIMessage>> {
        let mut stream = self.astream(messages, kwargs);
        Box::pin(async move {
            let mut result = AIMessageChunk::default();
            while let Some(chunk) = stream.next().await {
                result = result + chunk?;
            }
            Ok(result.into())
        })
    }
    fn astream(&self, messages: &[BaseMessage], kwargs: &JsonMap) -> ChunkStream {
        self._astream_attempt(self.prepare(messages, kwargs, true))
    }
}
impl ChatGPTProvider {
    pub const REQUIRES_STREAMING: bool = true;
    pub fn new(model: impl Into<String>) -> Self {
        let mut base = BaseProvider::new(model);
        base._api_url = CHATGPT_RESPONSES_URL.into();
        Self {
            base,
            _session_id: Uuid::new_v4().to_string(),
            _websocket_enabled: false,
            _websocket_disabled: Default::default(),
            websocket: Default::default(),
            history: Default::default(),
            usage: DEFAULT_USAGE.clone(),
        }
    }
    pub fn _response_tools(tools: &Value) -> Vec<Value> {
        array(tools)
            .iter()
            .filter_map(|tool| {
                let object = tool.as_object()?;
                if tool["type"] == "function" {
                    if let Some(function) = tool["function"].as_object() {
                        let mut item = map(json!({"type":"function"}));
                        item.extend(function.clone());
                        item.entry("strict").or_insert(false.into());
                        return Some(Value::Object(item));
                    }
                }
                Some(Value::Object(object.clone()))
            })
            .collect()
    }
    pub fn _content_parts(content: &Value, output: bool) -> Vec<Value> {
        let kind = if output { "output_text" } else { "input_text" };
        let Some(items) = content.as_array() else {
            return vec![
                json!({"type":kind,"text":if content.is_null(){String::new()}else{value_text(content)}}),
            ];
        };
        let mut parts = vec![];
        for part in items {
            if let Some(s) = part.as_str() {
                if !s.is_empty() {
                    parts.push(json!({"type":kind,"text":s}))
                }
                continue;
            }
            if !part.is_object() {
                continue;
            }
            if part["type"] == "image_url" && !output {
                let image = &part["image_url"];
                let (url, detail) = if image.is_object() {
                    (&image["url"], &image["detail"])
                } else {
                    (image, &part["detail"])
                };
                if truthy(url) {
                    let mut item = json!({"type":"input_image","image_url":url});
                    if truthy(detail) {
                        item["detail"] = detail.clone();
                    }
                    parts.push(item);
                }
                continue;
            }
            if let Some(value) = part.get("text") {
                parts.push(json!({"type":kind,"text":text(value)}));
            }
        }
        parts
    }
    fn call_name(item: &Value) -> Value {
        if item["namespace"] == "clock" {
            return format!("clock_{}", text(&item["name"])).into();
        }
        item["name"].clone()
    }
    fn function_call(id: &str, name: &str, arguments: &Value) -> Value {
        let mut item = json!({"type":"function_call","call_id":id,"name":name,"arguments":value_text(&or(arguments,"{}"))});
        if matches!(name, "clock_curr_time" | "clock_sleep") {
            item["namespace"] = "clock".into();
            item["name"] = name["clock_".len()..].into();
        }
        item
    }
    pub fn _response_input(&self, messages: &[Value]) -> Vec<Value> {
        let mut result = vec![];
        let mut open = HashSet::new();
        for message in messages {
            let role = value_text(&or(&message["role"], "user"));
            if role == "tool" {
                let id = text(&message["tool_call_id"]);
                let output = text(&message["content"]);
                if !id.is_empty() && open.remove(&id) {
                    result
                        .push(json!({"type":"function_call_output","call_id":id,"output":output}));
                } else {
                    log::warn!(
                        "ChatGPT OAuth: preserving orphan tool output as user text (call_id={})",
                        if id.is_empty() { "<empty>" } else { &id }
                    );
                    let name = if id.is_empty() { "unknown call" } else { &id };
                    result.push(json!({"type":"message","role":"user","content":[{"type":"input_text","text":format!("[Tool result for {name}]\n{output}")}]}));
                }
                continue;
            }
            let role = if role == "system" { "developer" } else { &role };
            let calls = array(&message["tool_calls"]);
            let parts = Self::_content_parts(&message["content"], role == "assistant");
            if calls.is_empty()
                || parts
                    .iter()
                    .any(|part| truthy(&part["text"]) || truthy(&part["image_url"]))
            {
                result.push(json!({"type":"message","role":role,"content":parts}));
            }
            for call in calls {
                let function = &call["function"];
                let id = text(&call["id"]);
                result.push(Self::function_call(
                    &id,
                    &text(&function["name"]),
                    &function["arguments"],
                ));
                if !id.is_empty() {
                    open.insert(id);
                }
            }
        }
        result
    }
    pub fn _responses_payload(&self, params: &JsonMap, stream: bool) -> JsonMap {
        let mut payload = map(
            json!({"model":self.model,"input":self._response_input(params.get("messages").map(array).unwrap_or_default()),"store":false,"stream":stream,"include":["reasoning.encrypted_content"]}),
        );
        let mut tools = Self::_response_tools(&get(params, "tools"));
        let mut clock = Vec::new();
        tools.retain_mut(|tool| {
            if tool["type"] == "function"
                && matches!(
                    tool["name"].as_str(),
                    Some("clock_curr_time" | "clock_sleep")
                )
            {
                tool["name"] = text(&tool["name"])["clock_".len()..].into();
                tool["strict"] = false.into();
                clock.push(tool.take());
                return false;
            }
            true
        });
        if !clock.is_empty() {
            tools.push(json!({"type":"namespace","name":"clock","description":"Read UTC time or wait for a duration","tools":clock}));
        }
        if !tools.is_empty() {
            payload.insert("tools".into(), Value::Array(tools));
            payload.insert(
                "tool_choice".into(),
                params
                    .get("tool_choice")
                    .cloned()
                    .unwrap_or_else(|| json!("auto")),
            );
            payload.insert("parallel_tool_calls".into(), true.into());
        }
        let mut reasoning = map(get(params, "reasoning"));
        if let Some(effort) = params
            .get("reasoning_effort")
            .or_else(|| reasoning.get("effort"))
            .filter(|v| truthy(v))
            .cloned()
        {
            if effort == "disabled" && Provider::model_capabilities(self).persistent_clock {
                let start = current_agent_turn().map_or_else(Utc::now, |turn| turn.started_at);
                let deadline = start + TimeDelta::hours(24);
                let budget = format!("Persistent reasoning is active. Work until the task is complete or the deadline is reached. Finish earlier when done. Turn started at {}. Task deadline: {}. This replaces any previous task deadline.", start.format("%Y-%m-%d %H:%M:%S UTC"), deadline.format("%Y-%m-%d %H:%M:%S UTC"));
                let input = payload.get_mut("input").unwrap().as_array_mut().unwrap();
                let index = input
                    .iter()
                    .rposition(|item| item["role"] == "user")
                    .map_or(0, |i| i + 1);
                input.insert(index, json!({"type":"message","role":"developer","content":[{"type":"input_text","text":budget}]}));
            }
            reasoning.insert("effort".into(), effort);
            reasoning.insert("summary".into(), "auto".into());
        }
        if !reasoning.is_empty() {
            payload.insert("reasoning".into(), Value::Object(reasoning));
        }
        if let Some(tier) = params.get("service_tier") {
            payload.insert("service_tier".into(), tier.clone());
        }
        payload
    }
    pub async fn _headers(&self, force_refresh: bool) -> ProviderResult<Headers> {
        let (token, account_id) = self
            .usage
            .auth
            .get_chatgpt_access(&self._provider_id, force_refresh, &self._proxy)
            .await
            .map_err(|e| {
                ProviderError::new(ErrorKind::Named("ChatGPTAuthError".into()), e.to_string())
            })?;
        let mut headers = Headers::from([
            ("Authorization".into(), format!("Bearer {token}")),
            ("Content-Type".into(), "application/json".into()),
            ("Accept".into(), "text/event-stream".into()),
            ("Originator".into(), "necli".into()),
            ("User-Agent".into(), "necli/1.0".into()),
            ("Session-Id".into(), self._session_id.clone()),
        ]);
        if !account_id.is_empty() {
            headers.insert("ChatGPT-Account-Id".into(), account_id);
        }
        Ok(headers)
    }
    pub fn _usage(usage: &Value) -> JsonMap {
        if !usage.is_object() {
            return JsonMap::new();
        }
        let details = or(&usage["input_tokens_details"], json!({}));
        let value = |k: &str| usage.get(k).cloned().unwrap_or_else(|| json!(0));
        let mut result = map(
            json!({"input_tokens":value("input_tokens"),"output_tokens":value("output_tokens"),"total_tokens":value("total_tokens"),
            "input_token_details":details,"output_token_details":or(&usage["output_tokens_details"],json!({}))}),
        );
        if truthy(&details["cached_tokens"]) {
            result.insert(
                "cache_read_input_tokens".into(),
                details["cached_tokens"].clone(),
            );
        }
        result
    }
    async fn request_headers(&self, after_unauthorized: bool) -> ProviderResult<Headers> {
        match self._headers(after_unauthorized).await {
            // The server already rejected this session. A failed refresh must
            // not replay the same request over SSE or start another retry loop.
            Err(auth) if after_unauthorized => Err(ProviderError {
                status_code: Some(401),
                ..ProviderError::permanent(auth.message.clone()).with_cause(auth)
            }),
            result => result,
        }
    }

    async fn _open_stream(&self, params: &JsonMap, payload: &JsonMap) -> ProviderResult<HttpBody> {
        for refresh in [false, true] {
            let headers = self.request_headers(refresh).await?;
            let response = self
                .send(
                    &self._api_url,
                    headers,
                    payload,
                    "chatgpt",
                    self._calc_timeout(params, 20),
                )
                .await?;
            if response.response.status() != 401 || refresh {
                return Ok(response);
            }
        }
        unreachable!("second response is always returned")
    }
    pub fn _websocket_url(&self) -> ProviderResult<String> {
        if let Some(rest) = self._api_url.strip_prefix("https://") {
            return Ok(format!("wss://{rest}"));
        }
        if let Some(rest) = self._api_url.strip_prefix("http://") {
            return Ok(format!("ws://{rest}"));
        }
        Err("ChatGPT Responses URL must use HTTP or HTTPS".into())
    }
    async fn _connect_websocket(&self) -> ProviderResult<ResponsesWebSocket> {
        // Upgrade via the same HTTP stack to honor HTTP(S) and SOCKS proxies,
        // then let tungstenite own the upgraded connection and frame codec.
        let seconds = if self.timeout != 0 {
            self.timeout as f64
        } else {
            300.
        };
        let wait = duration(network_timeout(seconds.min(30.)));
        self._websocket_url()?;
        let proxy = normalize_proxy_url(&self._proxy)?;
        let mut builder = reqwest::Client::builder()
            .http1_only()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(wait);
        if !proxy.is_empty() {
            builder = builder.proxy(reqwest::Proxy::all(proxy)?);
        }
        let client = builder.build()?;
        for refresh in [false, true] {
            let mut headers = self.request_headers(refresh).await?;
            headers.shift_remove("Accept");
            headers.shift_remove("Content-Type");
            let key = generate_key();
            let mut request = client
                .get(&self._api_url)
                .header("Upgrade", "websocket")
                .header("Connection", "Upgrade")
                .header("Sec-WebSocket-Key", &key)
                .header("Sec-WebSocket-Version", "13");
            for (name, value) in headers {
                request = request.header(name, value);
            }
            let response = timeout(wait, request.send()).await.map_err(ws_timeout)??;
            if response.status() == 401 && !refresh {
                continue;
            }
            if response.status() != 101 {
                let status = i64::from(response.status().as_u16());
                let message = format!("ChatGPT websocket returned HTTP {}", response.status());
                // Only an unavailable upgrade route can be retried immediately
                // over SSE. A quota, permission or request error still applies.
                if (400..600).contains(&status) && !matches!(status, 404 | 405 | 426 | 501) {
                    return Err(http_failure(
                        &response,
                        message,
                        _RETRYABLE_STATUS_CODES.contains(&status),
                    ));
                }
                return Err(transport_error(message));
            }
            let header = |name: &str| {
                response
                    .headers()
                    .get(name)
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or_default()
            };
            if !header("upgrade").eq_ignore_ascii_case("websocket")
                || !header("connection")
                    .split(',')
                    .any(|s| s.trim().eq_ignore_ascii_case("upgrade"))
                || header("sec-websocket-accept") != derive_accept_key(key.as_bytes())
                || response.headers().contains_key("sec-websocket-protocol")
                || response.headers().contains_key("sec-websocket-extensions")
            {
                return Err(transport_error("Invalid ChatGPT websocket handshake"));
            }
            let upgraded = timeout(wait, response.upgrade())
                .await
                .map_err(ws_timeout)??;
            let config = WebSocketConfig::default()
                .max_message_size(None)
                .max_frame_size(None);
            let connection =
                WebSocketStream::from_raw_socket(upgraded, Role::Client, Some(config)).await;
            return Ok(ResponsesWebSocket {
                connection,
                timeout: seconds,
                next_ping: Instant::now() + Duration::from_secs(20),
                waiting_for_pong: false,
            });
        }
        unreachable!("second response is always returned")
    }
    pub fn _websocket_properties(payload: &JsonMap) -> String {
        let mut properties = Value::Object(
            payload
                .iter()
                .filter(|(k, _)| !matches!(k.as_str(), "input" | "previous_response_id" | "type"))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
        );
        properties.sort_all_objects();
        let mut result = String::new();
        for c in properties.to_string().chars() {
            if c <= '\u{7e}' {
                result.push(c)
            } else {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    result.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
        result
    }
    pub fn _websocket_payload(&self, payload: &JsonMap) -> JsonMap {
        let mut request = payload.clone();
        request.insert("type".into(), "response.create".into());
        let properties = Self::_websocket_properties(&request);
        let history = self.history.lock();
        if let (Some(id), Some(previous_input), Some(previous_output), Some(previous_properties)) = (
            &history.previous_response_id,
            &history.previous_input,
            &history.previous_output,
            &history.previous_properties,
        ) {
            let input = payload.get("input").map(array).unwrap_or_default();
            if properties == *previous_properties {
                if let Some(next) = input
                    .strip_prefix(previous_input.as_slice())
                    .and_then(|tail| tail.strip_prefix(previous_output.as_slice()))
                {
                    // Tool results need their complete history to retain call associations.
                    if !next.iter().any(|v| v["type"] == "function_call_output") {
                        request.insert("input".into(), Value::Array(next.to_vec()));
                        request.insert("previous_response_id".into(), json!(id));
                    }
                }
            }
        }
        request
    }
    pub fn _canonical_output_item(item: &Value) -> Option<Value> {
        match item["type"].as_str() {
            Some("message") if item["role"] == "assistant" => {
                let content = array(&item["content"])
                    .iter()
                    .filter(|part| part["type"] == "output_text")
                    .map(|part| json!({"type":"output_text","text":text(&part["text"])}))
                    .collect::<Vec<_>>();
                Some(json!({"type":"message","role":"assistant","content":content}))
            }
            Some("function_call") => Some(Self::function_call(
                &text(&item["call_id"]),
                &text(&Self::call_name(item)),
                &item["arguments"],
            )),
            _ => None,
        }
    }
    pub async fn _close_websocket(&self) {
        let mut slot = self.websocket.lock().await;
        *self.history.lock() = WebSocketHistory::default();
        if let Some(mut socket) = slot.take() {
            socket.close().await;
        }
    }
    pub fn _websocket_events(&self, payload: JsonMap) -> EventStream {
        let this = self.clone();
        Box::pin(try_stream! {
            // The socket lives outside its slot during a request: cancellation
            // drops the incomplete connection rather than returning it for reuse.
            let mut slot=this.websocket.lock().await;
            let mut socket=match slot.take(){Some(socket)=>socket,None=>this._connect_websocket().await?};
            let request=this._websocket_payload(&payload);
            let mut history=std::mem::take(&mut *this.history.lock());
            socket.send(&request).await?;
            let mut output_text=vec![];let mut output_items:Vec<Value>=vec![];
            loop{
                let event=socket.next_event().await?;
                let kind=event["type"].as_str().unwrap_or_default();
                if kind=="response.output_text.delta"{output_text.push(text(&event["delta"]));}
                if kind=="response.output_item.done"{
                    if let Some(item)=Self::_canonical_output_item(&event["item"]){output_items.push(item);}
                }
                if matches!(kind,"response.completed"|"response.incomplete"){
                    if kind=="response.completed"{
                        let response=&event["response"];
                        if let Some(id)=response["id"].as_str().filter(|s|!s.is_empty()){
                            let completed=array(&response["output"]).iter().filter_map(Self::_canonical_output_item).collect::<Vec<_>>();
                            if !completed.is_empty(){output_items=completed;}
                            else if !output_text.is_empty()&&!output_items.iter().any(|item|item["type"]=="message"){
                                output_items.insert(0,json!({"type":"message","role":"assistant","content":[{"type":"output_text","text":output_text.concat()}]}));
                            }
                            history=WebSocketHistory{
                                previous_response_id:Some(id.into()),
                                previous_input:Some(payload.get("input").map(array).unwrap_or_default().to_vec()),
                                previous_output:Some(output_items),
                                previous_properties:Some(Self::_websocket_properties(&request))
                            };
                        }
                    }
                    *this.history.lock()=history;
                    *slot=Some(socket);
                    drop(slot);
                    yield event;
                    return;
                }
                if matches!(kind,"response.failed"|"error"){
                    socket.close().await;
                    yield event;
                    Err(transport_error("ChatGPT websocket closed before a terminal event"))?;
                    return;
                }
                yield event;
            }
        })
    }

    pub fn _stream_response_events(&self, mut events: EventStream) -> ChunkStream {
        let this = self.clone();
        Box::pin(try_stream! {
            let mut argument_items=HashSet::new();
            let mut reasoning_part:Option<Value>=None;let mut reasoning_ends_with_space=false;
            while let Some(event)=events.next().await{
                let event=event?;
                let kind=event["type"].as_str().unwrap_or_default();
                let mut chunk=AIMessageChunk::default();
                let item=&event["item"];
                let index=int_value(&event["output_index"]).unwrap_or(0);
                match kind{
                    "response.output_text.delta"=>chunk.content=text(&event["delta"]).into(),
                    "response.reasoning_summary_text.delta"|"response.reasoning_text.delta"=>{
                        let mut delta=text(&event["delta"]);if delta.is_empty(){continue}
                        let part=json!([kind,event["item_id"],event["output_index"],event.get("summary_index").unwrap_or(&event["content_index"])]);
                        if reasoning_part.as_ref().is_some_and(|last|last!=&part)&&!reasoning_ends_with_space&&!delta.starts_with(char::is_whitespace){
                            delta.insert(0,' ');
                        }
                        reasoning_part=Some(part);reasoning_ends_with_space=delta.ends_with(char::is_whitespace);
                        chunk.additional_kwargs.insert("reasoning_content".into(),delta.into());
                    }
                    "response.output_item.added" if item["type"]=="function_call"=>{
                        chunk.tool_call_chunks.push(map(json!({"index":index,"id":or(&item["call_id"],item["id"].clone()),"name":Self::call_name(item),"args":""})));
                    }
                    "response.function_call_arguments.delta"=>{
                        argument_items.insert(text(&or(&event["item_id"],event["call_id"].clone())));
                        chunk.tool_call_chunks.push(map(json!({"index":index,"id":event["call_id"],"name":null,"args":text(&event["delta"])})));
                    }
                    "response.output_item.done" if item["type"]=="function_call"=>{
                        let id=text(&or(&item["id"],item["call_id"].clone()));
                        let arguments=if argument_items.contains(&id){String::new()}else{value_text(&or(&item["arguments"],"{}"))};
                        chunk.tool_call_chunks.push(map(json!({"index":index,"id":or(&item["call_id"],item["id"].clone()),"name":Self::call_name(item),"args":arguments,"confirmed":true})));
                    }
                    "response.completed"|"response.incomplete"=>{
                        let response=or(&event["response"],json!({}));
                        log_api_raw(&response,None);
                        this.usage.schedule_chatgpt_usage_refresh(&this._provider_id,true,&this._proxy);
                        let finish=if kind=="response.completed"{json!("stop")}else{or(&response["incomplete_details"]["reason"],"max_output_tokens")};
                        chunk.usage_metadata=Self::_usage(&response["usage"]);
                        chunk.response_metadata=map(json!({"model_name":response.get("model").cloned().unwrap_or_else(||json!(this.model)),
                            "finish_reason":finish,"stream_complete":true}));
                        yield chunk;
                        return;
                    }
                    "response.failed" | "error" => {
                        let error = response_error(&this._provider_name, &event);
                        log_api_raw(&json!({"error": error.message}), None);
                        Err(error)?;
                    }
                    _=>continue
                }
                yield chunk;
            }
            let mut chunk = AIMessageChunk::new("");
            chunk.response_metadata = map(json!({
                "finish_reason": null,
                "stream_complete": false,
                "stream_incomplete": true,
            }));
            yield chunk;
        })
    }
    pub fn _astream_attempt(&self, params: JsonMap) -> ChunkStream {
        let this = self.clone();
        Box::pin(try_stream! {
            if this._websocket_enabled&&!this._websocket_disabled.load(Ordering::Acquire){
                log::debug!("ChatGPT OAuth transport: WebSocket");
                let payload=this._responses_payload(&params,true);
                let mut stream=this._stream_response_events(this._websocket_events(payload));
                let mut yielded=false;
                loop{
                    match stream.next().await{
                        Some(Ok(chunk))=>{yielded=true;yield chunk;}
                        Some(Err(e))=>{
                            drop(stream);
                            if e.is_permanent() || e.kind == ErrorKind::RetryableStreamError {
                                Err(e.clone())?;
                            }
                            this._websocket_disabled.store(true,Ordering::Release);
                            this._close_websocket().await;
                            if yielded{
                                log::warn!("ChatGPT websocket failed after partial response: {e}");
                                Err(e.clone())?;
                            }
                            log::warn!("ChatGPT websocket unavailable, using SSE: {e}");
                            break
                        }
                        None=>return,
                    }
                }
            }
            log::debug!("ChatGPT OAuth transport: SSE");
            let mut stream=this._astream_sse_attempt(params);
            while let Some(chunk)=stream.next().await{yield chunk?;}
        })
    }
    fn sse_events(&self, params: JsonMap) -> EventStream {
        let this = self.clone();
        Box::pin(try_stream! {
            let payload=this._responses_payload(&params,true);
            let mut response=this._open_stream(&params,&payload).await?;
            let status=i64::from(response.response.status().as_u16());
            if status!=200{
                let body=response.bytes().await?;
                let content_type=response.response.headers().get("content-type").and_then(|v|v.to_str().ok()).unwrap_or_default();
                let message=_format_api_error(&this._provider_name,status,&String::from_utf8_lossy(&body),content_type);
                Err(http_failure(&response.response, message, _RETRYABLE_STATUS_CODES.contains(&status)))?;
            }
            let mut stream = response.sse(|s| serde_json::from_str(s));
            while let Some(frame) = stream.next().await {
                if let Event::Data { value, is_error } = frame? {
                    if is_error && !matches!(value["type"].as_str(), Some("error" | "response.failed")) {
                        Err(super::super::sse::invalid_error())?;
                    }
                    yield value;
                }
            }
        })
    }
    pub fn _astream_sse_attempt(&self, params: JsonMap) -> ChunkStream {
        self._stream_response_events(self.sse_events(params))
    }
}
pub fn create_chatgpt_provider(
    definition: &ApiProviderDefinition,
    model_id: &str,
    kwargs: &JsonMap,
) -> ChatGPTProvider {
    let model = definition
        .get_model_info(model_id)
        .map(|info| info.id.as_str())
        .unwrap_or(model_id);
    let mut provider = ChatGPTProvider::new(model);
    provider.apply_options(kwargs);
    provider.temperature = None;
    provider.timeout = if definition.timeout != 0 {
        definition.timeout
    } else {
        300
    };
    provider._provider_name = definition.name.clone();
    provider._provider_id = definition.id.clone();
    provider._proxy = definition.proxy.clone();
    provider._websocket_enabled =
        definition.extra.get("websocket").and_then(Value::as_bool) == Some(true);
    provider.streaming = definition.streaming;
    provider
}
