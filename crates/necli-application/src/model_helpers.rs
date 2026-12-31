use super::{
    conversation::{ImageReader, SharedApiSession},
    diagnostics::emit,
    model_images::{retain_available_images, ImageDescription},
    model_routes::{ModelRoute, ModelRouteResolver},
    tools::model_schemas::model_tool_schemas,
};
use crate::core::{
    model_mapper::{truthy, value_text},
    models::{
        agent::ModelSelection,
        mode::AgentMode,
        primitives::JsonMap,
        provider_messages::{AIMessage, BaseMessage, HumanMessage, ToolMessage},
        request::ModelRequest,
        streaming::{Completed, ModelEvent},
        tools::ToolCall,
    },
    ports::{
        diagnostics::DiagnosticSink,
        events::EventSink,
        tools::{ToolCatalog, ToolExecutor},
    },
};
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    sync::Arc,
    time::Instant,
};

pub trait HelperRoutes: Send + Sync {
    fn effective_action_route(
        &self,
        action: &str,
        main_provider: &str,
        main_model: &str,
    ) -> ModelRoute;
    fn effective_route(&self, kind: &str, main_provider: &str, main_model: &str) -> ModelRoute;
}
impl HelperRoutes for ModelRouteResolver {
    fn effective_action_route(&self, action: &str, p: &str, m: &str) -> ModelRoute {
        self.effective_action_route(action, p, m)
    }
    fn effective_route(&self, kind: &str, p: &str, m: &str) -> ModelRoute {
        self.effective_route(kind, p, m)
    }
}
pub type PokePrompt = Arc<dyn Fn(&str, &str) -> String + Send + Sync>;
pub type RecapPrompt = Arc<dyn Fn(&str) -> String + Send + Sync>;
type PokeTools = (Arc<dyn ToolCatalog>, Arc<dyn ToolExecutor>, PathBuf);
fn text(response: &Completed) -> String {
    response
        .metadata
        .get("text")
        .map(value_text)
        .unwrap_or_default()
        .trim()
        .to_owned()
}
fn object(value: Value) -> JsonMap {
    value.as_object().unwrap().clone()
}
fn error_type(error: &str) -> &str {
    error
        .split_once(": ")
        .map(|(head, _)| head)
        .filter(|s| s.ends_with("Error"))
        .unwrap_or("RuntimeError")
}
fn error_label(error: &str) -> String {
    if error.starts_with(&format!("{}: ", error_type(error))) {
        error.into()
    } else {
        format!("{}: {error}", error_type(error))
    }
}

