use super::{
    context::SharedContext,
    headless_services::{metadata_text, schemas},
    loop_kernel::{
        request_stream, LoopError, LoopResponse, LoopResult, ModelEventSink, ModelRequestPort,
    },
    main_policies::MainModelAdapter,
    sanitizer::sanitize_response,
    stream::LiveStream,
    stream_execution::StreamExecutionState,
    turn::{current_agent_turn, mark_model_request, mark_response_processing},
    working::finish_working_round,
};
use crate::{
    application::{
        frontend::contracts::api_session,
        model_request_scope::capture_completed_model,
        prompts::runtime_events::format_runtime_event,
        sessions::{
            accounting::{valid_rates, RequestPriceQuote, PRICE_QUOTE},
            service::SharedSession,
        },
    },
    core::{
        model_mapper::{content_to_text, truthy, value_text},
        models::{
            agent_events::{
                AgentNotice, ModelResponseReceived, RoundProgressEvent, StreamLifecycleEvent,
            },
            primitives::JsonMap,
            provider_messages::AIMessage,
            request::ModelRequest,
            streaming::ModelEvent,
            tools::{ToolDescriptor, ToolResult},
        },
        ports::{events::EventSink, model::ModelConversation},
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Instant,
};

pub type SystemPromptCount = Arc<dyn Fn(&str) + Send + Sync>;
pub type Autoprune = Arc<dyn Fn(&JsonMap) -> Result<(), String> + Send + Sync>;
pub type PrepareRequest = Arc<dyn Fn() -> BoxFuture<'static, Result<String, String>> + Send + Sync>;
pub type TextUpdate =
    Arc<dyn for<'a> Fn(&'a LiveStream, &'a str) -> BoxFuture<'a, LoopResult<()>> + Send + Sync>;
pub type SendResult = (
    String,
    Vec<ToolResult>,
    Vec<(String, String)>,
    JsonMap,
    Vec<JsonMap>,
    String,
    String,
    bool,
);

pub struct StreamRequestAdapter {
    pub canonical_request: Mutex<ModelRequest>,
    pub conversation: Arc<dyn ModelConversation>,
    pub model: Arc<Mutex<String>>,
    pub ctx: SharedContext,
    pub session: Option<SharedSession>,
    pub message_num: i64,
    pub on_system_prompt_count: Option<SystemPromptCount>,
    pub on_autoprune: Option<Autoprune>,
    pub on_status_refresh: Option<Arc<dyn Fn() + Send + Sync>>,
    pub execution_state: Mutex<Option<StreamExecutionState>>,
    pub on_prepare_request: Option<PrepareRequest>,
    pub live_model_label: Option<Arc<dyn Fn() -> String + Send + Sync>>,
    pub cancelled: AtomicBool,
    on_text_update: Option<TextUpdate>,
}

#[derive(Default, Clone)]
struct Fields {
    usage: JsonMap,
    reasoning: String,
    finish_reason: Option<String>,
    metadata: JsonMap,
}
impl Fields {
    fn usage(&self) -> Option<JsonMap> {
        (!self.usage.is_empty()).then(|| self.usage.clone())
    }
    fn update_usage(&mut self, usage: &crate::core::models::agent::TokenUsage) {
        self.usage.extend(json!(usage).as_object().unwrap().clone())
    }
}
struct Projection<'a> {
    stream: &'a LiveStream,
    fields: Arc<Mutex<Fields>>,
    on_text_update: Option<&'a TextUpdate>,
}
impl ModelEventSink for Projection<'_> {
    fn consume<'a>(&'a mut self, event: &'a ModelEvent) -> BoxFuture<'a, LoopResult<Option<bool>>> {
        Box::pin(async move {
            match event{
                ModelEvent::TextDelta(e)=>{
                    if let Some(update)=self.on_text_update {update(self.stream,&e.text).await?;}
                    else {self.stream.on_text_update(&e.text).await}
                },
                ModelEvent::ReasoningDelta(e)=>{self.stream.on_reasoning_update(&e.text);self.fields.lock().reasoning=e.text.clone();}
                ModelEvent::ToolCallDelta(e)=>self.stream.on_native_tool_update(&[json!({"index":e.index,"id":e.id,"name":e.name,"args":e.args_chunk,"reset":e.reset,"confirmed":e.confirmed}).as_object().unwrap().clone()]),
                ModelEvent::UsageUpdate(e)=>{let mut f=self.fields.lock();f.usage.clear();f.update_usage(&e.usage);}
                ModelEvent::Completed(e)=>{
                    let mut f=self.fields.lock();
                    f.metadata=e.metadata.clone();
                    f.finish_reason=Some(e.stop_reason.clone());
                    let mut usage=f.metadata.get("usage").and_then(Value::as_object).cloned().unwrap_or_default();
                    usage.extend(std::mem::take(&mut f.usage));f.usage=usage;
                    f.update_usage(&e.usage);
                    let reasoning=metadata_text(&f.metadata,"reasoning_content");
                    if !reasoning.is_empty(){f.reasoning=reasoning}
                }
                ModelEvent::Failed(_)=>{}
            }
            Ok(None)
        })
    }
}
struct ClearRestart(SharedContext);
impl Drop for ClearRestart {
    fn drop(&mut self) {
        self.0.lock().restart_model_request = None
    }
}
struct OnCancelled<'a> {
    adapter: &'a StreamRequestAdapter,
    stream: &'a LiveStream,
    fields: Arc<Mutex<Fields>>,
    armed: bool,
}
impl OnCancelled<'_> {
    fn begin(&self) {
        self.adapter.cancelled.store(true, Ordering::Release);
        self.adapter.sink().emit(
            &AgentNotice {
                code: "agent.interrupted".into(),
                ..Default::default()
            }
            .into(),
        );
    }
    fn finish(&self) -> LoopResult<()> {
        self.stream.stop(true, true);
        let partial = self.stream.buffer().trim().to_owned();
        let fields = self.fields.lock().clone();
        self.adapter.sink().emit(
            &ModelResponseReceived {
                text: partial.clone(),
                usage: fields.usage(),
                reasoning: fields.reasoning.clone(),
                cancelled: true,
                ..Default::default()
            }
            .into(),
        );
        if let Some(session) = self
            .adapter
            .session
            .as_ref()
            .filter(|_| !partial.is_empty())
        {
            let mut s = session.lock();
            let model = self.adapter.model.lock().clone();
            s.add_assistant_message(&partial, &model, 0., fields.usage(), "", false)?;
            s.add_runtime_event(
                &format_runtime_event("response_interrupted", "Interrupted by user")?,
                &model,
            )?;
        }
        finish_working_round(Some(&self.adapter.ctx), false, None);
        Ok(())
    }
}
impl Drop for OnCancelled<'_> {
    fn drop(&mut self) {
        if self.armed {
            self.stream.cancel_pending_executions();
            if !std::thread::panicking() {
                self.begin();
                let _ = self.finish();
            }
        }
    }
}

