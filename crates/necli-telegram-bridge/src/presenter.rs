//! Route typed agent events to Telegram independently of terminal rendering.
use super::{
    bridge::TelegramBridge,
    event_mirror::{format_reasoning, format_status},
    projection::TelegramProjection,
    rich_format::Answer,
    subagent_views::Tracker,
};
use crate::{
    application::agent::{context::get_current_context, working::background_work_pending},
    core::{
        model_mapper::{truthy, value_text},
        models::{
            events::AgentEvent,
            tools::ToolCall,
            usage::{cache_read_part, usage_parts},
        },
        ports::{events::EventSink, settings::SettingsPort},
    },
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::sync::Arc;

pub fn _tool_action(call: &ToolCall) -> &'static str {
    match call.tool_name.as_str() {
        "finish" => return "answer",
        "read" | "read_file" => return "read",
        "compress_history" => return "compress_history",
        "grep" | "web_search" | "web_fetch" | "search_sessions" | "skill"
        | "expand_tool_result" => return "research",
        "shell" => {
            let command = call
                .args
                .get("command")
                .map(value_text)
                .unwrap_or_else(|| call.command.clone());
            let words = command
                .split_whitespace()
                .map(|word| {
                    word.trim_matches(&[';', '|', '&', '(', ')', '"', '\''][..])
                        .rsplit('/')
                        .next()
                        .unwrap()
                })
                .collect::<Vec<_>>();
            let any = |options: &[&str]| options.iter().any(|w| words.contains(w));
            if any(&[
                "pytest", "unittest", "vitest", "jest", "ctest", "ruff", "mypy", "pyright",
            ]) || any(&["test"])
                && any(&["npm", "pnpm", "yarn", "make", "cargo", "go", "uv", "dotnet"])
            {
                return "testing";
            }
            if any(&[
                "ls", "rg", "grep", "find", "head", "tail", "wc", "which", "pwd",
            ]) || any(&["git"]) && any(&["status", "diff", "log", "show"])
            {
                return "research";
            }
        }
        "docx" | "pptx" | "pdf"
            if matches!(
                call.args.get("action").and_then(Value::as_str),
                Some("inspect" | "extract" | "validate" | "export_json")
            ) =>
        {
            return "research"
        }
        _ => {}
    }
    "work"
}
#[derive(Default)]
struct ResponseState {
    last_answer: Option<Answer>,
    response_text: String,
    logged_text: String,
}
impl ResponseState {
    fn record_intermediate_text(&mut self, bridge: &TelegramBridge) {
        let text = self
            .response_text
            .strip_prefix(&self.logged_text)
            .unwrap_or(&self.response_text)
            .trim();
        if !text.is_empty() {
            bridge.record_agent_message(text)
        }
        self.logged_text.clone_from(&self.response_text);
    }
    fn clear(&mut self) {
        self.response_text.clear();
        self.logged_text.clear()
    }
}
pub struct TelegramEventHandler {
    pub bridge: TelegramBridge,
    pub projection: Arc<Mutex<TelegramProjection>>,
    pub settings: Arc<dyn SettingsPort>,
    state: Mutex<ResponseState>,
}
impl TelegramEventHandler {
    pub fn new(
        bridge: TelegramBridge,
        projection: Arc<Mutex<TelegramProjection>>,
        settings: Arc<dyn SettingsPort>,
    ) -> Self {
        Self {
            bridge,
            projection,
            settings,
            state: Default::default(),
        }
    }
    fn show_thinking(&self) -> bool {
        !self.bridge.rich_messages()
            && truthy(&self.settings.get("telegram_show_thinking", true.into()))
    }
    pub fn try_emit(&self, event: &AgentEvent) -> Result<(), String> {
        use AgentEvent::*;
        self.projection.lock().emit(event)?;
        let b = &self.bridge;
        let l = b.localization();
        let mut state = self.state.lock();
        match event {
            BackgroundJobEvent(event) => b.show_background_job(event),
            SubagentRunStarted(e) => b.show_subagent_run(
                &e.run_id,
                Tracker::Projection(self.projection.clone(), e.run_id.clone()),
            ),
            SubagentRunFinished(e) => b.finish_subagent_run(&e.run_id),
            RoundProgressEvent(e) => match e.kind.as_str() {
                "start" | "continue" => {
                    if e.kind == "continue" && b.has_task_preview() {
                        state.record_intermediate_text(b)
                    }
                    *state = Default::default();
                    b.discard_draft();
                    b.show_action("research", true)
                }
                "waiting" => {
                    if b.has_task_preview() && !e.text.is_empty() {
                        state.response_text.clone_from(&e.text);
                        state.record_intermediate_text(b);
                        b.discard_stream()
                    }
                    b.show_action("waiting", false)
                }
                "stream" if e.call == "finish" => b.show_action("answer", true),
                _ => {}
            },
            ModelRetryScheduled(e) => {
                state.clear();
                b.stop_typing();
                b.discard_stream();
                b.show_request_retry(e.attempt, e.total)
            }
            StreamLifecycleEvent(e) if e.kind == "restarted" => b.discard_stream(),
            StreamChunkReceived(e) => {
                b.finish_request_notice(None, false);
                b.start_typing();
                if e.kind == "reasoning" {
                    if self.show_thinking() {
                        b.stream_text(&e.text, "reasoning")
                    }
                } else if matches!(e.kind.as_str(), "text" | "finish") {
                    if e.kind == "text" {
                        state.response_text.clone_from(&e.text)
                    } else {
                        b.show_action("answer", true)
                    }
                    let pending = b.has_task_preview()
                        && get_current_context().is_some_and(|ctx| {
                            ctx.try_lock()
                                .is_some_and(|ctx| background_work_pending(&ctx))
                        });
                    if !pending {
                        b.stream_text(&e.text, "answer")
                    }
                }
            }
            ModelResponseReceived(e) => {
                b.finish_request_notice(
                    e.incomplete.then(|| b.t("tgm.model_incomplete")),
                    e.incomplete,
                );
                let usage = e.usage.as_ref();
                let (input, output) = usage_parts(usage);
                b.update_task_status(true, input, cache_read_part(usage), output);
                b.stop_typing();
                if b.has_task_preview() && !e.cancelled && !e.recorded {
                    state.response_text.clone_from(&e.text);
                    if e.calls
                        .iter()
                        .any(|call| call.get("name").and_then(Value::as_str) != Some("finish"))
                    {
                        state.record_intermediate_text(b)
                    }
                }
                if b.is_silent_turn() {
                    if e.cancelled {
                        b.buffer_silent_answer(&e.text, true)
                    }
                    return Ok(());
                }
                let reasoning = self
                    .show_thinking()
                    .then(|| format_reasoning(&e.reasoning, &l))
                    .flatten();
                let message = Answer::from_model(&e.text, e.cancelled);
                if b.has_task_preview() {
                    if e.cancelled {
                        state.last_answer = message.clone();
                        b.finish_stream(message, reasoning, true)
                    } else if let Some(reasoning) = reasoning {
                        b.finish_reasoning(reasoning)
                    }
                } else {
                    state.last_answer = message.clone();
                    b.finish_stream(message, reasoning, false)
                }
            }
            TurnCompleted(e) => {
                state.clear();
                let last = state.last_answer.take();
                if e.interrupted {
                    b.finish_request_notice(None, false)
                }
                if b.is_silent_turn() {
                    b.buffer_silent_answer(&e.text, e.interrupted)
                } else {
                    let message = Answer::from_model(&e.text, e.interrupted);
                    if message != last && !(e.interrupted && last.is_some_and(|a| a.cancelled)) {
                        b.finish_stream(message, None, true)
                    } else {
                        b.discard_draft()
                    }
                }
            }
            ToolBatchStarted(e) if !e.calls.is_empty() => {
                b.show_action(_tool_action(&e.calls[0]), false)
            }
            ToolStarted(e) => {
                b.show_action(_tool_action(&e.call), false);
                if b.has_task_preview() {
                    state.record_intermediate_text(b)
                }
            }
            ToolFinished(e) => {
                b.record_tool_result(Some(&e.call), &e.result);
                if b.has_task_preview()
                    && ["wait_for_background", "background_task_id"]
                        .iter()
                        .any(|k| e.result.data.get(*k).is_some_and(truthy))
                {
                    return Ok(());
                }
                b.send_tool_result(&e.call, &e.result)
            }
            PlanUpdated(e) => b.show_task_plan(&e.plan),
            StatusChanged(e) => self.on_status(&e.message, &e.level),
            AgentNotice(e) => self.on_status(&b.translate(&e.code, json!(e.parameters)), &e.level),
            _ => {}
        }
        Ok(())
    }
    fn on_status(&self, message: &str, level: &str) {
        if level == "error" && self.bridge.has_task_preview() {
            self.bridge
                .finish_request_notice(Some(message.into()), false)
        } else {
            self.bridge.send(
                format_status(message, level, Some(&self.bridge.localization())),
                false,
            )
        }
    }
}
impl EventSink for TelegramEventHandler {
    fn emit(&self, event: &AgentEvent) {
        if let Err(error) = self.try_emit(event) {
            self.bridge.record(
                "error",
                "telegram.presenter.failed",
                "Telegram event processing failed",
                json!({"exception":error}),
            )
        }
    }
}
