use super::{
    context::{spawn_background, AgentContext, SharedContext},
    messages::{_truncate, gather_proof, DEFAULT_MAX_LEN},
    working::finish_working_round,
};
use crate::{
    application::{
        conversation::ApiSession,
        planning::service::strip_plan_progress,
        prompts::{
            context::{build_stop_hook_continuation, format_background_results},
            runtime_events::format_runtime_event,
        },
        sessions::service::SharedSession,
        tools::tool_calls::tool_call_identity,
    },
    core::{
        model_mapper::{truthy, value_text},
        models::{
            agent_events::{AgentNotice, StatusChanged, StatusRefreshRequested},
            background::BackgroundTaskNotification,
            mode::AgentMode,
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
            usage::int_value,
        },
        ports::{background::BackgroundDelivery, hooks::HookPort},
    },
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    panic::{catch_unwind, AssertUnwindSafe},
    path::{Path, PathBuf},
};

pub async fn stop_background_subagent_tasks(ctx: &SharedContext) {
    let tasks = std::mem::take(&mut ctx.lock().background_tasks);
    for (_, task) in tasks.values() {
        task.abort()
    }
    futures::future::join_all(tasks.into_values().map(|(_, task)| task)).await;
    // Aborting a worker may enqueue its final checkpoint. Collect only after
    // worker cleanup has run. Never hold the context lock across these writes.
    let checkpoints = std::mem::take(&mut ctx.lock().background_checkpoints);
    futures::future::join_all(checkpoints.into_values()).await;
}
pub fn clean_for_save(text: &str) -> String {
    strip_plan_progress(text)
}
fn report(ctx: &SharedContext, level: &str, event: &str, message: &str) {
    let diagnostics = ctx.lock().diagnostics.clone();
    if let Some(d) = diagnostics {
        d.record(level, event, message, &JsonMap::new())
    }
}
pub fn handle_hard_interrupt(
    session: Option<&SharedSession>,
    full_response: &str,
    model: &str,
    last_usage: Option<JsonMap>,
    ctx: &SharedContext,
) -> String {
    ctx.lock().tool_cancel_scope = None;
    let conversation = ctx.lock().conversation.clone();
    let save_partial = || -> Result<(), String> {
        if let Some(session) = session {
            let cleaned = clean_for_save(full_response);
            let partial = cleaned.trim();
            if !partial.is_empty() {
                session.lock().add_assistant_message(
                    partial,
                    model,
                    0.,
                    Some(last_usage.unwrap_or_default()),
                    "",
                    false,
                )?;
                let event = format_runtime_event("response_interrupted", "Interrupted by user")?;
                session.lock().add_runtime_event(&event, model)?;
                if let Some(c) = &conversation {
                    c.session()
                        .downcast::<Mutex<ApiSession>>()
                        .map_err(|_| "Invalid API session")?
                        .lock()
                        .add_user(event, true)
                }
            }
        }
        Ok(())
    };
    if let Err(e) = save_partial() {
        report(ctx, "DEBUG", "session.partial.error", &e)
    }
    if let Some(c) = conversation {
        c.close_pending_calls("interrupted by user");
    }
    if catch_unwind(AssertUnwindSafe(|| {
        finish_working_round(Some(ctx), true, None)
    }))
    .is_err()
    {
        report(
            ctx,
            "DEBUG",
            "turn.finish.error",
            "Unable to finish working round",
        )
    }
    let events = ctx.lock().event_handler.clone();
    events.emit(
        &AgentNotice {
            code: "agent.interrupted".into(),
            ..Default::default()
        }
        .into(),
    );
    "[Interrupted]".into()
}
pub fn refresh_agent_status(ctx: Option<&SharedContext>) {
    if let Some(ctx) = ctx {
        let sink = ctx.lock().event_handler.clone();
        sink.emit(&StatusRefreshRequested {}.into())
    }
}
pub fn partition_background_results(
    results: Vec<BackgroundDelivery>,
    context: &mut AgentContext,
) -> Result<(String, Vec<BackgroundTaskNotification>), String> {
    for result in &results {
        if let BackgroundDelivery::ToolResult(r) = result {
            context.step_tracker.record(
                r,
                &context.working_dir,
                context
                    .file_state
                    .as_deref()
                    .ok_or("File state not configured")?,
            );
        }
    }
    let mut notifications = vec![];
    let mut outputs = vec![];
    for result in results {
        match result {
            BackgroundDelivery::BackgroundTaskNotification(n) => notifications.push(n),
            BackgroundDelivery::ToolResult(r) if !r.output.is_empty() => outputs.push(_truncate(
                r.model_output.as_deref().unwrap_or(&r.output),
                DEFAULT_MAX_LEN,
                context
                    .result_cache
                    .as_deref()
                    .ok_or("Result cache not configured")?,
            )),
            _ => {}
        }
    }
    let notice = if outputs.is_empty() {
        String::new()
    } else {
        format_background_results(&outputs)
    };
    Ok((notice, notifications))
}
pub fn collect_image_paths(results: &[ToolResult]) -> Vec<PathBuf> {
    results
        .iter()
        .flat_map(|r| r.image_path.iter().chain(r.image_paths.iter().flatten()))
        .filter(|p| p.exists())
        .cloned()
        .collect()
}
pub fn dedupe_tool_calls(calls: Vec<ToolCall>) -> Vec<ToolCall> {
    let mut seen = HashSet::new();
    calls
        .into_iter()
        .filter(|c| seen.insert(tool_call_identity(c)))
        .collect()
}
pub fn schedule_system_prompt_count(
    ctx: Option<&SharedContext>,
    session: Option<&SharedSession>,
    api_sys: &str,
    model: &str,
) {
    let (Some(ctx), Some(session)) = (ctx, session.cloned()) else {
        return;
    };
    if api_sys.is_empty() {
        return;
    }
    let (text, model, inner) = (api_sys.to_owned(), model.to_owned(), ctx.clone());
    spawn_background(ctx, "system-prompt-count".into(), async move {
        let Some(counter) = inner.lock().token_counter.clone() else {
            return;
        };
        match tokio::task::spawn_blocking(move || counter.count(&text, &model)).await {
            Err(e) => report(&inner, "DEBUG", "tokens.count.error", &e.to_string()),
            Ok(tokens) => {
                session.lock().system_prompt_tokens = tokens;
                refresh_agent_status(Some(&inner));
            }
        }
    });
}
pub fn emit_autoprune_statuses(ctx: &SharedContext, api_result: &JsonMap) -> Result<(), String> {
    let events = ctx.lock().event_handler.clone();
    for (feature, stats) in api_result
        .get("autoprune")
        .and_then(Value::as_object)
        .into_iter()
        .flatten()
    {
        let int = |key: &str| -> Result<i64, String> {
            let x = stats.get(key).ok_or_else(|| format!("'{key}'"))?;
            int_value(x).ok_or_else(|| format!("invalid integer for {key}: {}", value_text(x)))
        };
        let parameters = json!({"blocks":int("blocks")?,"saved":int("saved_chars")?})
            .as_object()
            .unwrap()
            .clone();
        events.emit(
            &AgentNotice {
                code: format!("autoprune.applied_{feature}"),
                parameters,
                level: "success".into(),
                indent: 0,
            }
            .into(),
        );
    }
    Ok(())
}
pub async fn prepare_interactive_system_prompt(ctx: &SharedContext) -> Result<String, String> {
    let dir = ctx.lock().working_dir.clone();
    let proof = gather_proof(&dir).await;
    let (mode, assembler, builder) = {
        let ctx = ctx.lock();
        (
            ctx.mode.parse::<AgentMode>()?,
            ctx.prompt_assembler
                .clone()
                .ok_or("Prompt assembler not configured")?,
            ctx.prompt_builder
                .clone()
                .ok_or("Prompt builder not configured")?,
        )
    };
    Ok(builder.build(&assembler.assemble(&proof, mode, &dir, "")))
}
pub fn hook_api_route(ctx: &AgentContext) -> JsonMap {
    if let Some(session) = &ctx.api_session {
        let session = session.lock();
        json!({"provider":session.provider_id(),"model":session.model_id()})
            .as_object()
            .unwrap()
            .clone()
    } else {
        JsonMap::new()
    }
}
fn hook(ctx: &SharedContext, hooks: &dyn HookPort, event: &str, mut payload: JsonMap) -> JsonMap {
    let (dir, events) = {
        let c = ctx.lock();
        payload.extend(hook_api_route(&c));
        (c.working_dir.clone(), c.event_handler.clone())
    };
    let outcome = hooks.run(event, payload, Path::new(&dir));
    for message in outcome
        .get("system_messages")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        events.emit(
            &StatusChanged {
                message: value_text(message),
                level: "info".into(),
                ..Default::default()
            }
            .into(),
        )
    }
    outcome
}
fn text(m: &JsonMap, k: &str) -> String {
    m.get(k)
        .filter(|v| truthy(v))
        .map(value_text)
        .unwrap_or_default()
}
pub fn run_user_prompt_hooks(
    user_message: &str,
    ctx: &SharedContext,
    hooks: &dyn HookPort,
) -> Result<String, String> {
    catch_unwind(AssertUnwindSafe(|| {
        let outcome = hook(
            ctx,
            hooks,
            "UserPromptSubmit",
            json!({"prompt":user_message}).as_object().unwrap().clone(),
        );
        if ["blocked", "stop"]
            .iter()
            .any(|k| outcome.get(*k).is_some_and(truthy))
        {
            let sink = ctx.lock().event_handler.clone();
            let reason = text(&outcome, "block_reason");
            if !reason.is_empty() {
                sink.emit(
                    &StatusChanged {
                        message: reason.clone(),
                        level: "warning".into(),
                        ..Default::default()
                    }
                    .into(),
                )
            } else {
                sink.emit(
                    &AgentNotice {
                        code: "hook.prompt_blocked".into(),
                        level: "warning".into(),
                        ..Default::default()
                    }
                    .into(),
                )
            }
            return Err(if reason.is_empty() {
                "Blocked by UserPromptSubmit hook".into()
            } else {
                reason
            });
        }
        Ok(text(&outcome, "context_text"))
    }))
    .unwrap_or_else(|_| {
        report(ctx, "WARNING", "hook.prompt.error", "Prompt hook failed");
        Ok(String::new())
    })
}
pub fn fire_stop_hooks(
    final_text: &str,
    ctx: &SharedContext,
    hooks: &dyn HookPort,
    stop_hook_count: i64,
) -> (bool, String) {
    catch_unwind(AssertUnwindSafe(||{
        let payload=json!({"final_response":final_text,"stop_hook_active":stop_hook_count>0,"stop_hook_count":stop_hook_count}).as_object().unwrap().clone();
        let outcome=hook(ctx,hooks,"Stop",payload);
        if outcome.get("blocked").is_some_and(truthy)&&!outcome.get("stop").is_some_and(truthy){
            return (true,build_stop_hook_continuation(&text(&outcome,"block_reason"),&text(&outcome,"context_text")))
        }
        (false,String::new())
    })).unwrap_or_else(|_|{report(ctx,"WARNING","hook.stop.error","Stop hook failed");(false,String::new())})
}
