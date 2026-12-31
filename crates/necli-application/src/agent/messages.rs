use super::{
    context::{AgentContext, SharedContext},
    file_changes::{diff_file_states, format_changes_block},
    project_stats::StepTracker,
};
use crate::core::{
    models::{
        effects::ContextRetention,
        primitives::JsonMap,
        tools::{ToolCall, ToolExecutionRecord, ToolResult},
    },
    ports::result_cache::ResultCachePort,
};
use crate::tools::shell_output;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    path::{Component, Path, PathBuf},
    time::Instant,
};

pub const DEFAULT_MAX_LEN: usize = 50000;
pub fn _truncate(text: &str, max_len: usize, result_cache: &dyn ResultCachePort) -> String {
    let count = text.chars().count();
    if max_len < 160 || count <= max_len {
        return text.to_owned();
    }
    let result_id = result_cache.store(text);
    let half = max_len / 2 - 80;
    let head: String = text.chars().take(half).collect();
    // A zero-length suffix starts at the beginning, preserving the full text.
    let tail: String = text
        .chars()
        .skip(if half == 0 { 0 } else { count - half })
        .collect();
    let shown = head.chars().count() + tail.chars().count();
    let skipped = count - shown;
    format!("... [{shown} of {count} chars shown, {skipped} skipped — expand via call expand_tool_result {{\"id\": \"{result_id}\"}}] ...\n\n{head}\n\n... [output omitted] ...\n\n{tail}")
}

pub async fn gather_proof(working_dir: &str) -> String {
    format!(
        "Working directory: {working_dir}\nToday's date: {}",
        chrono::Local::now().format("%a %b %d %Y")
    )
}
pub type FormatContext = fn(&Value) -> Result<String, String>;
pub fn _build_first_message_impl(
    user_text: &str,
    history: Option<&Value>,
    session_dir: Option<&str>,
    context: &AgentContext,
    format_context: impl FnOnce(&Value) -> Result<String, String>,
) -> Result<String, String> {
    let mut parts = vec![];
    if let Some(dir) = session_dir.filter(|p| !p.is_empty()) {
        let notes = context
            .session_notes
            .as_ref()
            .ok_or("Session notes not configured")?
            .read(Path::new(dir))?;
        if !notes.is_empty() {
            parts.push(format!("\n{notes}"))
        }
    }
    if let Some(history) = history.filter(|v| crate::core::model_mapper::truthy(v)) {
        parts.push(format!("\n{}", format_context(history)?))
    }
    if parts.is_empty() {
        return Ok(user_text.to_owned());
    }
    parts.push(format!("\n{user_text}"));
    Ok(parts.join("\n").trim_start_matches('\n').to_owned())
}
pub async fn build_first_message(
    user_text: &str,
    history: Option<&Value>,
    session_dir: Option<&str>,
    context: &SharedContext,
    format_context: impl FnOnce(&Value) -> Result<String, String>,
) -> Result<String, String> {
    let diag = context.lock().diagnostics.clone();
    let _span = diag.as_ref().map(|d| {
        d.span(
            "context.build",
            json!({"message_type":"first_message"}).as_object().unwrap(),
        )
    });
    _build_first_message_impl(
        user_text,
        history,
        session_dir,
        &context.lock(),
        format_context,
    )
}

pub fn prepare_tool_result(result: &mut ToolResult, result_cache: &dyn ResultCachePort) {
    shell_output::prepare(result);
    if result.result_kind == shell_output::TEST_REPORT {
        return;
    }
    let output = result
        .model_output
        .get_or_insert_with(|| result.output.clone());
    if result.name != "read" && !result.full_content && output.len() > DEFAULT_MAX_LEN {
        *output = _truncate(output, DEFAULT_MAX_LEN, result_cache);
    }
}

pub fn prepare_worker_result(result: &mut ToolResult, result_cache: &dyn ResultCachePort) {
    prepare_tool_result(result, result_cache);
    if result.status == "error" && result.result_kind != shell_output::TEST_REPORT {
        let output = result.model_output.as_deref().unwrap_or_default();
        result.model_output = Some(format!("[error exit={}]\n{output}", result.exit_code));
    }
}

