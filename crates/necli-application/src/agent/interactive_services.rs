use super::{
    context::{AgentContext, SharedContext},
    headless_services::{followup_request, metadata_text, result_extras, schemas},
    lifecycle_operations::{self, handle_hard_interrupt},
    loop_kernel::{
        finish_text, has_work_calls, ConversationPort, LoopOutcome, LoopPolicy, LoopResult,
        LoopStop, RunProfile, ToolExecutionPort,
    },
    main_policies::{Continuation, ExecuteBatch, MainModelAdapter},
    messages::build_structured_tool_results,
    requests::AgentRunRequest,
    stream_execution::{StreamAwareExecutor, StreamExecutionState},
    stream_request::StreamRequestAdapter,
    turn::mark_tool_execution,
    working::{
        background_work_pending, begin_background_wait, finish_working_round, wait_for_background,
    },
};
use crate::{
    application::{
        frontend::contracts::api_session,
        prompts::{
            context::{
                FINISH_REQUIRED_CONTINUATION, OUTPUT_LIMIT_CONTINUATION,
                REASONING_LIMIT_CONTINUATION,
            },
            runtime_events::format_runtime_event,
        },
        sessions::accounting::{DERIVED_REPLY_USAGE, PRICE_QUOTE},
        tools::tool_calls::tool_call_identity,
    },
    core::{
        model_mapper::{content_to_text, truthy},
        models::{
            agent::{TurnResult, TurnState},
            agent_events::{
                AgentNotice, ModelResponseReceived, RoundProgressEvent, StreamChunkReceived,
                StreamLifecycleEvent, ToolCommandReceived,
            },
            background::BackgroundTaskNotification,
            primitives::JsonMap,
            provider_messages::AIMessage,
            request::ModelRequest,
            session::Message,
            tools::{ToolCall, ToolDescriptor, ToolResult},
        },
        ports::{
            background::{BackgroundDelivery, BackgroundManager},
            events::EventSink,
            hooks::HookPort,
            model::ModelConversation,
        },
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    any::Any,
    collections::HashSet,
    panic::{catch_unwind, AssertUnwindSafe},
    path::PathBuf,
    sync::{atomic::Ordering, Arc},
};

pub fn recorded_continuation(
    adapter: Arc<dyn MainModelAdapter>,
    _context: SharedContext,
    _conversation: Arc<dyn ModelConversation>,
    execute_batch: ExecuteBatch,
    hooks: Arc<dyn HookPort>,
    background: Arc<dyn BackgroundManager>,
) -> LoopResult<Arc<dyn Continuation>> {
    let adapter: Arc<dyn Any + Send + Sync> = adapter;
    let adapter = adapter
        .downcast::<StreamRequestAdapter>()
        .map_err(|_| "Recorded continuation requires a stream adapter")?;
    Ok(Arc::new(InteractiveServices::new(
        adapter,
        execute_batch,
        hooks,
        background,
    )))
}
pub type PartitionBackground = Arc<
    dyn Fn(
            Vec<BackgroundDelivery>,
            &mut AgentContext,
        ) -> Result<(String, Vec<BackgroundTaskNotification>), String>
        + Send
        + Sync,
>;
pub type StopHooks =
    Arc<dyn Fn(&str, &SharedContext, &dyn HookPort, i64) -> (bool, String) + Send + Sync>;
pub type CollectImages = Arc<dyn Fn(&[ToolResult]) -> Vec<PathBuf> + Send + Sync>;
pub type RefreshStatus = Arc<dyn Fn(Option<&SharedContext>) + Send + Sync>;
#[derive(Default)]
pub struct InteractiveState {
    pub iteration: i64,
    pub auto_continue_count: i64,
    pub stop_hook_count: i64,
    pub final_text: String,
    pub used_tools: bool,
    pub response: Option<AIMessage>,
}
#[derive(Clone, Copy)]
enum ReplyUsage {
    Request,
    AlreadyRecorded,
}
pub struct InteractiveServices {
    pub adapter: Arc<StreamRequestAdapter>,
    pub clean: Arc<dyn Fn(&str) -> String + Send + Sync>,
    pub dedupe: Arc<dyn Fn(Vec<ToolCall>) -> Vec<ToolCall> + Send + Sync>,
    pub collect_images: CollectImages,
    pub partition_background: PartitionBackground,
    pub stop_hooks: StopHooks,
    pub refresh_status: RefreshStatus,
    pub execute_batch: ExecuteBatch,
    pub stop_hook_limit: i64,
    pub hooks: Arc<dyn HookPort>,
    pub background: Arc<dyn BackgroundManager>,
    pub state: Mutex<InteractiveState>,
}
impl InteractiveServices {
    pub fn new(
        adapter: Arc<StreamRequestAdapter>,
        execute_batch: ExecuteBatch,
        hooks: Arc<dyn HookPort>,
        background: Arc<dyn BackgroundManager>,
    ) -> Self {
        Self {
            adapter,
            clean: Arc::new(lifecycle_operations::clean_for_save),
            dedupe: Arc::new(lifecycle_operations::dedupe_tool_calls),
            collect_images: Arc::new(lifecycle_operations::collect_image_paths),
            partition_background: Arc::new(lifecycle_operations::partition_background_results),
            stop_hooks: Arc::new(lifecycle_operations::fire_stop_hooks),
            refresh_status: Arc::new(lifecycle_operations::refresh_agent_status),
            execute_batch,
            stop_hook_limit: 3,
            hooks,
            background,
            state: Mutex::default(),
        }
    }
    fn sink(&self) -> Arc<dyn EventSink> {
        self.adapter.ctx.lock().event_handler.clone()
    }
    fn model(&self) -> String {
        self.adapter.model.lock().clone()
    }
    fn response(&self) -> LoopResult<AIMessage> {
        self.state
            .lock()
            .response
            .clone()
            .ok_or_else(|| "No response recorded".into())
    }
    pub fn current_state(&self) -> StreamExecutionState {
        self.adapter
            .execution_state
            .lock()
            .clone()
            .unwrap_or_default()
    }
    pub fn has_tool_results(&self) -> bool {
        self.adapter
            .execution_state
            .lock()
            .as_ref()
            .is_some_and(|s| !s.inline_results.is_empty())
    }
    pub fn save_assistant(&self, text: &str, intermediate: bool) -> LoopResult<Option<Message>> {
        self.save_assistant_with_usage(text, intermediate, ReplyUsage::Request)
    }
    fn save_assistant_with_usage(
        &self,
        text: &str,
        intermediate: bool,
        source: ReplyUsage,
    ) -> LoopResult<Option<Message>> {
        let Some(session) = &self.adapter.session else {
            return Ok(None);
        };
        let response = self.response()?;
        let usage = if matches!(source, ReplyUsage::AlreadyRecorded) {
            // finish(text) presents its tool result as assistant text after
            // the request and its tool calls have already been recorded.
            JsonMap::from_iter([(DERIVED_REPLY_USAGE.into(), true.into())])
        } else {
            let reported = &response.usage_metadata;
            let tokens = |key: &str| reported.get(key).cloned().unwrap_or_else(|| Value::from(0));
            let mut usage = json!({
                "input":tokens("input_tokens"),
                "output":tokens("output_tokens"),
                "cache_read":tokens("cache_read_tokens"),
            })
            .as_object()
            .unwrap()
            .clone();
            for key in [
                "reasoning",
                "cache_creation",
                "cache_creation_factor",
                "cache_read_factor",
                PRICE_QUOTE,
            ] {
                if let Some(value) = reported.get(key) {
                    usage.insert(key.into(), value.clone());
                }
            }
            usage
        };
        let reasoning = metadata_text(&response.response_metadata, "reasoning_content");
        let message = session.lock().add_assistant_message(
            text,
            &self.model(),
            0.,
            Some(usage),
            &reasoning,
            intermediate,
        )?;
        Ok(Some(message))
    }
    pub fn next_request(
        &self,
        text: &str,
        images: Vec<PathBuf>,
        tool_results: Vec<JsonMap>,
        extras: Option<String>,
        notifications: Vec<BackgroundTaskNotification>,
    ) {
        followup_request(
            self.adapter.as_ref(),
            text,
            images,
            tool_results,
            extras,
            notifications,
            None,
        );
    }
    pub fn retry(&self, text: &str, detail: &str, save_text: &str) -> LoopResult<bool> {
        if !detail.is_empty() {
            self.sink().emit(
                &RoundProgressEvent {
                    kind: "retry".into(),
                    detail: detail.into(),
                    ..Default::default()
                }
                .into(),
            )
        }
        self.save_assistant(save_text, false)?;
        if let Some(session) = &self.adapter.session {
            session.lock().add_runtime_event(text, &self.model())?;
        }
        self.next_request(text, vec![], vec![], None, vec![]);
        Ok(true)
    }
    pub fn complete(&self, text: &str, explicit: bool, already_shown: bool) -> LoopResult<bool> {
        self.complete_with_usage(text, explicit, already_shown, ReplyUsage::Request)
    }
    fn complete_with_usage(
        &self,
        text: &str,
        explicit: bool,
        already_shown: bool,
        usage: ReplyUsage,
    ) -> LoopResult<bool> {
        let ctx = &self.adapter.ctx;
        let final_text = (self.clean)(text).trim().to_owned();
        self.state.lock().final_text = final_text.clone();
        if background_work_pending(&ctx.lock()) {
            if !final_text.is_empty() && !already_shown {
                self.save_assistant_with_usage(&final_text, true, usage)?;
            }
            begin_background_wait(ctx, &final_text)?;
            return Ok(false);
        }
        let count = self.state.lock().stop_hook_count;
        let (blocked, continuation) =
            (self.stop_hooks)(&final_text, ctx, self.hooks.as_ref(), count);
        if blocked && count < self.stop_hook_limit {
            self.state.lock().stop_hook_count += 1;
            self.sink().emit(
                &RoundProgressEvent {
                    kind: "retry".into(),
                    detail: "stop_hook".into(),
                    ..Default::default()
                }
                .into(),
            );
            if explicit {
                self.adapter.set_canonical_request(ModelRequest {
                    extras: continuation.into(),
                    ..self.adapter.canonical_request()
                })
            } else {
                self.next_request(&continuation, vec![], vec![], None, vec![])
            }
            return Ok(true);
        }
        if blocked {
            self.sink().emit(
                &RoundProgressEvent {
                    kind: "finish".into(),
                    detail: "stop_hook_limit".into(),
                    ..Default::default()
                }
                .into(),
            )
        }
        if !already_shown {
            self.save_assistant_with_usage(&final_text, false, usage)?;
        }
        if explicit && !already_shown {
            let iteration = self.state.lock().iteration;
            self.sink().emit(
                &StreamLifecycleEvent {
                    kind: "completed".into(),
                    model: self.model(),
                    index: iteration,
                    text: final_text.clone(),
                    ..Default::default()
                }
                .into(),
            );
            self.sink().emit(
                &ModelResponseReceived {
                    text: final_text,
                    recorded: true,
                    ..Default::default()
                }
                .into(),
            );
        }
        finish_working_round(Some(ctx), false, None);
        Ok(false)
    }
    pub async fn execute(&self, calls: Vec<ToolCall>) -> LoopResult<Vec<ToolResult>> {
        if calls.is_empty() {
            return Ok(vec![]);
        }
        mark_tool_execution()?;
        (self.execute_batch)(calls, self.sink(), self.adapter.ctx.clone()).await
    }
}
struct InteractiveExecutor(Arc<InteractiveServices>);
impl ToolExecutionPort for InteractiveExecutor {
    fn execute<'a>(&'a self, calls: &'a [ToolCall]) -> BoxFuture<'a, LoopResult<Vec<ToolResult>>> {
        Box::pin(async move {
            let executor = StreamAwareExecutor {
                current_state: || self.0.current_state(),
                execute_batch: |calls| self.0.execute(calls),
            };
            executor.execute_with_error(calls).await
        })
    }
}
impl Continuation for InteractiveServices {
    fn profile(self: Arc<Self>) -> RunProfile {
        RunProfile {
            name: "interactive".into(),
            model: self.adapter.clone(),
            executor: Arc::new(InteractiveExecutor(self.clone())),
            policy: self.clone(),
            conversation: self.clone(),
            has_tool_results: Some(Arc::new(move || self.has_tool_results())),
        }
    }
    fn get_schemas(&self) -> Vec<ToolDescriptor> {
        schemas(&self.adapter.ctx)
    }
    fn finish(&self, _request: &AgentRunRequest, outcome: LoopOutcome) -> LoopResult<TurnResult> {
        if outcome.stop_reason == "waiting_background"
            || (outcome.stop_reason == "complete" && self.adapter.ctx.lock().waiting_for_background)
        {
            return Ok(TurnResult {
                state: TurnState::WAITING_BACKGROUND,
                ..Default::default()
            });
        }
        Ok(TurnResult {
            text: self.state.lock().final_text.clone(),
            state: TurnState::COMPLETED,
            ..Default::default()
        })
    }
    fn cancel(&self) -> LoopResult<TurnResult> {
        let ctx = &self.adapter.ctx;
        let response = self.state.lock().response.clone();
        let text = if let Some(response) =
            response.filter(|_| !self.adapter.cancelled.load(Ordering::Acquire))
        {
            handle_hard_interrupt(
                self.adapter.session.as_ref(),
                &content_to_text(&response.content),
                &self.model(),
                Some(response.usage_metadata.clone()),
                ctx,
            )
        } else {
            ctx.lock().tool_cancel_scope = None;
            self.adapter
                .conversation
                .close_pending_calls("interrupted by user");
            finish_working_round(Some(ctx), true, None);
            self.sink().emit(
                &AgentNotice {
                    code: "agent.interrupted".into(),
                    ..Default::default()
                }
                .into(),
            );
            "[Interrupted]".into()
        };
        ctx.lock().interrupted = true;
        Ok(TurnResult {
            text,
            state: TurnState::INTERRUPTED,
            interrupted: true,
            ..Default::default()
        })
    }
}
impl LoopPolicy for InteractiveServices {
    fn before_request(&self, iteration: i64) -> LoopResult<Option<LoopStop>> {
        self.state.lock().iteration = iteration;
        Ok(None)
    }
    fn should_continue(&self, response: &AIMessage, calls: &mut Vec<ToolCall>) -> LoopResult<bool> {
        let ctx = &self.adapter.ctx;
        let text = content_to_text(&response.content);
        let meta = &response.response_metadata;
        let state = self.current_state();
        if ctx.lock().interrupted && !state.inline_results.iter().any(|r| r.fatal) {
            for call in calls.iter() {
                self.sink().emit(
                    &ToolCommandReceived {
                        call: call.clone(),
                        outcome: "skipped_interrupted".into(),
                        ..Default::default()
                    }
                    .into(),
                )
            }
            self.sink().emit(
                &AgentNotice {
                    code: "agent.interrupted".into(),
                    ..Default::default()
                }
                .into(),
            );
            let conversation = ctx
                .lock()
                .conversation
                .clone()
                .ok_or("Conversation not configured")?;
            conversation.close_pending_calls("interrupted by user");
            let final_text = (self.clean)(&text).trim().to_owned();
            self.state.lock().final_text = final_text.clone();
            if !final_text.is_empty() {
                self.save_assistant(&final_text, false)?;
                let event = format_runtime_event("response_interrupted", "Interrupted by user")?;
                if let Some(session) = &self.adapter.session {
                    session.lock().add_runtime_event(&event, &self.model())?;
                }
                api_session(conversation.as_ref())?
                    .lock()
                    .add_user(event, true)
            }
            finish_working_round(Some(ctx), true, None);
            return Ok(false);
        }
        let mut identities: HashSet<_> = calls.iter().map(tool_call_identity).collect();
        for call in state.inline_calls {
            if identities.insert(tool_call_identity(&call)) {
                calls.push(call)
            }
        }
        *calls = (self.dedupe)(std::mem::take(calls));
        if !calls.is_empty() {
            self.state.lock().auto_continue_count = 0;
            let catalog = ctx
                .lock()
                .tool_catalog
                .clone()
                .ok_or("Tool catalog not configured")?;
            if has_work_calls(calls, catalog.as_ref()) {
                self.state.lock().stop_hook_count = 0
            }
        }
        if !calls.is_empty() || self.has_tool_results() {
            self.state.lock().used_tools = true;
            return Ok(true);
        }
        let hit_limit = matches!(
            metadata_text(meta, "finish_reason").to_lowercase().as_str(),
            "length" | "max_tokens" | "max_output_tokens"
        );
        let reasoning_only = !metadata_text(meta, "reasoning_content").trim().is_empty()
            && (self.clean)(&text).trim().is_empty();
        if !meta.get("stream_incomplete").is_some_and(truthy)
            && (hit_limit || reasoning_only)
            && self.state.lock().auto_continue_count < 3
        {
            self.state.lock().auto_continue_count += 1;
            let instruction = if reasoning_only {
                &REASONING_LIMIT_CONTINUATION
            } else {
                &OUTPUT_LIMIT_CONTINUATION
            };
            return self.retry(instruction, "", (self.clean)(&text).trim());
        }
        let background = if ctx.lock().has_running_subagents() {
            vec![]
        } else {
            self.background.drain()
        };
        let (notice, notifications) = (self.partition_background)(background, &mut ctx.lock())?;
        if !notice.is_empty() || !notifications.is_empty() {
            self.save_assistant((self.clean)(&text).trim(), false)?;
            ctx.lock().step_tracker.reset();
            self.next_request("", vec![], vec![], Some(notice), notifications);
            return Ok(true);
        }
        if !self.state.lock().used_tools {
            return self.complete(&text, false, false);
        }
        self.retry(
            &FINISH_REQUIRED_CONTINUATION,
            "finish_required",
            (self.clean)(&text).trim(),
        )
    }
    fn after_tools(
        &self,
        response: &mut AIMessage,
        _calls: &[ToolCall],
        results: &[ToolResult],
    ) -> LoopResult<Option<LoopStop>> {
        if let Some(fatal) = results.iter().find(|r| r.fatal) {
            self.state.lock().final_text = fatal.output.clone();
            finish_working_round(Some(&self.adapter.ctx), false, None);
            return Ok(Some(LoopStop::new("fatal_tool")));
        }
        if wait_for_background(&self.adapter.ctx, results)? {
            self.adapter
                .conversation
                .record_tool_results(self.adapter.canonical_request().tool_results);
            return Ok(Some(LoopStop::new("waiting_background")));
        }
        if let Some(mut text) = finish_text(results) {
            let shown = text.is_empty();
            if shown {
                text = self.state.lock().final_text.clone()
            }
            // The tool loop calls append_tool_results before this hook. The
            // finish text is display-only, from the same recorded request.
            if !self.complete_with_usage(&text, true, shown, ReplyUsage::AlreadyRecorded)? {
                self.adapter
                    .conversation
                    .record_tool_results(self.adapter.canonical_request().tool_results);
                if self.adapter.ctx.lock().waiting_for_background {
                    return Ok(Some(LoopStop::new("waiting_background")));
                }
                response.content = self.state.lock().final_text.clone().into();
                return Ok(Some(LoopStop::new("complete")));
            }
        }
        Ok(None)
    }
}
impl ConversationPort for InteractiveServices {
    fn append_assistant(&self, response: &AIMessage) -> LoopResult<()> {
        let text = (self.clean)(&content_to_text(&response.content));
        let mut state = self.state.lock();
        state.response = Some(response.clone());
        if !text.trim().is_empty() {
            state.final_text = text.trim().to_owned()
        }
        Ok(())
    }
    fn append_tool_results(
        &self,
        native_calls: &[JsonMap],
        results: &mut [ToolResult],
        calls: &[ToolCall],
    ) -> LoopResult<()> {
        let ctx = &self.adapter.ctx;
        let response = self.response()?;
        let text = content_to_text(&response.content);
        let saved = self.save_assistant(&text, false)?;
        let iteration = self.state.lock().iteration;
        let structured = build_structured_tool_results(results, calls, iteration, &ctx.lock())?;
        if let Some(session) = &self.adapter.session {
            let recorded_calls = if !native_calls.is_empty() {
                native_calls.to_vec()
            } else {
                calls
                    .iter()
                    .map(|call| {
                        json!({"id":call.id,"name":call.tool_name,"args":call.args})
                            .as_object()
                            .unwrap()
                            .clone()
                    })
                    .collect()
            };
            let model = self.model();
            let mut session = session.lock();
            session.add_tool_call_message("", &model, Some(recorded_calls))?;
            session.add_tool_result("", &model, Some(structured.clone()))?;
        }
        if results.iter().any(|r| r.fatal) {
            return Ok(());
        }
        (self.refresh_status)(Some(ctx));
        if catch_unwind(AssertUnwindSafe(|| {
            let visible = (self.clean)(&text).trim().to_owned();
            if !visible.is_empty() {
                self.sink().emit(
                    &StreamChunkReceived {
                        text: visible,
                        kind: "tool_prefix".into(),
                        message_id: saved.map(|m| m.id),
                    }
                    .into(),
                )
            }
        }))
        .is_err()
        {
            let diag = ctx.lock().diagnostics.clone();
            if let Some(diag) = diag {
                diag.record(
                    "ERROR",
                    "stream.tool_prefix.error",
                    "Failed to emit tool prefix",
                    &JsonMap::new(),
                )
            }
        }
        let mut extras = result_extras(&mut ctx.lock());
        let mut notifications = vec![];
        if !ctx.lock().has_running_subagents()
            && finish_text(results).is_none()
            && !results
                .iter()
                .any(|r| r.data.get("wait_for_background").is_some_and(truthy))
        {
            let (notice, n) =
                (self.partition_background)(self.background.drain(), &mut ctx.lock())?;
            notifications = n;
            if !notice.is_empty() {
                if !extras.is_empty() {
                    extras.push_str("\n\n")
                }
                extras.push_str(&notice)
            }
        }
        ctx.lock().step_tracker.reset();
        self.next_request(
            "",
            (self.collect_images)(results),
            structured,
            Some(extras),
            notifications,
        );
        Ok(())
    }
    fn append_assistant_only(&self, _response: &AIMessage) -> LoopResult<()> {
        Ok(())
    }
}
