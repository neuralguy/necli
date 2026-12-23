use super::{
    _retry::{
        _backoff_delay, stream_with_throttle_retry, with_throttle_retry, ErrorKind, ProviderError,
        ProviderResult, RetryObserver, RetryOptions,
    },
    base::{array, get, map, or, Provider, _CREDENTIAL_ROTATE_STATUS_CODES},
    config::number,
};
use crate::{
    application::model_request_scope::{network_timeout, record_completed_model},
    core::{
        model_mapper::{content_to_text, map_model_message, map_token_usage, value_text, truthy},
        models::{
            agent::ModelSelection,
            agent_events::RoundProgressEvent,
            messages::ModelMessage,
            primitives::JsonMap,
            provider_messages::{AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage},
            providers::ModelCapabilities,
            request::ModelRequest,
            streaming::{
                Completed, Failed, ModelEvent, ReasoningDelta, TextDelta, ToolCallDelta,
                UsageUpdate,
            },
            usage::int_value,
        },
        ports::{
            diagnostics::DiagnosticGuard,
            events::EventSink,
            model::{ModelConversation, ModelGateway},
            settings::SettingsPort,
        },
    },
};
use futures::{future::BoxFuture, stream::BoxStream, StreamExt};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::Arc;
use tokio::sync::{mpsc, oneshot};
use uuid::Uuid;

