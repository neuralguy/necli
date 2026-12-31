use super::{
    agent::turn::current_agent_turn,
    context_pruner::{prune_edits, PruneOptions},
    conversation::{ApiSession, ImageReader, SharedApiSession},
    diagnostics::{correlate, emit, transcript_agent, transcript_user},
    history_mapper::{
        _pending_native_tool_calls, build_native_tool_messages, close_pending_native_tool_calls,
    },
    model_images::{
        replace_images_with_text, retain_available_images, ImageDescription, IMAGE_DELETED,
    },
    prompts::runtime_events::{
        event_user_message, format_runtime_event, is_runtime_event, runtime_user_message,
    },
};
use crate::core::{
    model_mapper::{map_model_message, map_token_usage, truthy, value_text},
    models::{
        agent::ModelSelection,
        background::BackgroundTaskNotification,
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage},
        providers::ModelCapabilities,
        request::ModelRequest,
        streaming::{
            Completed, Failed, ModelEvent, ReasoningDelta, TextDelta, ToolCallDelta, UsageUpdate,
        },
        tools::ToolDescriptor,
        usage::int_value,
    },
    ports::{
        diagnostics::{DiagnosticGuard, DiagnosticSink},
        events::EventSink,
        model::{ModelConversation, ModelGateway},
        result_cache::ResultCachePort,
    },
};
use futures::{future::BoxFuture, Stream, StreamExt};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    any::Any,
    fmt,
    path::{Path, PathBuf},
    pin::Pin,
    sync::Arc,
};
use tokio::sync::{mpsc, oneshot};

pub fn _background_notification_message(
    notification: &BackgroundTaskNotification,
    cache: &dyn ResultCachePort,
) -> Result<HumanMessage, String> {
    if matches!(notification.status.as_str(), "completed" | "failed") {
        if let Some((_, summary)) =
            crate::tools::shell_output::compact(&notification.output, notification.exit_code)
        {
            return runtime_user_message(
                "background_task",
                &format!("Task: {}\n{summary}", notification.task_id),
            );
        }
    }
    let output_ref = cache.store(&notification.output);
    let offset = notification
        .output
        .char_indices()
        .rev()
        .nth(4095)
        .map_or(0, |p| p.0);
    let preview = &notification.output[offset..];
    let content = format_runtime_event(
        "background_task",
        &[
            format!("Task: {}", notification.task_id),
            if notification.source_tool_call_id.is_empty() {
                format!("Command: {}", notification.command)
            } else {
                format!("Tool call: {}", notification.source_tool_call_id)
            },
            format!("Status: {}", notification.status),
            format!("Exit code: {}", notification.exit_code),
            format!("Working directory: {}", notification.cwd),
            format!("Output reference: {output_ref} (expand_tool_result)"),
            format!(
                "Output truncated: {}",
                if offset > 0 { "True" } else { "False" }
            ),
            format!("Output preview:\n{preview}"),
        ]
        .join("\n"),
    )?;
    event_user_message(&content)
}
pub fn _without_external_changes(text: &str) -> String {
    const START: &str = "[NECLI EVENT: external_file_changes]\n";
    const END: &str = "\n[END NECLI EVENT]";
    let mut text = text.to_owned();
    loop {
        let Some(start) = text.find(START) else {
            return text;
        };
        if start > 0 && text.as_bytes()[start - 1] != b'\n' {
            return text;
        }
        let from = start + START.len();
        let Some(relative) = text[from..].find(END) else {
            return text;
        };
        let end = from + relative + END.len();
        if end < text.len() && text.as_bytes()[end] != b'\n' {
            return text;
        }
        text.replace_range(start..end, "");
        text = text.trim().to_owned();
    }
}

pub type PruneOptionsFactory =
    Arc<dyn Fn(&ModelCapabilities) -> Option<PruneOptions> + Send + Sync>;
pub type Sanitizer = Arc<dyn Fn(&str) -> String + Send + Sync>;
pub type DescribeImages =
    Arc<dyn Fn(Vec<PathBuf>) -> BoxFuture<'static, Result<ImageDescription, String>> + Send + Sync>;
pub type ChunkCallback<T> = Arc<dyn Fn(T) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;
pub fn sync_callback<T: Send + 'static>(
    callback: impl Fn(T) + Send + Sync + 'static,
) -> ChunkCallback<T> {
    Arc::new(move |value| {
        callback(value);
        Box::pin(async { Ok(()) })
    })
}