impl MainModelAdapter for StreamRequestAdapter {
    fn canonical_request(&self) -> ModelRequest {
        self.canonical_request.lock().clone()
    }
    fn set_canonical_request(&self, next: ModelRequest) {
        *self.canonical_request.lock() = next
    }
}
impl ModelRequestPort for StreamRequestAdapter {
    fn request(
        &self,
        schemas: Vec<ToolDescriptor>,
        iteration: i64,
    ) -> BoxFuture<'_, LoopResult<LoopResponse>> {
        Box::pin(async move {
            if let Some(prepare) = &self.on_prepare_request {
                let prompt = prepare().await?;
                self.canonical_request.lock().system_prompt = prompt;
            }
            let mut request = self.canonical_request();
            if let Some(turn) = current_agent_turn() {
                request.routing_state = Some(turn.routing_state)
            }
            request.tools = schemas;
            let reminder = self.compression_reminder(&mut request)?;
            let response = self._request_response(request, iteration).await?;
            if let (Some(session), Some(threshold)) = (&self.session, reminder) {
                session.lock().last_compression_reminder = threshold;
            }
            Ok(LoopResponse::Assistant(response))
        })
    }
}
impl StreamRequestAdapter {
    pub fn new(
        canonical_request: ModelRequest,
        conversation: Arc<dyn ModelConversation>,
        model: &str,
        ctx: SharedContext,
        session: Option<SharedSession>,
    ) -> Self {
        Self {
            canonical_request: Mutex::new(canonical_request),
            conversation,
            model: Arc::new(Mutex::new(model.to_owned())),
            ctx,
            session,
            message_num: 1,
            on_system_prompt_count: None,
            on_autoprune: None,
            on_status_refresh: None,
            execution_state: Mutex::new(None),
            on_prepare_request: None,
            live_model_label: None,
            cancelled: AtomicBool::new(false),
            on_text_update: None,
        }
    }
    pub fn with_text_update(mut self, update: TextUpdate) -> Self {
        self.on_text_update = Some(update);
        self
    }
    fn sink(&self) -> Arc<dyn EventSink> {
        self.ctx.lock().event_handler.clone()
    }
    fn diagnostic(&self, level: &str, event: &str, message: &str, values: Value) {
        let diagnostics = self.ctx.lock().diagnostics.clone();
        if let Some(d) = diagnostics {
            d.record(level, event, message, values.as_object().unwrap())
        }
    }
    fn compression_reminder(&self, request: &mut ModelRequest) -> LoopResult<Option<(usize, i64)>> {
        let Some(session) = &self.session else {
            return Ok(None);
        };
        if !request.tools.iter().any(|t| t.name == "compress_history")
            || request.tool_results.iter().any(|result| {
                result.get("name").is_some_and(|v| v == "compress_history")
                    && result.get("status").is_some_and(|v| v == "ok")
            })
        {
            return Ok(None);
        }

        let session = session.lock();
        let tokens = session.context_tokens()?;
        let threshold = (session.compressions.len(), tokens / 50_000);
        if tokens < 100_000 || threshold <= session.last_compression_reminder {
            return Ok(None);
        }
        drop(session);

        let message = match tokens {
            ..150_000 => format!(
                "Active context: {tokens} tokens. Call compress_history at the next logical breakpoint \
                 if substantial work remains. Preserve all relevant decisions, progress and remaining tasks. \
                 Continue automatically after compression"
            ),
            150_000..200_000 => format!(
                "Active context: {tokens} tokens. You MUST call compress_history at the next logical breakpoint. \
                 Do not start another major stage of work before compression. Resume automatically afterward"
            ),
            _ => format!(
                "CRITICAL: Active context has reached {tokens} tokens. Your next tool call MUST be compress_history. \
                 Preserve all information required to continue the current task. Do not perform any other actions \
                 before compression. Resume automatically afterward"
            ),
        };
        let reminder = format_runtime_event("compression_reminder", &message)?;
        request.extras = if truthy(&request.extras) {
            format!("{}\n\n{reminder}", value_text(&request.extras)).into()
        } else {
            reminder.into()
        };
        Ok(Some(threshold))
    }
    pub async fn send(&self) -> LoopResult<SendResult> {
        let request = ModelRequest {
            tools: schemas(&self.ctx),
            ..self.canonical_request()
        };
        let r = self._request_response(request, self.message_num).await?;
        let state = self
            .execution_state
            .lock()
            .clone()
            .ok_or("Missing execution state")?;
        let meta = &r.response_metadata;
        Ok((
            content_to_text(&r.content),
            state.inline_results,
            state.inline_call_keys,
            r.usage_metadata.clone(),
            r.tool_calls.clone(),
            metadata_text(meta, "reasoning_content"),
            metadata_text(meta, "finish_reason"),
            meta.get("stream_incomplete").is_some_and(truthy),
        ))
    }
    pub async fn _request_response(
        &self,
        request: ModelRequest,
        iteration: i64,
    ) -> LoopResult<AIMessage> {
        loop {
            if let Some(label) = &self.live_model_label {
                *self.model.lock() = label()
            }
            if let Some((response, state)) = self._process(request.clone(), iteration).await? {
                *self.execution_state.lock() = Some(state);
                return Ok(response);
            }
        }
    }
    pub async fn _process(
        &self,
        mut request: ModelRequest,
        iteration: i64,
    ) -> LoopResult<Option<(AIMessage, StreamExecutionState)>> {
        self.cancelled.store(false, Ordering::Release);
        mark_model_request()?;
        let model = self.model.lock().clone();
        let stream = LiveStream::new(&model, self.ctx.clone(), iteration);
        stream.start();
        let stats = self.ctx.lock()._turn_stats.clone();
        let started = Instant::now();
        if let Some(stats) = &stats {
            stats.lock().start_round()
        }
        let fields = Arc::new(Mutex::new(Fields::default()));
        let request_model = Arc::new(Mutex::new(None));
        let mut projection = Projection {
            stream: &stream,
            fields: fields.clone(),
            on_text_update: self.on_text_update.as_ref(),
        };
        let mut cancellation = OnCancelled {
            adapter: self,
            stream: &stream,
            fields: fields.clone(),
            armed: true,
        };
        let mut native_calls = Vec::new();
        let mut response = String::new();
        let processing=async{
            let api_sys=request.system_prompt.clone();
            self.diagnostic("INFO","api.request.start","Model request started",json!({"model":model,"tools":request.tools.len()}));
            request.event_sink=Some(self.sink());
            // The terminal presents type(exc).__name__ immediately before
            // str(exc) when a submitted turn, not startup, fails.
            request.report_error_type = true;
            let outcome=if self.live_model_label.is_none(){
                Some(capture_completed_model(request_model.clone(), request_stream(self.conversation.as_ref(),request,Some(&mut projection))).await?)
            }else{
                let session=api_session(self.conversation.as_ref())?;
                let history=session.lock().messages.clone();
                let notify=Arc::new(tokio::sync::Notify::new());
                let restart={
                    let fields=fields.clone();let notify=notify.clone();
                    Arc::new(move||{if fields.lock().finish_reason.is_none(){notify.notify_one()}})
                };
                let result={
                    self.ctx.lock().restart_model_request=Some(restart);
                    let _clear=ClearRestart(self.ctx.clone());
                    tokio::select!{
                        biased;
                        _=notify.notified()=>None,
                        result=capture_completed_model(request_model.clone(), request_stream(self.conversation.as_ref(),request,Some(&mut projection)))=>Some(result?),
                    }
                };
                if result.is_none(){
                    stream.drain_pending_executions().await?;
                    let execution=stream.execution_state();
                    if execution.inline_calls.is_empty(){
                        session.lock().messages=history;
                        self.sink().emit(&StreamLifecycleEvent{kind:"restarted".into(),model:model.clone(),index:iteration,..Default::default()}.into());
                        self.sink().emit(&RoundProgressEvent{kind:"retry_cleared".into(),..Default::default()}.into());
                        if let Some(stats)=&stats{stats.lock().end_round(started.elapsed().as_secs_f64())}
                        return Ok::<_,LoopError>(false)
                    }
                    let mut session=session.lock();
                    if session.messages.len()>history.len()&&session.messages.last().is_some_and(|m|m.role=="assistant"){session.messages.pop();}
                    response=stream.buffer();
                    native_calls=execution.inline_calls.iter().map(|c|json!({"id":c.id,"name":c.tool_name,"args":c.args}).as_object().unwrap().clone()).collect();
                    session.add_assistant(sanitize_response(&response),Some(native_calls.clone()),&fields.lock().reasoning);
                }
                result
            };
            if let Some(outcome)=outcome{
                let result=outcome.response.ok_or_else(||outcome.stop.and_then(|s|s.error).unwrap_or_else(||"Model response stream ended without a completed response".into()))?;
                response=content_to_text(&result.content);
                native_calls=result.tool_calls.clone();
                let mut f=fields.lock();
                if f.usage.is_empty(){f.usage=result.usage_metadata.clone()}
                let mut metadata=result.response_metadata.clone();
                metadata.extend(std::mem::take(&mut f.metadata));
                f.metadata=metadata;
            }
            let f={let mut fields=fields.lock();let (finish,reasoning)=(fields.finish_reason.clone(),fields.reasoning.clone());
                fields.metadata.insert("text".into(),response.clone().into());
                fields.metadata.insert("finish_reason".into(),json!(finish));
                fields.metadata.insert("reasoning_content".into(),reasoning.into());
                fields.clone()};
            self.sink().emit(&RoundProgressEvent{kind:"retry_cleared".into(),..Default::default()}.into());
            if let Some(count)=&self.on_system_prompt_count{count(&api_sys)}
            if let Some(prune)=&self.on_autoprune{prune(&f.metadata)?}
            if !f.usage.is_empty(){
                let tokens=|key:&str,fallback:&str|f.usage.get(key).filter(|v|truthy(v)).or_else(||f.usage.get(fallback)).and_then(Value::as_i64).unwrap_or(0);
                let input=tokens("input_tokens","prompt_tokens");let output=tokens("output_tokens","completion_tokens");
                let (duration,ttfb)={let s=stream.state.lock();(s.start_time.elapsed().as_secs_f64(),s._ttfb.unwrap_or(0.))};
                if let Some(stats)=&stats{stats.lock().add_api_call(duration,ttfb,input,output)}
                self.diagnostic("INFO","api.request.end","Model request completed",json!({"duration":duration,"ttfb":ttfb,"input_tokens":input,"output_tokens":output,"tool_calls":native_calls.len(),"finish_reason":f.finish_reason}));
            }
            stream.on_text_complete(&response).await;
            self.sink().emit(&ModelResponseReceived{text:response.clone(),usage:f.usage(),reasoning:f.reasoning,calls:native_calls.clone(),incomplete:f.metadata.get("stream_incomplete").is_some_and(truthy),..Default::default()}.into());
            stream.drain_pending_executions().await?;
            stream.stop(true,false);
            Ok(true)
        }.await;
        cancellation.armed = false;
        match processing {
            Ok(false) => return Ok(None),
            Ok(true) => {}
            Err(LoopError::Cancelled) => {
                cancellation.begin();
                stream.cancel_and_drain_pending_executions().await;
                cancellation.finish()?;
                return Err(LoopError::Cancelled);
            }
            Err(LoopError::StreamEarlyAbort) => {
                self.diagnostic(
                    "INFO",
                    "api.stream.aborted",
                    "Stream aborted early",
                    json!({}),
                );
                stream.cancel_and_drain_pending_executions().await;
                stream.stop(true, false);
                response = stream.buffer();
                let f = fields.lock().clone();
                self.sink().emit(
                    &ModelResponseReceived {
                        text: response.clone(),
                        usage: f.usage(),
                        reasoning: f.reasoning,
                        ..Default::default()
                    }
                    .into(),
                );
            }
            Err(error) => {
                self.diagnostic(
                    "ERROR",
                    "api.request.error",
                    &error.to_string(),
                    json!({"duration":stream.state.lock().start_time.elapsed().as_secs_f64()}),
                );
                stream.cancel_and_drain_pending_executions().await;
                stream.stop(true, true);
                self.ctx.lock().waiting_for_background = false;
                self.sink().emit(
                    &RoundProgressEvent {
                        kind: "finish".into(),
                        outcome: Some("failed".into()),
                        error: error.to_string(),
                        ..Default::default()
                    }
                    .into(),
                );
                return Err(error);
            }
        }
        mark_response_processing()?;
        let mut f = fields.lock().clone();
        if let (Some(session), Some((provider_id, model_id))) =
            (&self.session, request_model.lock().take())
        {
            let pricing = session.lock().accounting.pricing.clone();
            let rates = pricing
                .request_pricing(&provider_id, &model_id)
                .and_then(valid_rates);
            let quote = RequestPriceQuote {
                provider_id,
                model_id,
                rates,
            };
            f.usage.insert(PRICE_QUOTE.into(), json!(quote));
        }
        self.sink().emit(
            &RoundProgressEvent {
                kind: "usage".into(),
                index: iteration,
                usage: f.usage(),
                ..Default::default()
            }
            .into(),
        );
        let catalog = self.ctx.lock().tool_catalog.clone();
        let names = native_calls
            .iter()
            .map(|call| metadata_text(call, "name"))
            .filter(|name| {
                catalog
                    .as_ref()
                    .and_then(|c| c.get(name))
                    .is_none_or(|d| d.category != "control")
            })
            .collect();
        self.sink().emit(
            &RoundProgressEvent {
                kind: "calls".into(),
                index: iteration,
                names,
                ..Default::default()
            }
            .into(),
        );
        if let Some(refresh) = &self.on_status_refresh {
            refresh()
        }
        if let Some(stats) = stats {
            stats.lock().end_round(started.elapsed().as_secs_f64())
        }
        let mut message = AIMessage::new(sanitize_response(&response));
        message.tool_calls = native_calls;
        message.usage_metadata = f.usage;
        message.response_metadata = f.metadata;
        Ok(Some((message, stream.execution_state())))
    }
}