pub fn _provider_defaults(settings: &dyn SettingsPort) -> JsonMap {
    let mut options = JsonMap::new();
    if let Some(t) = settings.get("temperature", Value::Null).as_f64() {
        options.insert("temperature".into(), t.into());
    }
    let tokens = settings.get("max_tokens", 0.into());
    if tokens.is_number() || tokens.is_boolean() {
        if let Some(n) = int_value(&tokens).filter(|n| *n > 0) {
            options.insert("max_tokens".into(), n.into());
        }
    }
    let effort = settings.get("reasoning_effort", "".into());
    if effort.as_str().is_some_and(|s| !s.is_empty()) {
        options.insert("reasoning_effort".into(), effort);
    }
    for mode in ["pro", "fast", "thinking"] {
        if truthy(&settings.get(mode, false.into())) {
            options.insert(mode.into(), true.into());
        }
    }
    options
}
pub fn _native_messages(messages: &[ModelMessage]) -> Result<Vec<BaseMessage>, String> {
    messages
        .iter()
        .map(|message| {
            Ok(match message.role.as_str() {
                "user" => HumanMessage::new(message.content.clone()).into(),
                "assistant" => AIMessage::with_calls(
                    message.content.clone(),
                    message
                        .tool_calls
                        .iter()
                        .map(|call| {
                            map(json!({"id":call.id,"name":call.tool_name,"args":call.args}))
                        })
                        .collect(),
                    JsonMap::new(),
                )
                .into(),
                "system" => SystemMessage::new(message.content.clone()).into(),
                "tool" => ToolMessage::with_call(
                    message.content.clone(),
                    message.tool_call_id.clone(),
                    message.name.clone(),
                )
                .into(),
                other => return Err(format!("Unsupported model message role: {other}")),
            })
        })
        .collect()
}
pub fn _provider_usage(value: &JsonMap) -> JsonMap {
    let mut output = JsonMap::new();
    for (source, target) in [
        ("input_tokens", "input"),
        ("output_tokens", "output"),
        ("cache_read_input_tokens", "cache_read"),
        ("cache_creation_input_tokens", "cache_creation"),
    ] {
        if let Some(v) = value.get(source).filter(|v| truthy(v)) {
            output.insert(target.into(), int_value(v).unwrap_or_default().into());
        }
    }
    if let Some(v) = value
        .get("output_token_details")
        .and_then(|v| v.get("reasoning"))
        .filter(|v| truthy(v))
    {
        output.insert("reasoning".into(), int_value(v).unwrap_or_default().into());
    }
    if let Some(v) = value.get("total_tokens").filter(|v| truthy(v)) {
        output.insert("total".into(), int_value(v).unwrap_or_default().into());
    } else if output.contains_key("input") || output.contains_key("output") {
        let total = get(&output, "input").as_i64().unwrap_or_default()
            + get(&output, "output").as_i64().unwrap_or_default();
        output.insert("total".into(), total.into());
    }
    output
}
pub fn _response_usage(response: &BaseMessage) -> JsonMap {
    let result = _provider_usage(&response.usage_metadata);
    if !result.is_empty() {
        return result;
    }
    let meta = &response.response_metadata;
    let values = or(&get(meta, "token_usage"), get(meta, "usage"));
    if !values.is_object() {
        return JsonMap::new();
    }
    let counts = |v: &Value, key: &str, alt: &str| {
        v.get(key)
            .or_else(|| v.get(alt))
            .and_then(int_value)
            .unwrap_or_default()
    };
    let input = counts(&values, "prompt_tokens", "input_tokens");
    let output = counts(&values, "completion_tokens", "output_tokens");
    let prompt = or(
        &values["prompt_tokens_details"],
        values["input_tokens_details"].clone(),
    );
    let cache = counts(&prompt, "cached_tokens", "cache_read_tokens");
    let details = or(
        &values["completion_tokens_details"],
        values["output_tokens_details"].clone(),
    );
    let reasoning = counts(&details, "reasoning_tokens", "reasoning");
    let mut result = JsonMap::new();
    if input != 0 || output != 0 {
        let total = int_value(&values["total_tokens"])
            .filter(|n| *n != 0)
            .unwrap_or(input + output);
        result = map(json!({"input":input,"output":output,"total":total}));
    }
    if cache != 0 {
        result.insert("cache_read".into(), cache.into());
    }
    if reasoning != 0 {
        result.insert("reasoning".into(), reasoning.into());
    }
    result
}
type Queued = (ModelEvent, Option<oneshot::Sender<()>>);
struct Delivery {
    tx: mpsc::UnboundedSender<Queued>,
    provider: Arc<dyn Provider>,
    sink: Option<Arc<dyn EventSink>>,
    report: bool,
    displayed: Mutex<(String, String)>,
}
impl Delivery {
    fn emit(&self, event: impl Into<ModelEvent>) {
        let _ = self.tx.send((event.into(), None));
    }
    fn publish_model(&self) {
        let Some(sink) = self.sink.as_ref().filter(|_| self.report) else {
            return;
        };
        let model = self.provider.selected_model();
        let router_id = self.provider.router_id().unwrap_or_default().to_owned();
        let provider_id = if self.provider.router_id().is_some() {
            self.provider.selected_provider_id()
        } else {
            String::new()
        };
        let mut displayed = self.displayed.lock();
        if displayed.0 != model || displayed.1 != provider_id {
            *displayed = (model.clone(), provider_id.clone());
            drop(displayed);
            sink.emit(
                &RoundProgressEvent {
                    kind: "model".into(),
                    model,
                    router_id,
                    provider_id,
                    ..Default::default()
                }
                .into(),
            );
        }
    }
}
impl RetryObserver for Delivery {
    fn on_chunk(&self, text: String) -> BoxFuture<'_, ()> {
        Box::pin(async move {
            self.publish_model();
            let (tx, rx) = oneshot::channel();
            if self.tx.send((TextDelta { text }.into(), Some(tx))).is_ok() {
                let _ = rx.await;
            }
        })
    }
    fn on_reasoning_chunk(&self, text: String) {
        self.publish_model();
        self.emit(ReasoningDelta { text });
    }
    fn on_tool_chunk(&self, tools: Vec<JsonMap>) {
        self.publish_model();
        for tool in tools {
            let string = |key: &str| {
                tool.get(key)
                    .filter(|v| truthy(v))
                    .map(value_text)
                    .unwrap_or_default()
            };
            self.emit(ToolCallDelta {
                index: tool.get("index").and_then(int_value).unwrap_or_default(),
                id: string("id"),
                name: string("name"),
                args_chunk: string("args"),
                reset: tool.get("reset").is_some_and(truthy),
                confirmed: tool.get("confirmed").is_some_and(truthy),
            });
        }
    }
    fn on_retry_attempt(&self, attempt: usize, total: usize, err: &ProviderError) {
        if err.kind == ErrorKind::RetryableStreamError {
            if let Some(status) = err
                .status_code
                .filter(|n| _CREDENTIAL_ROTATE_STATUS_CODES.contains(n))
            {
                self.provider
                    .base()
                    ._rotate_api_credential(&format!("HTTP {status} retry {attempt}/{total}"));
            }
        }
    }
}
pub struct ProviderModelConversation {
    pub selection: ModelSelection,
    pub _provider: Arc<dyn Provider>,
    pub settings: Arc<dyn SettingsPort>,
    pub event_sink: Option<Arc<dyn EventSink>>,
    backoff: fn(usize, &ProviderError) -> f64,
}
impl ProviderModelConversation {
    pub fn new(
        selection: ModelSelection,
        provider: Arc<dyn Provider>,
        settings: Arc<dyn SettingsPort>,
        event_sink: Option<Arc<dyn EventSink>>,
    ) -> Self {
        Self {
            selection,
            _provider: provider,
            settings,
            event_sink,
            backoff: _backoff_delay,
        }
    }
    pub fn with_backoff(mut self, backoff: fn(usize, &ProviderError) -> f64) -> Self {
        self.backoff = backoff;
        self
    }
    async fn produce(&self, mut request: ModelRequest, delivery: &Delivery) -> ProviderResult<()> {
        let mut messages = _native_messages(&request.messages)?;
        if !request.native_messages.is_empty() {
            messages = request.native_messages;
        } else if !request.system_prompt.is_empty() {
            messages.insert(0, SystemMessage::new(request.system_prompt).into());
        }
        let mut options = _provider_defaults(self.settings.as_ref());
        for mode in ["pro", "fast"] {
            options.entry(mode).or_insert(false.into());
        }
        options.extend(request.generation_options);
        for (k, v) in [
            ("temperature", json!(request.parameters.temperature)),
            ("max_tokens", json!(request.parameters.max_tokens)),
            ("top_p", json!(request.parameters.top_p)),
        ] {
            if !v.is_null() {
                options.insert(k.into(), v);
            }
        }
        if let Some(tools) = request
            .metadata
            .shift_remove("provider_tools")
            .filter(|v| !array(v).is_empty())
        {
            options.insert("tools".into(), tools);
            options.insert("tool_choice".into(), "auto".into());
        }
        let provider = &delivery.provider;
        provider.refresh_credentials();
        provider.base()._reset_api_credential_index();
        let streaming = request.stream && provider.base().streaming;
        let retry = RetryOptions {
            observer: Some(delivery),
            event_sink: delivery.sink.as_deref(),
            retry_on_error: request.retry_on_error,
            throttle_text: request.throttle_text,
            tool_callback: true,
            backoff: self.backoff,
            ..Default::default()
        };
        let result = if streaming {
            let idle = number(&self.settings.get("stream_idle_timeout", 180.into()))
                .ok_or("Invalid stream idle timeout")?;
            stream_with_throttle_retry(
                || provider.astream(&messages, &options),
                RetryOptions {
                    idle_timeout: Some(network_timeout(idle)),
                    ..retry
                },
            )
            .await?
            .0
        } else {
            with_throttle_retry(|| provider.ainvoke(&messages, &options), retry)
                .await?
                .0
        };
        delivery.publish_model();
        let mut usage_info = _response_usage(&result);
        if usage_info.get("cache_read").is_some_and(truthy)
            || usage_info.get("cache_creation").is_some_and(truthy)
        {
            let (creation, read) = provider.cache_cost_factors();
            usage_info.insert("cache_creation_factor".into(), creation.into());
            usage_info.insert("cache_read_factor".into(), read.into());
        }
        if !usage_info.is_empty() && request.bill_usage {
            provider.spend_usage(&usage_info)?;
        }
        let text = content_to_text(&result.content);
        let mut calls = result.tool_calls;
        for call in &mut calls {
            if !call.get("id").is_some_and(truthy) {
                call.insert(
                    "id".into(),
                    format!("call_{}", &Uuid::new_v4().simple().to_string()[..16]).into(),
                );
            }
        }
        let meta = result.response_metadata;
        let reason = or(
            &get(&result.additional_kwargs, "reasoning_content"),
            or(&get(&meta, "reasoning_content"), ""),
        );
        if !streaming {
            if truthy(&reason) {
                delivery.on_reasoning_chunk(value_text(&reason));
            }
            if !text.is_empty() {
                delivery.on_chunk(text.clone()).await;
            }
        }
        let usage = map_token_usage(&usage_info);
        delivery.emit(UsageUpdate {
            usage: usage.clone(),
        });
        let finish = meta.get("finish_reason");
        let metadata = map(
            json!({"text":text,"raw_text":text,"tool_calls":calls,"reasoning_content":reason,"usage":usage_info,
            "finish_reason":finish,"stream_incomplete":meta.get("stream_incomplete").is_some_and(truthy),"usage_metadata":result.usage_metadata}),
        );
        let message = map_model_message(&metadata)?;
        record_completed_model(|| (provider.selected_provider_id(), provider.selected_model()));
        delivery.emit(Completed {
            message,
            stop_reason: finish.and_then(Value::as_str).unwrap_or_default().into(),
            usage,
            metadata,
        });
        Ok(())
    }
}
impl ModelConversation for ProviderModelConversation {
    fn selection(&self) -> ModelSelection {
        self.selection.clone()
    }
    fn capabilities(&self) -> ModelCapabilities {
        self._provider.model_capabilities()
    }
    fn try_capabilities(&self) -> Result<ModelCapabilities, String> {
        self._provider
            .try_model_capabilities()
            .map_err(|error| format!("{}: {error}", error.name()))
    }
    fn session(&self) -> Arc<dyn std::any::Any + Send + Sync> {
        Arc::new(())
    }
    fn activate(&self) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(())
    }
    fn reset(&self) {}
    fn close_pending_calls(&self, _reason: &str) -> i64 {
        0
    }
    fn record_tool_results(&self, _results: Vec<JsonMap>) {}
    fn close(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
    fn events(&self, request: ModelRequest) -> BoxStream<'_, ModelEvent> {
        Box::pin(async_stream::stream! {
            let(tx,mut rx)=mpsc::unbounded_channel();
            let delivery=Delivery{
                tx,provider:self._provider.fork_with_routing(request.routing_state.clone()),
                sink:request.event_sink.clone().or_else(||self.event_sink.clone()),report:request.report_round_model,displayed:Default::default(),
            };
            // Poll the producer in the same async context, so cancellation and
            // model request scopes propagate even when the stream is dropped.
            let producer=async move{
                let report_error_type = request.report_error_type;
                if let Err(e) = self.produce(request, &delivery).await {
                    let error = if report_error_type {
                        format!("{}: {e}", e.name())
                    } else {
                        e.to_string()
                    };
                    delivery.emit(Failed { error });
                }
            };
            tokio::pin!(producer);
            let mut finished=false;
            loop{
                let next=if finished{rx.recv().await}else{
                    tokio::select!{biased;
                        item=rx.recv()=>item,
                        _=&mut producer=>{finished=true;continue;}
                    }
                };
                let Some((event,consumed))=next else{break};
                yield event;
                if let Some(ack)=consumed{let _=ack.send(());}
            }
        })
    }
    fn invoke(&self, request: ModelRequest) -> BoxFuture<'_, ModelEvent> {
        Box::pin(async move {
            let mut events = self.events(request);
            while let Some(event) = events.next().await {
                if matches!(event, ModelEvent::Completed(_) | ModelEvent::Failed(_)) {
                    return event;
                }
            }
            Failed {
                error: "Model conversation ended without a terminal event".into(),
            }
            .into()
        })
    }
}
pub type ProviderFactory =
    Arc<dyn Fn(&str, &str, &JsonMap) -> Result<Arc<dyn Provider>, String> + Send + Sync>;