/// The positions are the shared identities between the transient request and
/// persistent history. A prompt inserted at the front has no such identity.
pub async fn _prune_history(
    session: &SharedApiSession,
    messages: Vec<BaseMessage>,
    persisted: &[(usize, usize)],
    capabilities: &ModelCapabilities,
    diagnostics: Arc<dyn DiagnosticSink>,
    prune_options: &PruneOptionsFactory,
) -> Result<(Vec<BaseMessage>, JsonMap), String> {
    let Some(options) = prune_options(capabilities) else {
        return Ok((messages, JsonMap::new()));
    };
    let (mut messages, (edits, stats)) = tokio::task::spawn_blocking(move || {
        let result = prune_edits(&messages, options, diagnostics.as_ref())?;
        Ok::<_, String>((messages, result))
    })
    .await
    .map_err(|e| e.to_string())??;
    if !edits.is_empty() {
        // An intervening request may have changed a persistent entry while
        // pruning ran off-thread. Only replace matching originals.
        {
            let mut session = session.lock();
            for &(request_index, history_index) in persisted {
                let Some(replacement) = edits.get(&request_index) else {
                    continue;
                };
                if let Some(message) = session
                    .messages
                    .get_mut(history_index)
                    .filter(|m| **m == messages[request_index])
                {
                    *message = replacement.clone();
                }
            }
        }
        for (index, replacement) in edits {
            messages[index] = replacement;
        }
    }
    Ok((messages, stats))
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct InvocationError {
    pub kind: String,
    pub message: String,
    pub cause: Option<Box<InvocationError>>,
}
impl From<String> for InvocationError {
    fn from(error: String) -> Self {
        let (kind, message) = error
            .split_once(": ")
            .filter(|(k, _)| {
                k.ends_with("Error") || k.ends_with("Timeout") || *k == "RouterRoutesUnavailable"
            })
            .unwrap_or(("RuntimeError", &error));
        Self {
            kind: kind.into(),
            message: message.into(),
            cause: None,
        }
    }
}
impl From<&str> for InvocationError {
    fn from(s: &str) -> Self {
        Self::from(s.to_owned())
    }
}
impl fmt::Display for InvocationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}
impl std::error::Error for InvocationError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        self.cause.as_deref().map(|e| e as _)
    }
}
impl InvocationError {
    pub fn labeled(&self) -> String {
        format!("{}: {}", self.kind, self.message)
    }
}

#[derive(Clone, Default)]
pub struct SendOptions {
    pub text: Option<String>,
    pub system_prompt: String,
    pub on_chunk: Option<ChunkCallback<String>>,
    pub tools: Vec<JsonMap>,
    pub images: Vec<PathBuf>,
    pub on_reasoning_chunk: Option<ChunkCallback<String>>,
    pub on_tool_chunk: Option<ChunkCallback<Vec<JsonMap>>>,
    pub tool_results: Option<Vec<JsonMap>>,
    pub extras: Option<String>,
    pub background_notifications: Vec<BackgroundTaskNotification>,
    pub result_cache: Option<Arc<dyn ResultCachePort>>,
    pub persist_text: Option<String>,
    pub model: Option<String>,
    pub generation_options: JsonMap,
    pub event_sink: Option<Arc<dyn EventSink>>,
}
impl SendOptions {
    pub fn new(text: impl Into<String>) -> Self {
        Self {
            text: Some(text.into()),
            ..Default::default()
        }
    }
}
fn object(value: Value) -> JsonMap {
    let Value::Object(map) = value else {
        unreachable!("expected a JSON object")
    };
    map
}
fn description_block(
    session: &SharedApiSession,
    paths: &[PathBuf],
    description: ImageDescription,
) -> String {
    let mut blocks = vec![IMAGE_DELETED.to_owned(); description.deleted.len()];
    if !description.text.is_empty() {
        blocks.push(format!(
            "<image_descriptions>\n{}\n</image_descriptions>",
            description.text
        ));
    }
    let mut s = session.lock();
    for path in paths {
        let value = if description.deleted.contains(path) {
            IMAGE_DELETED.to_owned()
        } else {
            description.text.clone()
        };
        s.image_description_cache
            .insert(path.to_string_lossy().into_owned(), value);
    }
    blocks.join("\n")
}
fn join_text(text: &str, description: &str) -> String {
    [text, description]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n\n")
}
fn contains_image(parts: &[Value]) -> bool {
    parts
        .iter()
        .any(|v| v.get("type").and_then(Value::as_str) == Some("image_url"))
}
fn image_message(parts: Vec<Value>, paths: &[PathBuf], synthetic: bool) -> BaseMessage {
    let mut msg = HumanMessage::new(parts);
    if synthetic {
        msg.additional_kwargs
            .insert("synthetic".into(), true.into());
    }
    if !paths.is_empty() {
        msg.additional_kwargs
            .insert("image_paths".into(), json!(paths));
    }
    msg.into()
}
fn normalize_path(path: &Path) -> PathBuf {
    let mut normalized = PathBuf::new();
    for component in path.components() {
        if !matches!(component, std::path::Component::CurDir) {
            normalized.push(component)
        }
    }
    if normalized.as_os_str().is_empty() {
        PathBuf::from(".")
    } else {
        normalized
    }
}
struct PartialResponse<'a> {
    owner: &'a ModelInvocationService,
    selection: ModelSelection,
    raw_text: String,
    reasoning: String,
    armed: bool,
}
impl Drop for PartialResponse<'_> {
    fn drop(&mut self) {
        if !self.armed {
            return;
        }
        let partial = (self.owner.sanitize)(&self.raw_text);
        if partial.trim().is_empty() {
            return;
        }
        let mut session = self.owner.session.lock();
        if session.selection == self.selection {
            session.add_assistant(partial.trim(), None, "");
            session.add_user(
                format_runtime_event("response_interrupted", "Interrupted by user").unwrap(),
                true,
            );
        }
    }
}