fn model_dict(result: &ToolResult) -> JsonMap {
    let mut dict = result.to_dict();
    dict.insert("output".into(), json!(result.model_output));
    dict.shift_remove("full_content");
    if result.result_kind == shell_output::TEST_REPORT {
        dict.shift_remove("exit_code");
    }
    dict
}
pub fn _result_dicts(
    results: &mut [ToolResult],
    result_cache: &dyn ResultCachePort,
) -> Vec<JsonMap> {
    results
        .iter_mut()
        .map(|result| {
            prepare_tool_result(result, result_cache);
            model_dict(result)
        })
        .collect()
}
pub fn build_structured_tool_results(
    results: &mut [ToolResult],
    calls: &[ToolCall],
    round_index: i64,
    context: &AgentContext,
) -> Result<Vec<JsonMap>, String> {
    let mut queues: HashMap<&str, Vec<&ToolCall>> = HashMap::new();
    for call in calls {
        queues
            .entry(call.tool_name.as_str())
            .or_default()
            .push(call);
    }
    let mut structured = Vec::new();
    for result in results {
        let queue = queues
            .get_mut(result.name.as_str())
            .filter(|q| !q.is_empty())
            .ok_or_else(|| format!("No matching tool call for result '{}'", result.name))?;
        let index = queue
            .iter()
            .position(|c| {
                if !result.source_call_id.is_empty() {
                    c.id == result.source_call_id
                } else {
                    c.command == result.command
                }
            })
            .or_else(|| (result.source_call_id.is_empty() && queue.len() == 1).then_some(0))
            .ok_or_else(|| format!("No unambiguous tool call for result '{}'", result.name))?;
        let call = queue.remove(index).clone();
        let retention = context
            .tool_catalog
            .as_ref()
            .and_then(|c| c.get(&result.name))
            .map_or(ContextRetention::NORMAL, |t| t.policy.context_retention);
        let mut dict = if let Some(cache) = context.result_cache.as_deref() {
            _result_dicts(std::slice::from_mut(result), cache)
                .pop()
                .unwrap()
        } else {
            shell_output::prepare(result);
            let output = result
                .model_output
                .get_or_insert_with(|| result.output.clone());
            if result.name != "read"
                && !result.full_content
                && output.chars().count() > DEFAULT_MAX_LEN
            {
                return Err("Result cache not configured".into());
            }
            model_dict(result)
        };
        let record = ToolExecutionRecord {
            call,
            result: result.clone(),
            round_index,
            retention,
        };
        dict.insert("execution_record".into(), Value::Object(record.to_dict()));
        structured.push(dict);
    }
    Ok(structured)
}

fn absolute(path: &Path) -> PathBuf {
    let mut absolute = PathBuf::new();
    for component in std::path::absolute(path)
        .unwrap_or_else(|_| path.to_path_buf())
        .components()
    {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                absolute.pop();
            }
            c => absolute.push(c),
        }
    }
    absolute
}
fn own_path(working_dir: &str, path: &str) -> String {
    let cwd = absolute(Path::new(working_dir));
    let full = absolute(&cwd.join(path));
    let common = full
        .components()
        .zip(cwd.components())
        .take_while(|(a, b)| a == b)
        .count();
    if common == 0 {
        return full.to_string_lossy().into_owned();
    }
    let mut rel = PathBuf::new();
    for _ in cwd.components().skip(common) {
        rel.push("..")
    }
    rel.extend(full.components().skip(common));
    if rel.as_os_str().is_empty() {
        rel.push(".")
    }
    rel.to_string_lossy().into_owned()
}

pub fn _build_result_extras(
    working_dir: Option<&str>,
    step_tracker: Option<&mut StepTracker>,
    ctx: Option<&AgentContext>,
) -> String {
    let start = Instant::now();
    let mut duration = 0.0;
    let mut parts = Vec::new();
    if let (Some(ctx), Some(dir), Some(tracker)) = (
        ctx,
        working_dir.filter(|s| !s.is_empty()),
        step_tracker.filter(|t| !t.file_states.is_empty()),
    ) {
        let fs = Instant::now();
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let state = ctx.file_state.as_ref().ok_or("File state not configured")?;
            let current = state.capture(dir, &tracker.files_used);
            let own: HashSet<_> = tracker
                .files_changed
                .iter()
                .map(|path| own_path(dir, path))
                .collect();
            let changes = diff_file_states(&tracker.file_states, &current, Some(&own));
            let block = format_changes_block(&changes);
            if !block.is_empty() {
                parts.push(block)
            }
            tracker.file_states.extend(current);
            duration = fs.elapsed().as_secs_f64();
            Ok::<_, &str>(())
        }))
        .unwrap_or(Err("Workspace capture failed"));
        if let (Err(e), Some(diag)) = (result, &ctx.diagnostics) {
            diag.record("DEBUG", "workspace.capture.error", e, &JsonMap::new())
        }
    }
    let elapsed = start.elapsed().as_secs_f64();
    if elapsed >= 0.25 {
        if let Some(diag) = ctx.and_then(|c| c.diagnostics.as_ref()) {
            diag.record(
                "WARNING",
                "context.extras.slow",
                "Slow result extras",
                json!({"duration":elapsed,"file_system_duration":duration})
                    .as_object()
                    .unwrap(),
            )
        }
    }
    parts.join("\n\n")
}