pub struct ProviderModelGateway {
    pub provider_factory: ProviderFactory,
    pub settings: Arc<dyn SettingsPort>,
    pub event_sink: Option<Arc<dyn EventSink>>,
    backoff: fn(usize, &ProviderError) -> f64,
}
impl ProviderModelGateway {
    pub fn new(
        provider_factory: ProviderFactory,
        settings: Arc<dyn SettingsPort>,
        event_sink: Option<Arc<dyn EventSink>>,
    ) -> Self {
        Self {
            provider_factory,
            settings,
            event_sink,
            backoff: _backoff_delay,
        }
    }
    pub fn with_backoff(mut self, backoff: fn(usize, &ProviderError) -> f64) -> Self {
        self.backoff = backoff;
        self
    }
}
impl ModelGateway for ProviderModelGateway {
    fn open(&self, selection: ModelSelection) -> Result<Arc<dyn ModelConversation>, String> {
        let provider = (self.provider_factory)(
            &selection.provider_id,
            &selection.model_id,
            &_provider_defaults(self.settings.as_ref()),
        )?;
        Ok(Arc::new(
            ProviderModelConversation::new(
                selection,
                provider,
                self.settings.clone(),
                self.event_sink.clone(),
            )
            .with_backoff(self.backoff),
        ))
    }
    fn close(&self) -> BoxFuture<'_, ()> {
        Box::pin(async {})
    }
}