#[derive(Clone)]
pub struct ModelInvocationService {
    pub session: SharedApiSession,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cache: Arc<dyn ResultCachePort>,
    pub owns_cache: bool,
    pub read_images: ImageReader,
    pub sanitize: Sanitizer,
    pub prune_options: PruneOptionsFactory,
    pub describe_images: Option<DescribeImages>,
    pub image_mode: String,
}
impl ModelInvocationService {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        session: SharedApiSession,
        diagnostics: Arc<dyn DiagnosticSink>,
        cache: Arc<dyn ResultCachePort>,
        read_images: ImageReader,
        sanitize: Sanitizer,
        prune_options: PruneOptionsFactory,
        describe_images: Option<DescribeImages>,
        image_mode: impl Into<String>,
        owns_cache: bool,
    ) -> Self {
        session.lock().read_images = Some(read_images.clone());
        Self {
            session,
            diagnostics,
            cache,
            read_images,
            sanitize,
            prune_options,
            describe_images,
            image_mode: image_mode.into(),
            owns_cache,
        }
    }
    pub fn close(&self) {
        if self.owns_cache {
            self.cache.close();
        }
    }
    async fn execute(
        &self,
        conversation: &dyn ModelConversation,
        request: ModelRequest,
        options: &SendOptions,
        partial: &mut PartialResponse<'_>,
    ) -> Result<JsonMap, InvocationError> {
        let mut events = conversation.events(request);
        while let Some(event) = events.next().await {
            match event {
                ModelEvent::TextDelta(delta) => {
                    partial.raw_text = delta.text;
                    if let Some(callback) = &options.on_chunk {
                        callback(partial.raw_text.clone()).await?;
                    }
                }
                ModelEvent::ReasoningDelta(delta) => {
                    partial.reasoning = delta.text;
                    if let Some(callback) = &options.on_reasoning_chunk {
                        callback(partial.reasoning.clone()).await?;
                    }
                }
                ModelEvent::ToolCallDelta(d) => {
                    if let Some(callback) = &options.on_tool_chunk {
                        callback(vec![object(json!({"index":d.index,"id":d.id,"name":d.name,"args":d.args_chunk,"reset":d.reset,"confirmed":d.confirmed}))]).await?;
                    }
                }
                ModelEvent::Completed(response) => return Ok(response.metadata),
                ModelEvent::Failed(failure) => return Err(failure.error.into()),
                ModelEvent::UsageUpdate(_) => {}
            }
        }
        Err("Model conversation ended without a terminal response".into())
    }
    async fn replace_failed_images(
        &self,
        messages: &mut [BaseMessage],
        indices: &[usize],
    ) -> Result<(), InvocationError> {
        let describe = self
            .describe_images
            .as_ref()
            .ok_or("image description service unavailable")?;
        for &i in indices {
            let paths = messages[i]
                .additional_kwargs
                .get("image_paths")
                .cloned()
                .ok_or("KeyError: image_paths")?;
            let images = serde_json::from_value::<Vec<PathBuf>>(paths.clone())
                .map_err(|e| format!("ValueError: {e}"))?;
            let description = describe(images.clone()).await?;
            let block = description_block(&self.session, &images, description);
            replace_images_with_text(std::slice::from_mut(&mut messages[i]), &block);
            let mut s = self.session.lock();
            for history in &mut s.messages {
                if history.additional_kwargs.get("image_paths") == Some(&paths) {
                    replace_images_with_text(std::slice::from_mut(history), &block);
                }
            }
        }
        Ok(())
    }
    pub async fn send(&self, mut options: SendOptions) -> Result<JsonMap, InvocationError> {
        let (request_id, selection, gateway) = {
            let mut session = self.session.lock();
            session.request_count += 1;
            (
                session.request_count,
                session.selection.clone(),
                session.gateway.clone(),
            )
        };
        let diagnostics = self.diagnostics.as_ref();
        correlate(diagnostics, &object(json!({"request":request_id})));
        let text = options.text.as_deref().unwrap_or("");
        if options.tool_results.is_none() {
            transcript_user(diagnostics, text, Some(request_id));
        }
        let provider = &selection.provider_id;
        let model = options
            .model
            .as_deref()
            .filter(|s| !s.is_empty())
            .unwrap_or(&selection.model_id);
        let conversation = gateway.open(ModelSelection {
            provider_id: provider.clone(),
            model_id: model.into(),
            ..Default::default()
        })?;
        emit(diagnostics,"info","api.request.start","",json!({"provider":provider,"model":model,"request":request_id,"preview":text.chars().take(2000).collect::<String>()}).as_object());
        options.images = options.images.iter().map(|p| normalize_path(p)).collect();
        let images = &mut options.images;
        let mut description = String::new();
        if !images.is_empty() && self.image_mode == "all" {
            if let Some(describe) = &self.describe_images {
                let value = describe(images.clone()).await?;
                description = description_block(&self.session, images, value);
            }
        }
        let mut messages = self.session.lock().messages.clone();
        let offset = usize::from(!options.system_prompt.is_empty());
        let mut persisted = (0..messages.len())
            .map(|i| (i + offset, i))
            .collect::<Vec<_>>();
        if offset > 0 {
            messages.insert(0, SystemMessage::new(options.system_prompt.as_str()).into());
        }
        let pending = _pending_native_tool_calls(&messages);
        let cache = options.result_cache.as_ref().unwrap_or(&self.cache);
        let notifications = options
            .background_notifications
            .iter()
            .map(|n| _background_notification_message(n, cache.as_ref()).map(BaseMessage::from))
            .collect::<Result<Vec<_>, _>>()?;
        let image_parts = if !images.is_empty() && description.is_empty() {
            let parts = (self.read_images)(images)?;
            let deleted = retain_available_images(images, &parts);
            if !deleted.is_empty() {
                let mut s = self.session.lock();
                for path in deleted {
                    s.image_description_cache
                        .insert(path.to_string_lossy().into_owned(), IMAGE_DELETED.into());
                }
            }
            parts
        } else {
            Vec::new()
        };
        let history_start = messages.len();
        let with_tools = !pending.is_empty() && options.tool_results.is_some();
        let history_end;
        if with_tools {
            let results = build_native_tool_messages(
                &pending,
                options.tool_results.as_deref().unwrap_or_default(),
            )?;
            messages.extend(results.into_iter().map(BaseMessage::from));
            messages.extend(notifications);
            if !description.is_empty() {
                let mut image = HumanMessage::new(description.as_str());
                image
                    .additional_kwargs
                    .insert("synthetic".into(), true.into());
                messages.push(image.into());
            } else if !image_parts.is_empty() {
                messages.push(image_message(image_parts.clone(), images, true));
            }
            history_end = messages.len();
        } else if options.tool_results.as_ref().is_some_and(|r| !r.is_empty()) {
            return Err("Received tool results without pending native tool calls; the session/tool-call history is inconsistent.".into());
        } else {
            messages.extend(notifications);
            history_end = messages.len();
            if !description.is_empty() {
                messages.push(HumanMessage::new(join_text(text, &description)).into());
            } else if !image_parts.is_empty() {
                let mut parts = image_parts.clone();
                if !text.is_empty() {
                    parts.insert(0, json!({"type":"text","text":text}));
                }
                messages.push(image_message(parts, images, false));
            } else if !text.trim().is_empty() {
                let user = if is_runtime_event(text) {
                    event_user_message(text)?
                } else {
                    HumanMessage::new(text)
                };
                messages.push(user.into());
            }
        }
        if let Some(extra) = options.extras.as_deref().filter(|s| !s.trim().is_empty()) {
            let user = if is_runtime_event(extra) {
                event_user_message(extra)?
            } else {
                runtime_user_message("runtime_context", extra)?
            };
            messages.push(user.into());
        }
        {
            let mut session = self.session.lock();
            persisted.extend((history_start..history_end).zip(session.messages.len()..));
            session
                .messages
                .extend_from_slice(&messages[history_start..history_end]);
            if !with_tools {
                let mut history_text =
                    _without_external_changes(options.persist_text.as_deref().unwrap_or(text));
                if !description.is_empty() {
                    history_text = join_text(&history_text, &description);
                }
                if !image_parts.is_empty() {
                    let mut parts = image_parts;
                    if !history_text.is_empty() {
                        parts.insert(0, json!({"type":"text","text":history_text}));
                    }
                    session.messages.push(image_message(parts, images, true));
                } else if !history_text.is_empty() {
                    let synthetic = is_runtime_event(&history_text);
                    session.add_user(history_text, synthetic);
                }
            }
        }
        let (messages, prune_stats) = _prune_history(
            &self.session,
            messages,
            &persisted,
            &conversation.try_capabilities()?,
            self.diagnostics.clone(),
            &self.prune_options,
        )
        .await?;
        let image_messages = messages
            .iter()
            .enumerate()
            .filter(|(_, m)| m.content.as_array().is_some_and(|p| contains_image(p)))
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        let fallback = self.image_mode == "fallback"
            && !image_messages.is_empty()
            && self.describe_images.is_some();
        let mut partial = PartialResponse {
            owner: self,
            selection: selection.clone(),
            raw_text: String::new(),
            reasoning: String::new(),
            armed: true,
        };
        // Move the transient history and model-facing schemas all the way to
        // the gateway. Only the image fallback needs a second, editable copy.
        let tools = std::mem::take(&mut options.tools);
        let request = ModelRequest {
            native_messages: messages,
            metadata: JsonMap::from_iter([(
                "provider_tools".into(),
                Value::Array(tools.into_iter().map(Value::Object).collect()),
            )]),
            generation_options: std::mem::take(&mut options.generation_options),
            stream: options.on_chunk.is_some(),
            bill_usage: true,
            retry_on_error: !fallback,
            // Preserve the concrete provider failure through Failed.error so
            // history gets "[Error: PermanentAPIError]", not a generic error.
            report_error_type: true,
            event_sink: options.event_sink.clone(),
            routing_state: current_agent_turn().map(|t| t.routing_state),
            ..Default::default()
        };
        let retry = fallback.then(|| request.clone());
        let result = self
            .execute(conversation.as_ref(), request, &options, &mut partial)
            .await;
        let result = match (result, retry) {
            (Err(error), Some(mut retry)) => {
                emit(
                    diagnostics,
                    "info",
                    "API image fallback",
                    "API image fallback: describing images for a text-only retry",
                    None,
                );
                match self
                    .replace_failed_images(&mut retry.native_messages, &image_messages)
                    .await
                {
                    Ok(()) => {
                        partial.raw_text.clear();
                        partial.reasoning.clear();
                        retry.retry_on_error = true;
                        self.execute(conversation.as_ref(), retry, &options, &mut partial)
                            .await
                    }
                    Err(mut helper_error) => {
                        emit(
                            diagnostics,
                            "warning",
                            "API image fallback",
                            &format!(
                                "API image fallback: image description failed: {}",
                                helper_error.labeled()
                            ),
                            json!({"exception":helper_error.message}).as_object(),
                        );
                        helper_error.cause = Some(Box::new(error));
                        Err(helper_error)
                    }
                }
            }
            (result, _) => result,
        };
        partial.armed = false;
        let mut result = match result {
            Ok(result) => result,
            Err(error) => {
                let mut text = (self.sanitize)(&partial.raw_text);
                if text.trim().is_empty() {
                    text = format!("[Error: {}]", error.kind);
                }
                self.session
                    .lock()
                    .add_assistant(text, None, &partial.reasoning);
                return Err(error);
            }
        };
        let raw_text = result
            .get("raw_text")
            .or_else(|| result.get("text"))
            .map(value_text)
            .unwrap_or_else(|| partial.raw_text.clone());
        let reasoning = result
            .get("reasoning_content")
            .map(value_text)
            .unwrap_or_else(|| partial.reasoning.clone());
        let calls: Option<Vec<JsonMap>> = result
            .get("tool_calls")
            .filter(|c| truthy(c))
            .map(|v| serde_json::from_value(v.clone()))
            .transpose()
            .map_err(|e| format!("ValueError: {e}"))?;
        let n = calls.as_ref().map_or(0, Vec::len);
        let sanitized = (self.sanitize)(&raw_text);
        self.session
            .lock()
            .add_assistant(sanitized, calls, &reasoning);
        let usage = result.get("usage").and_then(Value::as_object);
        let tokens = |key: &str| {
            usage
                .and_then(|u| u.get(key))
                .and_then(int_value)
                .unwrap_or_default()
        };
        transcript_agent(
            diagnostics,
            &raw_text,
            tokens("cache_read"),
            tokens("input"),
            n as i64,
            request_id,
            provider,
            model,
        );
        result
            .entry("text")
            .or_insert_with(|| raw_text.clone().into());
        result.entry("raw_text").or_insert(raw_text.into());
        result.entry("tool_calls").or_insert_with(|| json!([]));
        result
            .entry("reasoning_content")
            .or_insert(reasoning.into());
        result.entry("usage").or_insert_with(|| json!({}));
        result.entry("finish_reason").or_insert(Value::Null);
        result.entry("stream_incomplete").or_insert(false.into());
        result.insert(
            "autoprune".into(),
            prune_stats
                .get("features")
                .cloned()
                .unwrap_or_else(|| json!({})),
        );
        emit(
            diagnostics,
            "info",
            "api.request.complete",
            "",
            json!({"provider":provider,"model":model,"request":request_id}).as_object(),
        );
        Ok(result)
    }
}

