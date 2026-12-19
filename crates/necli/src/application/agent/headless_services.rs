use super::{
    context::{AgentContext, SharedContext},
    lifecycle_operations::{
        clean_for_save, collect_image_paths, dedupe_tool_calls, emit_autoprune_statuses,
        fire_stop_hooks, partition_background_results, prepare_interactive_system_prompt,
    },
    loop_kernel::{
        finish_text, has_work_calls, ConversationPort, LoopError, LoopOutcome, LoopPolicy,
        LoopResult, LoopStop, RunProfile, ToolExecutionPort,
    },
    main_policies::{Continuation, ExecuteBatch, MainModelAdapter, ModelDelivery},
    messages::{_build_result_extras, build_structured_tool_results},
    model_request::{CanonicalModelRequestAdapter, DeliveryCallback, DeliveryEvent},
    requests::AgentRunRequest,
    sanitizer::sanitize_response,
    turn::{mark_model_request, mark_response_processing, mark_tool_execution},
    working::{background_work_pending, begin_background_wait, wait_for_background},
};
use crate::{
    application::{
        prompts::context::{
            FINISH_REQUIRED_CONTINUATION, OUTPUT_LIMIT_CONTINUATION, REASONING_LIMIT_CONTINUATION,
        },
        sessions::service::SharedSession,
    },
    core::{
        model_mapper::{content_to_text, value_text, truthy},
        models::{
            agent::{TokenUsage, TurnResult, TurnState},
            agent_events::RoundProgressEvent,
            background::BackgroundTaskNotification,
            messages::ModelMessage,
            primitives::JsonMap,
            provider_messages::AIMessage,
            request::{ImageInput, ModelRequest},
            streaming::ModelEvent,
            tools::{ToolCall, ToolDescriptor, ToolResult},
        },
        ports::{background::BackgroundManager, hooks::HookPort, model::ModelConversation},
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{path::PathBuf, sync::Arc};

#[derive(Default)]
pub struct CallbackDelivery;
impl ModelDelivery for CallbackDelivery {
    fn create<'a>(
        &'a self,
        mut canonical_request: ModelRequest,
        request: &'a AgentRunRequest,
        context: SharedContext,
        conversation: Arc<dyn ModelConversation>,
        _model: &'a str,
        _session: Option<SharedSession>,
    ) -> BoxFuture<'a, LoopResult<Arc<dyn MainModelAdapter>>> {
        Box::pin(async move {
            canonical_request.system_prompt = prepare_interactive_system_prompt(&context).await?;
            let publish_response: DeliveryCallback = Arc::new(move |event| {
                let ctx = context.clone();
                Box::pin(async move {
                    let sink = ctx.lock().event_handler.clone();
                    match event {
                        DeliveryEvent::Model(event) => {
                            if let ModelEvent::Completed(done) = &event {
                                emit_autoprune_statuses(&ctx, &done.metadata)?
                            }
                            sink.emit(&event.into())
                        }
                        DeliveryEvent::Response(event) => sink.emit(&event.into()),
                    }
                    Ok(None)
                })
            });
            Ok(Arc::new(CanonicalModelRequestAdapter::new(
                conversation,
                canonical_request,
                request.on_chunk.clone(),
                Some(publish_response),
            )) as Arc<dyn MainModelAdapter>)
        })
    }
}
pub fn unrecorded_continuation(
    adapter: Arc<dyn MainModelAdapter>,
    context: SharedContext,
    conversation: Arc<dyn ModelConversation>,
    execute_batch: ExecuteBatch,
    hooks: Arc<dyn HookPort>,
    background: Arc<dyn BackgroundManager>,
) -> LoopResult<Arc<dyn Continuation>> {
    Ok(Arc::new(HeadlessTurnState::new(
        context,
        adapter,
        conversation,
        execute_batch,
        hooks,
        background,
    )))
}
#[derive(Default)]
pub struct HeadlessState {
    pub iteration: i64,
    pub stop_hook_count: i64,
    pub auto_continue_count: i64,
    pub results: Vec<ToolResult>,
    pub finish_retries: i64,
    pub finished: String,
}
pub struct HeadlessTurnState {
    pub execute_batch: ExecuteBatch,
    pub hooks: Arc<dyn HookPort>,
    pub background: Arc<dyn BackgroundManager>,
    pub context: SharedContext,
    pub model: Arc<dyn MainModelAdapter>,
    pub conversation: Arc<dyn ModelConversation>,
    pub state: Mutex<HeadlessState>,
}
pub(super) fn result_extras(context: &mut AgentContext) -> String {
    let mut tracker = std::mem::take(&mut context.step_tracker);
    let extras = _build_result_extras(
        Some(&context.working_dir),
        Some(&mut tracker),
        Some(context),
    );
    context.step_tracker = tracker;
    extras
}
pub(super) fn followup_request(
    adapter: &dyn MainModelAdapter,
    text: &str,
    images: Vec<PathBuf>,
    tool_results: Vec<JsonMap>,
    extras: Option<String>,
    notifications: Vec<BackgroundTaskNotification>,
    persist_text: Option<String>,
) {
    adapter.set_canonical_request(ModelRequest {
        messages: vec![ModelMessage {
            role: "user".into(),
            content: text.into(),
            ..Default::default()
        }],
        images: images
            .into_iter()
            .map(|p| ImageInput {
                path: p.to_string_lossy().into_owned(),
            })
            .collect(),
        tool_results,
        extras: extras
            .filter(|s| !s.is_empty())
            .map_or_else(|| json!({}), Value::String),
        background_notifications: notifications.iter().map(|n| json!(n)).collect(),
        persist_text,
        ..adapter.canonical_request()
    });
}
pub(super) fn metadata_text(m: &JsonMap, key: &str) -> String {
    m.get(key)
        .filter(|v| truthy(v))
        .map(value_text)
        .unwrap_or_default()
}
pub(super) fn schemas(ctx: &SharedContext) -> Vec<ToolDescriptor> {
    let (catalog, mode) = {
        let ctx = ctx.lock();
        (ctx.tool_catalog.clone(), ctx.mode.clone())
    };
    catalog
        .expect("Tool catalog not configured")
        .descriptors(mode.parse().expect("Invalid agent mode"))
}
impl HeadlessTurnState {
    pub fn new(
        context: SharedContext,
        model: Arc<dyn MainModelAdapter>,
        conversation: Arc<dyn ModelConversation>,
        execute_batch: ExecuteBatch,
        hooks: Arc<dyn HookPort>,
        background: Arc<dyn BackgroundManager>,
    ) -> Self {
        Self {
            execute_batch,
            hooks,
            background,
            context,
            model,
            conversation,
            state: Mutex::default(),
        }
    }
    pub fn complete(&self, text: &str) -> bool {
        let final_text = clean_for_save(text).trim().to_owned();
        let count = self.state.lock().stop_hook_count;
        let (blocked, continuation) =
            fire_stop_hooks(&final_text, &self.context, self.hooks.as_ref(), count);
        let sink = self.context.lock().event_handler.clone();
        if blocked && count < 3 {
            self.state.lock().stop_hook_count += 1;
            self.model.set_canonical_request(ModelRequest {
                extras: continuation.into(),
                ..self.model.canonical_request()
            });
            sink.emit(
                &RoundProgressEvent {
                    kind: "retry".into(),
                    detail: "stop_hook".into(),
                    ..Default::default()
                }
                .into(),
            );
            return true;
        }
        if blocked {
            sink.emit(
                &RoundProgressEvent {
                    kind: "finish".into(),
                    detail: "stop_hook_limit".into(),
                    ..Default::default()
                }
                .into(),
            )
        }
        self.state.lock().finished = final_text;
        false
    }
    pub fn next_request(
        &self,
        text: &str,
        images: Vec<PathBuf>,
        tool_results: Vec<JsonMap>,
        extras: Option<String>,
        background_notifications: Vec<BackgroundTaskNotification>,
    ) {
        followup_request(
            self.model.as_ref(),
            text,
            images,
            tool_results,
            extras,
            background_notifications,
            (!text.is_empty()).then(|| text.to_owned()),
        )
    }
}
impl Continuation for HeadlessTurnState {
    fn profile(self: Arc<Self>) -> RunProfile {
        RunProfile {
            name: "main".into(),
            model: self.model.clone(),
            executor: self.clone(),
            policy: self.clone(),
            conversation: self,
            has_tool_results: None,
        }
    }
    fn get_schemas(&self) -> Vec<ToolDescriptor> {
        schemas(&self.context)
    }
    fn cancel(&self) -> LoopResult<TurnResult> {
        self.conversation.close_pending_calls("interrupted by user");
        Err(LoopError::Cancelled)
    }
    fn finish(&self, _request: &AgentRunRequest, outcome: LoopOutcome) -> LoopResult<TurnResult> {
        let state = self.state.lock();
        if outcome.stop_reason == "waiting_background" {
            return Ok(TurnResult {
                state: TurnState::WAITING_BACKGROUND,
                tool_results: state.results.clone(),
                ..Default::default()
            });
        }
        let count = |key: &str| {
            outcome
                .response
                .usage_metadata
                .get(key)
                .and_then(Value::as_i64)
                .unwrap_or(0)
        };
        let usage = TokenUsage {
            input_tokens: count("input_tokens"),
            output_tokens: count("output_tokens"),
            cache_read_tokens: count("cache_read_tokens"),
        };
        Ok(TurnResult {
            text: state.finished.clone(),
            state: TurnState::COMPLETED,
            usage,
            tool_results: state.results.clone(),
            ..Default::default()
        })
    }
}
impl LoopPolicy for HeadlessTurnState {
    fn before_request(&self, iteration: i64) -> LoopResult<Option<LoopStop>> {
        self.state.lock().iteration = iteration;
        mark_model_request()?;
        Ok(None)
    }
    fn should_continue(&self, response: &AIMessage, calls: &mut Vec<ToolCall>) -> LoopResult<bool> {
        mark_response_processing()?;
        let text = sanitize_response(&content_to_text(&response.content));
        *calls = dedupe_tool_calls(std::mem::take(calls));
        if !calls.is_empty() {
            let catalog = self
                .context
                .lock()
                .tool_catalog
                .clone()
                .ok_or("Tool catalog not configured")?;
            let work = has_work_calls(calls, catalog.as_ref());
            let mut state = self.state.lock();
            state.auto_continue_count = 0;
            state.finish_retries = 0;
            if work {
                state.stop_hook_count = 0
            }
            return Ok(true);
        }
        let meta = &response.response_metadata;
        let hit_limit = matches!(
            metadata_text(meta, "finish_reason").to_lowercase().as_str(),
            "length" | "max_tokens" | "max_output_tokens"
        );
        let reasoning_only =
            !metadata_text(meta, "reasoning_content").trim().is_empty() && text.trim().is_empty();
        if !meta.get("stream_incomplete").is_some_and(truthy)
            && (hit_limit || reasoning_only)
            && self.state.lock().auto_continue_count < 3
        {
            self.state.lock().auto_continue_count += 1;
            self.next_request(
                if hit_limit {
                    &OUTPUT_LIMIT_CONTINUATION
                } else {
                    &REASONING_LIMIT_CONTINUATION
                },
                vec![],
                vec![],
                None,
                vec![],
            );
            return Ok(true);
        }
        if self.state.lock().finish_retries >= 3 {
            return Err("RuntimeError: Model did not call finish after three reminders".into());
        }
        self.state.lock().finish_retries += 1;
        self.next_request(&FINISH_REQUIRED_CONTINUATION, vec![], vec![], None, vec![]);
        Ok(true)
    }
    fn after_tools(
        &self,
        response: &mut AIMessage,
        _calls: &[ToolCall],
        results: &[ToolResult],
    ) -> LoopResult<Option<LoopStop>> {
        if let Some(result) = results.iter().find(|r| r.fatal) {
            self.state.lock().finished = result.output.clone();
            return Ok(Some(LoopStop::new("fatal_tool")));
        }
        if wait_for_background(&self.context, results)? {
            self.conversation
                .record_tool_results(self.model.canonical_request().tool_results);
            return Ok(Some(LoopStop::new("waiting_background")));
        }
        if let Some(mut text) = finish_text(results) {
            if text.is_empty() {
                text = self.state.lock().finished.clone()
            }
            if background_work_pending(&self.context.lock()) {
                begin_background_wait(&self.context, &text)?;
                self.conversation
                    .record_tool_results(self.model.canonical_request().tool_results);
                return Ok(Some(LoopStop::new("waiting_background")));
            }
            if !self.complete(&text) {
                self.conversation
                    .record_tool_results(self.model.canonical_request().tool_results);
                response.content = self.state.lock().finished.clone().into();
                return Ok(Some(LoopStop::new("complete")));
            }
        }
        Ok(None)
    }
}
impl ToolExecutionPort for HeadlessTurnState {
    fn execute<'a>(&'a self, calls: &'a [ToolCall]) -> BoxFuture<'a, LoopResult<Vec<ToolResult>>> {
        Box::pin(async move {
            mark_tool_execution()?;
            let sink = self.context.lock().event_handler.clone();
            let mut results =
                (self.execute_batch)(calls.to_vec(), sink, self.context.clone()).await?;
            let images = collect_image_paths(&results);
            let mut notice = String::new();
            let mut notifications = vec![];
            if !self.context.lock().has_running_subagents()
                && finish_text(&results).is_none()
                && !results
                    .iter()
                    .any(|r| r.data.get("wait_for_background").is_some_and(truthy))
            {
                (notice, notifications) = partition_background_results(
                    self.background.drain(),
                    &mut self.context.lock(),
                )?;
            }
            let mut extras = result_extras(&mut self.context.lock());
            if !notice.is_empty() {
                if !extras.is_empty() {
                    extras.push_str("\n\n")
                }
                extras.push_str(&notice)
            }
            let iteration = self.state.lock().iteration;
            let structured = build_structured_tool_results(
                &mut results,
                calls,
                iteration,
                &self.context.lock(),
            )?;
            self.next_request("", images, structured, Some(extras), notifications);
            self.context.lock().step_tracker.reset();
            self.state.lock().results = results.clone();
            Ok(results)
        })
    }
}
impl ConversationPort for HeadlessTurnState {
    fn append_assistant(&self, response: &AIMessage) -> LoopResult<()> {
        let text = clean_for_save(&sanitize_response(&content_to_text(&response.content)));
        if !text.trim().is_empty() {
            self.state.lock().finished = text.trim().to_owned()
        }
        Ok(())
    }
    fn append_tool_results(
        &self,
        _native_calls: &[JsonMap],
        _results: &mut [ToolResult],
        _calls: &[ToolCall],
    ) -> LoopResult<()> {
        Ok(())
    }
    fn append_assistant_only(&self, _response: &AIMessage) -> LoopResult<()> {
        Ok(())
    }
}