/// Execute isolated helper requests without mutating conversation history.
#[derive(Clone)]
pub struct ModelHelperService {
    pub session: SharedApiSession,
    pub routes: Arc<dyn HelperRoutes>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub read_images: ImageReader,
    pub build_poke_prompt: PokePrompt,
    pub build_recap_prompt: RecapPrompt,
    pub image_description_prompt: String,
    poke_tools: Option<PokeTools>,
}
impl ModelHelperService {
    pub fn new(
        session: SharedApiSession,
        routes: Arc<dyn HelperRoutes>,
        diagnostics: Arc<dyn DiagnosticSink>,
        read_images: ImageReader,
        build_poke_prompt: PokePrompt,
        build_recap_prompt: RecapPrompt,
        image_description_prompt: impl Into<String>,
    ) -> Self {
        Self {
            session,
            routes,
            diagnostics,
            read_images,
            build_poke_prompt,
            build_recap_prompt,
            image_description_prompt: image_description_prompt.into(),
            poke_tools: None,
        }
    }
    pub fn configure_poke_tools(
        &mut self,
        catalog: Arc<dyn ToolCatalog>,
        executor: Arc<dyn ToolExecutor>,
        working_directory: &Path,
    ) {
        self.poke_tools = Some((catalog, executor, working_directory.to_owned()));
    }
    fn main(&self) -> ModelRoute {
        let s = self.session.lock();
        ModelRoute::new(s.provider_id(), s.model_id())
    }
    fn action(&self, action: &str) -> ModelRoute {
        let main = self.main();
        self.routes
            .effective_action_route(action, &main.provider_id, &main.model_id)
    }
    fn log(&self, level: &str, event: &str, message: String, exception: Option<&str>) {
        let values = exception.map(|error| object(json!({"exception":error})));
        emit(
            self.diagnostics.as_ref(),
            level,
            event,
            &message,
            values.as_ref(),
        );
    }
    fn failed(&self, kind: &str, started: Instant, error: &str) {
        self.log(
            "error",
            &format!("API {kind} failed"),
            format!(
                "API {kind} failed after {:.1}s: {}",
                started.elapsed().as_secs_f64(),
                error_label(error)
            ),
            Some(error),
        );
    }
    fn done(&self, kind: &str, started: Instant, result: &Completed) -> String {
        let text = text(result);
        self.log(
            "info",
            &format!("API {kind} done"),
            format!(
                "API {kind} done: {} chars in {:.1}s",
                text.chars().count(),
                started.elapsed().as_secs_f64()
            ),
            None,
        );
        text
    }
    #[allow(clippy::too_many_arguments)]
    pub async fn _invoke(
        &self,
        route: &ModelRoute,
        content: Value,
        stream: bool,
        options: Option<JsonMap>,
        event_sink: Option<Arc<dyn EventSink>>,
        native_messages: Option<Vec<BaseMessage>>,
        tools: Vec<JsonMap>,
    ) -> Result<Completed, String> {
        let gateway = self.session.lock().gateway.clone();
        let conversation = gateway.open(ModelSelection {
            provider_id: route.provider_id.clone(),
            model_id: route.model_id.clone(),
            ..Default::default()
        })?;
        let native_messages = native_messages
            .filter(|m| !m.is_empty())
            .unwrap_or_else(|| vec![HumanMessage::new(content).into()]);
        let event = conversation
            .invoke(ModelRequest {
                native_messages,
                metadata: object(json!({"provider_tools":tools})),
                generation_options: options.unwrap_or_default(),
                stream,
                bill_usage: true,
                event_sink,
                ..Default::default()
            })
            .await;
        match event {
            ModelEvent::Failed(e) => Err(e.error),
            ModelEvent::Completed(e) => Ok(e),
            _ => Err("Model helper request ended without a completed response".into()),
        }
    }
    pub async fn compress_history(
        &self,
        compress_prompt: &str,
        action: &str,
    ) -> Result<(String, String), String> {
        let mut route = self.action(action);
        self.log(
            "info",
            "API compress",
            format!(
                "API compress: provider={} model={} prompt_chars={}",
                route.provider_id,
                route.model_id,
                compress_prompt.chars().count()
            ),
            None,
        );
        let started = Instant::now();
        let options = Some(object(json!({"max_tokens":16384})));
        let result = match self
            ._invoke(
                &route,
                compress_prompt.into(),
                true,
                options.clone(),
                None,
                None,
                vec![],
            )
            .await
        {
            Ok(result) => result,
            Err(error) => {
                let main = self.main();
                if route == main {
                    self.failed("compress", started, &error);
                    return Err(error);
                }
                self.log(
                    "warning",
                    "API compress helper failed",
                    format!(
                        "API compress helper failed ({} / {}): {error}; falling back to {} / {}",
                        route.provider_id, route.model_id, main.provider_id, main.model_id
                    ),
                    Some(&error),
                );
                route = main;
                self._invoke(
                    &route,
                    compress_prompt.into(),
                    true,
                    options,
                    None,
                    None,
                    vec![],
                )
                .await?
            }
        };
        Ok((self.done("compress", started, &result), route.model_id))
    }
    pub async fn recap(&self, conversation_text: &str) -> Result<String, String> {
        let route = self.action("recap");
        self.log(
            "info",
            "API recap",
            format!(
                "API recap: provider={} model={} transcript_chars={}",
                route.provider_id,
                route.model_id,
                conversation_text.chars().count()
            ),
            None,
        );
        let started = Instant::now();
        let result = self
            ._invoke(
                &route,
                (self.build_recap_prompt)(conversation_text).into(),
                false,
                None,
                None,
                None,
                vec![],
            )
            .await
            .inspect_err(|error| self.failed("recap", started, error))?;
        Ok(self.done("recap", started, &result))
    }
    pub async fn poke(
        &self,
        question: &str,
        context_block: &str,
        event_sink: Option<Arc<dyn EventSink>>,
    ) -> Result<(String, String), String> {
        let route = self.action("poke");
        self.log(
            "info",
            "API poke",
            format!(
                "API poke: provider={} model={}",
                route.provider_id, route.model_id
            ),
            None,
        );
        let prompt = (self.build_poke_prompt)(question, context_block);
        let descriptors = if let Some((catalog, _, _)) = &self.poke_tools {
            catalog
                .descriptors(AgentMode::AGENT)
                .into_iter()
                .filter(|d| {
                    matches!(
                        d.name.as_str(),
                        "read" | "grep" | "shell" | "web_search" | "web_fetch"
                    )
                })
                .collect()
        } else {
            vec![]
        };
        let options = Some(object(json!({"max_tokens":500})));
        let mut result = self
            ._invoke(
                &route,
                prompt.clone().into(),
                false,
                options.clone(),
                event_sink.clone(),
                None,
                model_tool_schemas(&descriptors),
            )
            .await?;
        let calls: Vec<JsonMap> = match result.metadata.get("tool_calls").filter(|c| truthy(c)) {
            Some(v) => serde_json::from_value(v.clone()).map_err(|e| e.to_string())?,
            None => vec![],
        };
        if !calls.is_empty() {
            let mut assistant = AIMessage::new(
                result
                    .metadata
                    .get("text")
                    .cloned()
                    .unwrap_or_else(|| "".into()),
            );
            assistant.tool_calls = calls.clone();
            assistant.additional_kwargs.insert(
                "reasoning_content".into(),
                result
                    .metadata
                    .get("reasoning_content")
                    .cloned()
                    .unwrap_or_else(|| "".into()),
            );
            let mut messages = vec![HumanMessage::new(prompt.as_str()).into(), assistant.into()];
            for (index, raw) in calls.iter().enumerate() {
                let name = raw.get("name").and_then(Value::as_str).unwrap_or("");
                let id = raw.get("id").and_then(Value::as_str).unwrap_or("");
                let output = if index >= 5 {
                    "[error] Maximum of five tool calls per /poke.".into()
                } else if !descriptors.iter().any(|d| d.name == name) {
                    format!("[error] Tool '{name}' is not available for /poke.")
                } else if let Some(args) = raw.get("args").and_then(Value::as_object) {
                    let command = if name == "shell" {
                        args.get("command").and_then(Value::as_str).unwrap_or("")
                    } else {
                        name
                    };
                    let call = ToolCall {
                        tool_name: name.into(),
                        command: command.into(),
                        args: args.clone(),
                        id: id.into(),
                    };
                    let (_, executor, working_directory) = self
                        .poke_tools
                        .as_ref()
                        .expect("descriptor without executor");
                    match executor.try_execute(call, working_directory).await {
                        Ok(mut outcome) => {
                            crate::tools::shell_output::prepare(&mut outcome);
                            if outcome.status == "error"
                                && outcome.result_kind != crate::tools::shell_output::TEST_REPORT
                            {
                                format!("[error exit={}]\n{}", outcome.exit_code, outcome.output)
                            } else {
                                outcome.output
                            }
                        }
                        Err(error) => format!("[error] {}", error_label(&error)),
                    }
                } else {
                    "[error] Invalid tool arguments.".into()
                };
                messages.push(ToolMessage::with_call(output, id, name).into());
            }
            result = self
                ._invoke(
                    &route,
                    prompt.into(),
                    false,
                    options,
                    event_sink,
                    Some(messages),
                    vec![],
                )
                .await?;
            if result.metadata.get("tool_calls").is_some_and(truthy) {
                return Err("/poke final response attempted additional tool calls".into());
            }
        }
        let mut text = text(&result);
        let mut emotion = "neutral";
        for tag in ["happy", "sad", "surprised", "wink", "neutral"] {
            let prefix = format!("[{tag}]");
            if text.to_lowercase().starts_with(&prefix) {
                emotion = tag;
                text = text[prefix.len()..].trim_start().to_owned();
                break;
            }
        }
        Ok((emotion.into(), text))
    }
    pub async fn insights(&self, prompt: &str, schema: Option<&JsonMap>) -> Result<String, String> {
        let route = self.action("insights");
        let options=schema.map(|schema|object(json!({"response_format":{"type":"json_schema","json_schema":{"name":"insights_analysis","strict":true,"schema":schema}}})));
        self.log(
            "info",
            "API insights",
            format!(
                "API insights: provider={} model={} prompt_chars={} structured={}",
                route.provider_id,
                route.model_id,
                prompt.chars().count(),
                if options.is_some() { "True" } else { "False" }
            ),
            None,
        );
        let started = Instant::now();
        let result = match self
            ._invoke(&route, prompt.into(), false, options, None, None, vec![])
            .await
        {
            Ok(result) => result,
            Err(error) if schema.is_some() && _structured_output_rejected(&error) => {
                self.log(
                    "warning",
                    "API insights retry",
                    format!(
                        "API insights: response_format rejected ({}), retrying without it",
                        error_type(&error)
                    ),
                    Some(&error),
                );
                self._invoke(&route, prompt.into(), false, None, None, None, vec![])
                    .await
                    .inspect_err(|error| self.failed("insights", started, error))?
            }
            Err(error) => {
                self.failed("insights", started, &error);
                return Err(error);
            }
        };
        Ok(self.done("insights", started, &result))
    }
    pub async fn describe_images(
        &self,
        mut image_paths: Vec<PathBuf>,
    ) -> Result<ImageDescription, String> {
        let main = self.main();
        let route = self
            .routes
            .effective_route("image", &main.provider_id, &main.model_id);
        let mut content = (self.read_images)(&image_paths)?;
        let deleted = retain_available_images(&mut image_paths, &content);
        content.retain(|part| part["type"] == "image_url");
        if content.is_empty() {
            let text = if deleted.is_empty() {
                "[No readable images were available for description.]".into()
            } else {
                String::new()
            };
            return Ok(ImageDescription { text, deleted });
        }
        content.insert(
            0,
            json!({"type":"text","text":self.image_description_prompt}),
        );
        self.log(
            "info",
            "API image description",
            format!(
                "API image description: provider={} model={} images={}",
                route.provider_id,
                route.model_id,
                image_paths.len()
            ),
            None,
        );
        let result = self
            ._invoke(&route, content.into(), false, None, None, None, vec![])
            .await
            .map_err(|error| {
                format!(
                    "Image model {} / {} failed: {error}",
                    route.provider_id, route.model_id
                )
            })?;
        Ok(ImageDescription {
            text: text(&result),
            deleted,
        })
    }
}

pub fn _structured_output_rejected(exc: &str) -> bool {
    let message = exc.to_lowercase();
    ["response_format", "json_schema", "structured output"]
        .iter()
        .any(|s| message.contains(s))
}