pub type SchemaProvider = Arc<dyn Fn(&[ToolDescriptor]) -> Vec<JsonMap> + Send + Sync>;
pub type InvokerFactory = Arc<dyn Fn(SharedApiSession) -> ModelInvocationService + Send + Sync>;
type QueueItem = (ModelEvent, Option<oneshot::Sender<()>>);
type Producer = mpsc::UnboundedSender<QueueItem>;
pub type ApplicationSend =
    Arc<dyn Fn(SendOptions) -> BoxFuture<'static, Result<JsonMap, InvocationError>> + Send + Sync>;

struct PreparedInvocation {
    history: Vec<BaseMessage>,
    options: SendOptions,
    report_error_type: bool,
}

/// Adapt canonical requests and lifecycle to application invocation.
pub struct ApplicationModelConversation {
    pub session: SharedApiSession,
    pub invoker: ModelInvocationService,
    pub schema_provider: SchemaProvider,
    invocation_send: Option<ApplicationSend>,
}
impl ApplicationModelConversation {
    pub fn new(
        session: SharedApiSession,
        invoker: ModelInvocationService,
        schema_provider: SchemaProvider,
    ) -> Self {
        Self {
            session,
            invoker,
            schema_provider,
            invocation_send: None,
        }
    }
    pub fn with_send(mut self, send: ApplicationSend) -> Self {
        self.invocation_send = Some(send);
        self
    }
    pub fn try_record_tool_results(&self, results: Vec<JsonMap>) -> Result<(), String> {
        let mut session = self.session.lock();
        let pending = _pending_native_tool_calls(&session.messages);
        session.messages.extend(
            build_native_tool_messages(&pending, &results)?
                .into_iter()
                .map(BaseMessage::from),
        );
        Ok(())
    }
    // Validate the full envelope before appending anything to the next turn.
    // In particular a bad trailing role or notification must not leave the
    // preceding messages in the session for a subsequent, unrelated request.
    fn prepare(
        &self,
        mut request: ModelRequest,
        queue: &Producer,
    ) -> Result<PreparedInvocation, String> {
        let text = request
            .messages
            .pop_if(|message| message.role == "user")
            .map(|message| match message.content {
                Value::String(text) => text,
                other => value_text(&other),
            })
            .unwrap_or_default();
        let mut history = Vec::with_capacity(request.messages.len());
        let mut deferred = vec![];
        for message in request.messages {
            let native = match message.role.as_str() {
                "user" => match message.content.as_str().filter(|s| is_runtime_event(s)) {
                    Some(event) if !request.tool_results.is_empty() => {
                        deferred.push(event.to_owned());
                        continue;
                    }
                    Some(event) => event_user_message(event)?.into(),
                    None => HumanMessage::new(message.content).into(),
                },
                "assistant" => {
                    let mut assistant = AIMessage::new(message.content);
                    assistant.tool_calls = message
                        .tool_calls
                        .iter()
                        .map(|c| object(json!({"id":c.id,"name":c.tool_name,"args":c.args})))
                        .collect();
                    assistant.into()
                }
                "system" => SystemMessage::new(message.content).into(),
                "tool" => {
                    ToolMessage::with_call(message.content, message.tool_call_id, message.name)
                        .into()
                }
                _ => return Err(format!("Unsupported model message role: {}", message.role)),
            };
            history.push(native);
        }
        let tools = (self.schema_provider)(&request.tools);
        let mut parameters = request.generation_options;
        if let Some(t) = request.parameters.temperature {
            parameters.insert("temperature".into(), t.into());
        }
        if let Some(n) = request.parameters.max_tokens {
            parameters.insert("max_tokens".into(), n.into());
        }
        if let Some(p) = request.parameters.top_p {
            parameters.insert("top_p".into(), p.into());
        }
        if truthy(&request.extras) {
            deferred.push(value_text(&request.extras));
        }
        let extras = (!deferred.is_empty()).then(|| deferred.join("\n\n"));
        let on_chunk: Option<ChunkCallback<String>> = if request.stream {
            let sender = queue.clone();
            Some(Arc::new(move |text| {
                let queue = sender.clone();
                Box::pin(async move {
                    let (tx, rx) = oneshot::channel();
                    if queue.send((TextDelta { text }.into(), Some(tx))).is_err() {
                        return Ok(());
                    }
                    rx.await.map_err(|_| "closed response stream".to_owned())
                })
            }))
        } else {
            None
        };
        let reasoning = queue.clone();
        let on_reasoning_chunk = sync_callback(move |text| {
            let _ = reasoning.send((ReasoningDelta { text }.into(), None));
        });
        let fragments = queue.clone();
        let on_tool_chunk = sync_callback(move |tools: Vec<JsonMap>| {
            for tool in tools {
                let get = |key: &str| {
                    tool.get(key)
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .to_owned()
                };
                let delta = ToolCallDelta {
                    index: tool.get("index").and_then(int_value).unwrap_or(0),
                    id: get("id"),
                    name: get("name"),
                    args_chunk: get("args"),
                    reset: tool.get("reset").is_some_and(truthy),
                    confirmed: tool.get("confirmed").is_some_and(truthy),
                };
                let _ = fragments.send((delta.into(), None));
            }
        });
        let options = SendOptions {
            text: Some(text),
            system_prompt: request.system_prompt,
            on_chunk,
            on_reasoning_chunk: Some(on_reasoning_chunk),
            on_tool_chunk: Some(on_tool_chunk),
            tools,
            images: request.images.into_iter().map(|p| p.path.into()).collect(),
            tool_results: (!request.tool_results.is_empty()).then_some(request.tool_results),
            extras,
            background_notifications: request
                .background_notifications
                .into_iter()
                .map(serde_json::from_value)
                .collect::<Result<_, _>>()
                .map_err(|e| e.to_string())?,
            result_cache: request.result_cache,
            persist_text: request.persist_text,
            generation_options: parameters,
            event_sink: request.event_sink,
            ..Default::default()
        };
        Ok(PreparedInvocation {
            history,
            options,
            report_error_type: request.report_error_type,
        })
    }

