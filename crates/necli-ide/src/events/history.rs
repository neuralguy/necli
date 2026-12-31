use super::{outcome, tool, usage, Result, SubagentResult, ToolCall};
use crate::{error, Language};
use necli_application::sessions::{
    session::Session,
    transcript::{
        deserialize_tool_result, message_tool_calls, pair_tool_results, parse_tool_results,
    },
};
use serde_json::{json, Value};
use std::path::Path;

pub fn transcript(session: &Session, lang: Language) -> Result<Vec<Value>> {
    let mut entries = Vec::new();
    let mut pending = Vec::new();
    for m in &session.messages {
        match m.role.as_str() {
            "user" | "assistant" if !m.synthetic => {
                let text = m.content()?;
                let mut entry = json!({"role":m.role,"text":text,"model":m.model});
                let reasoning = if m.role == "assistant" {
                    m.reasoning()?
                } else {
                    String::new()
                };
                if !reasoning.trim().is_empty() {
                    entry["reasoning"] = reasoning.into();
                }
                if !text.is_empty() || entry.get("reasoning").is_some() {
                    entries.push((m.timestamp, entry));
                }
            }
            "tool_call" => pending.extend(message_tool_calls(m)?),
            "tool_result" | "background_result" => {
                let records = m.tool_results()?;
                let results = if records.is_empty() {
                    parse_tool_results(&m.content()?)
                } else {
                    records
                        .iter()
                        .map(deserialize_tool_result)
                        .collect::<Result<Vec<_>>>()?
                };
                let mut background;
                let calls = if m.role == "background_result" {
                    background = message_tool_calls(m)?;
                    &mut background
                } else {
                    &mut pending
                };
                for (call, result) in pair_tool_results(calls, results) {
                    if call.tool_name == "finish" && result.status == "ok" {
                        continue;
                    }
                    entries.push((m.timestamp, json!({"role":"tool","call":tool(&call,"",Some(&result),result.elapsed,None,lang)})));
                }
            }
            _ => {}
        }
    }
    for run in &session.task_runs {
        let meta = run.metadata();
        if let Some(id) = meta.get("id").and_then(Value::as_str) {
            let time = meta
                .get("started_at")
                .and_then(Value::as_f64)
                .unwrap_or(session.updated_at);
            entries.push((time, json!({"role":"run", "run":{"run":id,"name":meta.get("name"),"state":"finished","tasks":[],"canStop":false,"archived":true}})));
        }
    }
    entries.sort_by(|a, b| a.0.total_cmp(&b.0));
    Ok(entries.into_iter().map(|(_, entry)| entry).collect())
}

pub fn archived_run(session: &Session, run: &str, lang: Language) -> Result<Vec<Value>> {
    let data = session
        .task_runs
        .iter()
        .find(|r| r.metadata().get("id").and_then(Value::as_str) == Some(run))
        .ok_or(lang.tr("Запуск не найден", "Run not found"))?
        .materialize()?;
    let results = data
        .get("results")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .map(|v| serde_json::from_value::<SubagentResult>(v.clone()).map_err(error))
        .collect::<Result<Vec<_>>>()?;
    let mut tasks = vec![];
    for item in data
        .get("workers")
        .and_then(Value::as_array)
        .ok_or(lang.tr("Нет данных об исполнителях", "Worker data is missing"))?
    {
        let index = item["index"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or(lang.tr("Нет номера исполнителя", "Worker index is missing"))?
            - 1;
        let result = results.iter().find(|r| r.task_index == index);
        let root = result
            .and_then(|r| r.worktree_path.as_deref())
            .map(Path::new);
        let mut log = vec![];
        for entry in item["calls"].as_array().into_iter().flatten() {
            let call: ToolCall = serde_json::from_value(entry["call"].clone()).map_err(error)?;
            let result = entry["result"]
                .as_object()
                .map(deserialize_tool_result)
                .transpose()?;
            let elapsed = entry["elapsed_seconds"].as_f64().unwrap_or_default();
            let mut view = tool(&call, "", result.as_ref(), elapsed, root, lang);
            if result.is_none() {
                view["status"] = "cancelled".into();
            }
            log.push(json!({"kind":"call","call":view}));
        }
        let depends = item["depends_on"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_i64)
            .map(|i| i - 1)
            .collect::<Vec<_>>();
        let mut worker = json!({"index":index, "model":item["model_label"], "state":item["status"],
            "prompt":item["prompt"], "role":item["role"], "phase":item["phase"], "label":item["label"],
            "depends":depends, "acceptance":item["acceptance"], "effort":item["effort"], "text":item["output"],
            "error":item["error"], "elapsed":item["elapsed_seconds"], "log":log,
            "usage":item["usage"].as_object().map(usage)});
        if let (Value::Object(fields), Some(Value::Object(outcome))) =
            (&mut worker, result.map(|r| outcome(r, lang)))
        {
            fields.extend(outcome);
        }
        tasks.push(worker);
    }
    Ok(tasks)
}