    async fn produce(&self, request: ModelRequest, queue: Producer) -> Result<(), String> {
        let PreparedInvocation {
            history,
            options,
            report_error_type,
        } = self.prepare(request, &queue)?;
        if !history.is_empty() {
            self.session.lock().messages.extend(history);
        }
        let result = if let Some(send) = &self.invocation_send {
            send(options).await
        } else {
            self.invoker.send(options).await
        }
        .map_err(|e| {
            if report_error_type {
                e.labeled()
            } else {
                e.to_string()
            }
        })?;
        let usage = map_token_usage(
            result
                .get("usage")
                .and_then(Value::as_object)
                .unwrap_or(&JsonMap::new()),
        );
        let _ = queue.send((
            UsageUpdate {
                usage: usage.clone(),
            }
            .into(),
            None,
        ));
        let completed = Completed {
            message: map_model_message(&result)?,
            stop_reason: result
                .get("finish_reason")
                .and_then(Value::as_str)
                .unwrap_or("")
                .into(),
            usage,
            metadata: result,
        };
        let _ = queue.send((completed.into(), None));
        Ok(())
    }
}
impl ModelConversation for ApplicationModelConversation {
    fn selection(&self) -> ModelSelection {
        self.session.lock().selection.clone()
    }
    fn capabilities(&self) -> ModelCapabilities {
        self.try_capabilities().unwrap_or_default()
    }
    fn try_capabilities(&self) -> Result<ModelCapabilities, String> {
        self.session.lock().capabilities()
    }
    fn session(&self) -> Arc<dyn Any + Send + Sync> {
        self.session.clone()
    }
    fn activate(&self) -> Box<dyn DiagnosticGuard + '_> {
        Box::new(())
    }
    fn reset(&self) {
        self.session.lock().messages.clear();
    }
    fn close_pending_calls(&self, reason: &str) -> i64 {
        close_pending_native_tool_calls(&mut self.session.lock(), reason)
    }
    fn record_tool_results(&self, results: Vec<JsonMap>) {
        self.try_record_tool_results(results)
            .expect("invalid tool results")
    }
    fn events(&self, request: ModelRequest) -> Pin<Box<dyn Stream<Item = ModelEvent> + Send + '_>> {
        // Drive the producer in the same task so dropping the stream cancels it
        // synchronously and the caller's turn and network scope stay active.
        Box::pin(async_stream::stream! {
            let (queue, receiver) = mpsc::unbounded_channel::<QueueItem>();
            let producer = async move {
                if let Err(error) = self.produce(request, queue.clone()).await {
                    let _ = queue.send((Failed { error }.into(), None));
                }
            };
            tokio::pin!(producer);
            // Release the receive half before dropping the producer. A producer
            // flushing partial output while unwinding must not wait for a dead consumer.
            let mut receiver = receiver;
            let mut done = false;
            loop {
                let item = tokio::select! {
                    biased;
                    item = receiver.recv() => item,
                    _ = &mut producer, if !done => {
                        // Retained callbacks can own senders beyond the end of
                        // an invocation. Drain queued events, not those senders.
                        receiver.close();
                        done = true;
                        continue;
                    }
                };
                let Some((event, consumed)) = item else { break };
                yield event;
                if let Some(consumed) = consumed {
                    let _ = consumed.send(());
                }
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
                error: "Model conversation ended without a terminal response".into(),
            }
            .into()
        })
    }
    fn close(&self) -> BoxFuture<'_, ()> {
        Box::pin(async move {
            self.close_pending_calls("conversation closed");
            self.invoker.close();
        })
    }
}
pub struct ApplicationModelGateway {
    pub gateway: Arc<dyn ModelGateway>,
    pub invoker_factory: InvokerFactory,
    pub schema_provider: SchemaProvider,
}
impl ApplicationModelGateway {
    pub fn new(
        gateway: Arc<dyn ModelGateway>,
        invoker_factory: InvokerFactory,
        schema_provider: SchemaProvider,
    ) -> Self {
        Self {
            gateway,
            invoker_factory,
            schema_provider,
        }
    }
    pub fn open_application(&self, selection: ModelSelection) -> ApplicationModelConversation {
        let mut session = ApiSession::new(
            &selection.provider_id,
            &selection.model_id,
            self.gateway.clone(),
            None,
        );
        session.selection = selection;
        let session = Arc::new(Mutex::new(session));
        let invoker = (self.invoker_factory)(session.clone());
        ApplicationModelConversation::new(session, invoker, self.schema_provider.clone())
    }
}
impl ModelGateway for ApplicationModelGateway {
    fn open(&self, selection: ModelSelection) -> Result<Arc<dyn ModelConversation>, String> {
        Ok(Arc::new(self.open_application(selection)))
    }
    fn close(&self) -> BoxFuture<'_, ()> {
        self.gateway.close()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn provider_exceptions_retain_class_and_plain_message_for_their_consumers() {
        for kind in [
            "PermanentAPIError",
            "ReadTimeout",
            "StreamIdleTimeout",
            "RouterRoutesUnavailable",
        ] {
            let labeled = format!("{kind}: test provider: отказ");
            let failure = InvocationError::from(labeled.clone());
            assert_eq!(failure.kind, kind);
            assert_eq!(failure.labeled(), labeled);
            assert_eq!(failure.to_string(), "test provider: отказ");
        }
    }
    #[test]
    fn strip_only_complete_standalone_change_events() {
        let event = format_runtime_event("external_file_changes", "file.rs updated").unwrap();
        assert_eq!(
            _without_external_changes(&format!("hi\n{event}\nend")),
            "hi\n\nend"
        );
        assert_eq!(
            _without_external_changes(&format!("quoted {event}")),
            format!("quoted {event}")
        );
        assert_eq!(
            _without_external_changes(&format!("{event} and")),
            format!("{event} and")
        );
    }
}
