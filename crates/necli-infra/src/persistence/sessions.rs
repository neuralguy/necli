pub(crate) mod retention;
mod search;
mod statistics;
use super::{
    session_db as db,
    session_journal::{
        append_events_with_sync, check_snapshot, compact_events, events as journal_events,
        recover_history, unapplied_progress,
    },
    session_payloads::{PayloadMapping, SessionIo, SessionObserver, SessionPayloads},
};
use crate::{
    application::sessions::{
        accounting::UsageRow,
        service::{restore_session, snapshot_session},
        session::{iter_assistant_usage, AccountingRow, Session},
    },
    core::{
        json_parser::{coerce_json_float, loads_bytes_strict, loads_file_text},
        model_mapper::{string_repr, truthy, value_text},
        models::{
            agent::TokenUsage,
            archive::ArchivedMapping,
            primitives::JsonMap,
            session::{
                CompressionBoundary as CompressionRecord, SessionSearchResult, SessionSnapshot,
                SubagentRunArchive,
            },
            usage::int_value,
        },
        ports::{
            pricing::PricingCatalog, session::SessionRepository, session_notes::SessionNotesSource,
            tokens::TokenCounter,
        },
    },
    infrastructure::{
        configuration::paths::direct_child_path,
        pricing::ModelPricingCatalog,
        session::notes::{render_notes, save_session_notes},
    },
};
use chrono::{Local, NaiveDate, TimeZone};
use indexmap::IndexMap;
use retention::Removal;
use rusqlite::{params, TransactionBehavior};
pub use search::_search_excerpt;
use serde_json::{json, Value};
use statistics::Prices;
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
    sync::{atomic::Ordering, Arc},
    time::{SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

type Result<T> = std::result::Result<T, String>;
const SUMMARY_RAW: &str = "_summary_raw";
const BUFFER_FIELDS: &[&str] = &[
    "prompt",
    "streaming_text",
    "response_history",
    "tool_events",
    "error",
];
const TASK_FIELDS: &[&str] = &["workers", "results", "phases"];

fn err(e: impl ToString) -> String {
    e.to_string()
}
fn map(v: &Value) -> Result<&JsonMap> {
    v.as_object().ok_or_else(|| "expected a JSON object".into())
}
fn number(v: &Value) -> i64 {
    int_value(v).unwrap_or_default()
}
fn float(v: &Value) -> f64 {
    coerce_json_float(v).unwrap_or_default()
}
fn text(v: &Value) -> &str {
    v.as_str().unwrap_or_default()
}
fn arr(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn name(dir: &Path) -> String {
    dir.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_string()
}
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn list_dirs(root: &Path) -> Result<Vec<PathBuf>> {
    let db = db::open(root)?;
    let mut statement = db
        .prepare("SELECT id FROM sessions ORDER BY updated DESC")
        .map_err(err)?;
    let ids = statement
        .query_map([], |row| row.get::<_, String>(0))
        .map_err(err)?;
    ids.map(|id| {
        direct_child_path(root, &id.map_err(err)?).ok_or_else(|| "Invalid session id".into())
    })
    .collect()
}
fn local_timestamp(ts: f64) -> Option<chrono::DateTime<Local>> {
    if !ts.is_finite() {
        return None;
    }
    // datetime.fromtimestamp separates the fractional part before rounding
    // to microseconds. Multiplying the whole timestamp can lose a microsecond.
    let micros = (ts.fract() * 1_000_000.0).round_ties_even() as i64;
    let seconds = (ts.trunc() as i64).checked_add(micros.div_euclid(1_000_000))?;
    Local
        .timestamp_opt(seconds, micros.rem_euclid(1_000_000) as u32 * 1000)
        .single()
        .filter(|dt| (1..=9999).contains(&chrono::Datelike::year(dt)))
}
pub fn format_local(ts: f64, short: bool) -> String {
    local_timestamp(ts)
        .map(|d| {
            d.format(if short {
                "%m-%d %H:%M"
            } else {
                "%Y-%m-%d %H:%M:%S"
            })
            .to_string()
        })
        .unwrap_or_default()
}
fn decode_buffers(
    payloads: &SessionPayloads,
    id: &str,
    run: &mut JsonMap,
) -> Result<IndexMap<usize, ArchivedMapping>> {
    let mut archive = IndexMap::new();
    let mut buffers = Vec::new();
    for (index, buffer) in run
        .get("buffers")
        .map(arr)
        .unwrap_or_default()
        .iter()
        .enumerate()
    {
        let item = payloads.decode_mapping(id, map(buffer)?)?;
        buffers.push(Value::Object(item.metadata().clone()));
        if let PayloadMapping::Archived(mapping) = item {
            archive.insert(index, mapping);
        }
    }
    run.insert("buffers".into(), Value::Array(buffers));
    Ok(archive)
}
fn _decode_subagent_run(
    payloads: &SessionPayloads,
    id: &str,
    event: &Value,
) -> Result<SubagentRunArchive> {
    let mut terminal = event["terminal"].as_object().cloned();
    let terminal_buffers = if let Some(run) = terminal.as_mut() {
        decode_buffers(payloads, id, run)?
    } else {
        IndexMap::new()
    };
    Ok(SubagentRunArchive {
        task: payloads
            .decode_mapping(id, map(&event["task"])?)?
            .into_archive()?,
        terminal,
        terminal_buffers,
        telegram: arr(&event["telegram"])
            .iter()
            .map(|key| payloads.reference(id, text(key)))
            .collect(),
    })
}

fn _prepare_history(session: &Session, repo: &JsonSessionRepository) -> Result<Value> {
    let mut payloads = repo.payloads();

    let start = session.active_start_index()?;
    let id = &session.id;
    let mut runs = Vec::new();
    let mut activity = Vec::new();
    let mut tasks = Vec::new();
    let mut messages = Vec::new();
    payloads.batch(|payloads| {
        for (n, run) in session.subagent_runs.iter().enumerate() {
            let mut buffers = Vec::new();
            for (index, buffer) in run
                .get("buffers")
                .map(arr)
                .unwrap_or_default()
                .iter()
                .enumerate()
            {
                let mapping = match session.archived_buffers.get(&(n, index)) {
                    Some(value) => value.clone().into(),
                    None => PayloadMapping::Resident(map(buffer)?.clone()),
                };
                buffers.push(Value::Object(payloads.encode_mapping(
                    id,
                    &mapping,
                    BUFFER_FIELDS,
                )?));
            }
            let mut item = run.clone();
            item.insert("buffers".into(), Value::Array(buffers));
            runs.push(item);
        }
        for worker in &session.subagent_activity {
            activity.push(if worker.metadata().get("finished").is_some_and(truthy) {
                payloads.encode_mapping(id, worker, &["calls"])?
            } else {
                worker.metadata().clone()
            });
        }
        for (index, message) in session.messages.iter().enumerate() {
            messages.push(payloads.encode_message(id, message, index < start)?);
        }
        for run in &session.task_runs {
            tasks.push(payloads.encode_mapping(id, run, TASK_FIELDS)?);
        }
        Ok(())
    })?;
    Ok(json!({
        "id":id,"title":session.title,"working_dir":session.working_dir,
        "created_at":session.created_at,"created":format_local(session.created_at,false),
        "updated_at":session.updated_at,"updated":format_local(session.updated_at,false),
        "messages":messages,
        "compressions":session.compressions.iter().map(CompressionRecord::to_dict).collect::<Vec<_>>(),
        "compressed_stats":session._compressed_stats,
        "last_provider_input":session.last_provider_input,
        "subagent_input_tokens":session.subagent_input_tokens,
        "subagent_output_tokens":session.subagent_output_tokens,
        "subagent_cache_read_tokens":session.subagent_cache_read_tokens,
        "subagent_runs":runs,"subagent_activity":activity,"task_runs":tasks,
        "subagent_usage":session.subagent_usage,"journal_position":session.journal_position(),
    }))
}
fn decode_runs(payloads: &SessionPayloads, session: &mut Session, data: &Value) -> Result<()> {
    session.task_runs = arr(&data["task_runs"])
        .iter()
        .map(|run| payloads.decode_mapping(&session.id, map(run)?))
        .collect::<Result<_>>()?;
    session.archived_buffers.clear();
    session.subagent_runs.clear();
    for mut run in arr(&data["subagent_runs"])
        .iter()
        .filter_map(Value::as_object)
        .cloned()
    {
        let n = session.subagent_runs.len();
        for (index, reference) in decode_buffers(payloads, &session.id, &mut run)? {
            session.archived_buffers.insert((n, index), reference);
        }
        session.subagent_runs.push(run);
    }
    Ok(())
}
fn restore_payload_references(
    session: &mut Session,
    data: &Value,
    repo: &JsonSessionRepository,
) -> Result<()> {
    let payloads = repo.payloads();
    session.messages = arr(&data["messages"])
        .iter()
        .map(|m| payloads.decode_message(&session.id, map(m)?))
        .collect::<Result<_>>()?;
    decode_runs(&payloads, session, data)?;
    session.subagent_activity = arr(&data["subagent_activity"])
        .iter()
        .map(|worker| payloads.decode_mapping(&session.id, map(worker)?))
        .collect::<Result<_>>()?;
    Ok(())
}
fn encode_summary(session: &Session) -> Result<String> {
    let mut summary = session.summary()?;
    summary.insert("journal_position".into(), json!(session.journal_position()));
    serde_json::to_string(&summary).map_err(err)
}
fn _save_session(
    session: &mut Session,
    directory: &Path,
    history: &Value,
    repo: &JsonSessionRepository,
    expected: Option<i64>,
) -> Result<bool> {
    let result = (|| -> Result<bool> {
        fs::create_dir_all(directory.join("attachments")).map_err(err)?;
        let bytes = serde_json::to_vec(history).map_err(err)?;
        let packed = db::pack(&bytes).map_err(err)?;
        let size = bytes.len();
        drop(bytes);
        restore_payload_references(session, history, repo)?;
        let summary = encode_summary(session)?;
        let usage = statistics::usage_rows(repo, history, &[])?;
        let notes = render_notes(session)?;
        let cost = session.total_cost()?;
        let mut conn = db::open(&repo.root)?;
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(err)?;
        if let Some(expected) = expected {
            if tx
                .query_row(
                    "SELECT manifest FROM sessions WHERE id=?",
                    [&session.id],
                    |r| r.get::<_, i64>(0),
                )
                .map_err(err)?
                != expected
            {
                return Ok(false);
            }
        }
        let events = journal_events(&tx, &session.id, true, true).map_err(err)?;
        check_snapshot(
            &tx,
            &session.id,
            &events,
            arr(&history["messages"]),
            session.journal_position(),
        )
        .map_err(err)?;
        repo.observe(SessionIo::PublishManifest)?;
        repo.observe(SessionIo::PublishSummary)?;
        tx.execute(
            "INSERT INTO sessions(id,history,updated,bytes,summary) VALUES(?,?,unixepoch('subsec'),?,?)
             ON CONFLICT(id) DO UPDATE SET history=excluded.history,bytes=excluded.bytes,
             summary=excluded.summary,updated=excluded.updated,revision=revision+1,manifest=manifest+1",
            params![session.id,packed,size,summary]
        ).map_err(err)?;
        let position = session.journal_position();
        if !events
            .iter()
            .any(|e| e["kind"] == "message" && number(&e["position"]) > position)
        {
            tx.execute(
                "INSERT OR REPLACE INTO documents VALUES(?,'notes',?)",
                params![session.id, notes],
            )
            .map_err(err)?;
        }
        let saved = session
            .task_runs
            .iter()
            .filter_map(|run| run.metadata().get("id")?.as_str().map(str::to_owned))
            .collect();
        repo.observe(SessionIo::CompactJournal)?;
        compact_events(
            &tx,
            &session.id,
            &events,
            arr(&history["messages"]),
            position,
            &saved,
        )
        .map_err(err)?;
        if !events.iter().any(|e| number(&e["position"]) > position) {
            statistics::publish(&tx, &session.id, &usage).map_err(err)?;
        }
        tx.commit().map_err(err)?;
        log::debug!(
            "session.save: {} messages={} cost=${cost:.2}",
            session.id.chars().take(16).collect::<String>(),
            session.messages.len()
        );
        Ok(true)
    })();
    if let Err(e) = &result {
        log::error!("session.save failed for {}: {e}", session.id)
    }
    result
}
fn _read_archive(directory: &Path, accounting_only: bool) -> Result<(Value, Vec<Value>, i64)> {
    let (root, id) = db::split(directory).map_err(err)?;
    let mut conn = db::open(root)?;
    let tx = conn.transaction().map_err(err)?;
    let revision = tx
        .query_row(
            if accounting_only {
                "SELECT revision FROM sessions WHERE id=?"
            } else {
                "SELECT manifest FROM sessions WHERE id=?"
            },
            [id],
            |r| r.get(0),
        )
        .map_err(err)?;
    let bytes = db::history(&tx, id).map_err(err)?;
    let events = journal_events(&tx, id, !accounting_only, accounting_only).map_err(err)?;
    Ok((loads_bytes_strict(&bytes).map_err(err)?, events, revision))
}

pub fn read_history(directory: &Path) -> Result<Value> {
    let (data, events, _) = _read_archive(directory, false)?;
    recover_history(&events, data).map_err(err)
}

fn _load_from_dir(
    directory: &Path,
    data: Value,
    events: &[Value],
    repo: &JsonSessionRepository,
    accounting_only: bool,
) -> Result<Session> {
    if !data.is_object() {
        return Err("history root must be a JSON object".into());
    }
    if data
        .get("messages")
        .is_some_and(|v| !v.is_array() || !arr(v).iter().all(Value::is_object))
    {
        return Err("history.messages must be a list of objects".into());
    }
    let data = recover_history(events, data).map_err(err)?;
    let id = name(directory);
    let mut session = (repo.session_factory)(
        Some(&id),
        None,
        Some(text(&data["working_dir"])),
        Arc::new(ModelPricingCatalog),
        repo.token_counter.clone(),
    )?;
    session.title = text(&data["title"]).to_owned();
    session.created_at = data.get("created_at").map(float).unwrap_or_else(now);
    session.updated_at = data
        .get("updated_at")
        .map(float)
        .unwrap_or(session.created_at);
    let payloads = repo.payloads();
    for raw in arr(&data["messages"]) {
        let mut migrated = map(raw)?.clone();
        if raw["tokens"].is_null() {
            let tokens = repo
                .token_counter
                .count(text(&raw["content"]), text(&raw["model"]));
            migrated.insert("tokens".into(), json!(tokens));
        }
        session
            .messages
            .push(payloads.decode_message(&session.id, &migrated)?);
    }
    session._compressed_stats = data["compressed_stats"].as_object().cloned();
    let compressions = (|| -> Result<()> {
        if data
            .get("compressions")
            .is_some_and(|v| !v.is_array() || !arr(v).iter().all(Value::is_object))
        {
            return Err("history.compressions must be a list of objects".into());
        }
        session.compressions = arr(&data["compressions"])
            .iter()
            .map(CompressionRecord::from_value)
            .collect::<Result<_>>()?;
        session.validate_compressions()
    })();
    if let Err(e) = compressions {
        session.compressions.clear();
        log::warn!(
            "session.load: invalid compression metadata in {}: {e}; using full archived history",
            directory.join("history.json").display()
        );
        session.compression_error = Some(e);
    }
    session.last_provider_input = if session.compression_error.is_some() {
        0
    } else {
        number(&data["last_provider_input"])
    };
    session.subagent_input_tokens = number(&data["subagent_input_tokens"]);
    session.subagent_output_tokens = number(&data["subagent_output_tokens"]);
    session.subagent_cache_read_tokens = number(&data["subagent_cache_read_tokens"]);
    if let Some(usage) = data["subagent_usage"].as_object() {
        for (model, tokens) in usage.iter().filter(|(_, t)| t.is_object()) {
            statistics::counters(tokens).accumulate_for(&mut session.subagent_usage, model)?;
        }
    }
    if !accounting_only {
        for raw in arr(&data["subagent_activity"]) {
            let mut worker = map(raw)?.clone();
            if data.get("journal_position").is_none() {
                worker.insert("finished".into(), json!(true));
            }
            if !worker.contains_key("completed_calls") {
                let completed = arr(&raw["calls"])
                    .iter()
                    .filter(|call| !call["finished_at"].is_null())
                    .count();
                worker.insert("completed_calls".into(), json!(completed));
            }
            session
                .subagent_activity
                .push(payloads.decode_mapping(&session.id, &worker)?);
        }
    }
    let position = number(&data["journal_position"]);
    for event in unapplied_progress(events, position) {
        if accounting_only {
            if event["kind"] == "subagent_usage" {
                session.try_add_subagent_usage(
                    TokenUsage::try_from(map(&event["usage"])?)?,
                    text(&event["model"]),
                )?;
            }
        } else {
            session.apply_subagent_progress(map(event)?)?;
        }
    }
    let high = events
        .iter()
        .map(|event| number(&event["position"]))
        .max()
        .unwrap_or(0);
    session
        .journal_position
        .store(position.max(high), Ordering::Release);
    if !accounting_only {
        decode_runs(&payloads, &mut session, &data)?;
        for event in events
            .iter()
            .filter(|e| e["kind"] == "subagent_run_finished")
        {
            let archive = _decode_subagent_run(&payloads, &session.id, event)?;
            let n = session.subagent_runs.len();
            session.apply_subagent_archive(archive.task, archive.terminal)?;
            if session.subagent_runs.len() > n {
                for (i, m) in archive.terminal_buffers {
                    session.archived_buffers.insert((n, i), m);
                }
            }
        }
    }
    if let Some(last) = session
        .messages
        .iter()
        .rev()
        .find(|msg| msg.role == "assistant")
    {
        let output = last
            .usage
            .as_ref()
            .and_then(|u| u.get("output"))
            .map(number)
            .unwrap_or(0);
        session._last_assistant_tokens = if output != 0 { output } else { last.tokens };
    }
    Ok(session)
}
fn _resolve_session_directory(session_id: &str, root: &Path) -> Option<PathBuf> {
    let key = session_id.trim();
    if key.is_empty() || !root.is_dir() {
        return None;
    }
    let path = direct_child_path(root, key)?;
    if path.is_dir() {
        return Some(path);
    }
    let entries = list_dirs(path.parent()?)
        .inspect_err(|_| log::debug!("session.load: cannot list {}", root.display()))
        .ok()?;
    let mut matches = entries
        .iter()
        .filter(|d| name(d).starts_with(key))
        .collect::<Vec<_>>();
    if matches.is_empty() {
        matches = entries.iter().filter(|d| name(d).contains(key)).collect();
    }
    (matches.len() == 1).then(|| matches[0].clone())
}

// Match int(value or 0) in legacy histories. An invalid, non-empty value
// invalidates the count instead of making a broken session look empty.
fn history_integer(value: &Value) -> Result<i64> {
    if !truthy(value) {
        return Ok(0);
    }
    int_value(value).ok_or_else(|| "invalid history integer".into())
}

pub fn _history_context_tokens(data: &Value, token_counter: &dyn TokenCounter) -> Result<i64> {
    if data.get("messages").is_some_and(|v| !v.is_array()) {
        return Err("history.messages must be a list".into());
    }
    let messages = arr(&data["messages"]);
    let mut start = 0;
    let mut compression_tokens = 0;
    let latest = (|| -> Option<(usize, CompressionRecord)> {
        let records = arr(&data["compressions"]);
        if records.is_empty() {
            return None;
        }
        let legacy = history_integer(&data["compressed_stats"]["messages"]).ok()?;
        // Each record references exactly one message. Index only the requested
        // IDs, together with the user-round count at their inclusive boundary.
        // An ambiguous requested ID invalidates all compression metadata; a
        // duplicate ID elsewhere in a legacy archive does not.
        let mut boundaries = HashMap::with_capacity(records.len());
        for raw in records {
            boundaries.insert(raw["through_message_id"].as_str()?, None);
        }
        let mut total = legacy;
        for (index, message) in messages.iter().enumerate() {
            if message["role"] == "user" && message["synthetic"] != true {
                total = total.checked_add(1)?;
            }
            if let Some(slot) = message["id"].as_str().and_then(|id| boundaries.get_mut(id)) {
                if slot.replace((index, total)).is_some() {
                    return None;
                }
            }
        }
        let mut previous_boundary = 0;
        let mut previous_round = legacy;
        let mut latest = None;
        for raw in records {
            let compression = CompressionRecord::from_value(raw).ok()?;
            let (boundary, covered) = boundaries
                .get(compression.through_message_id.as_str())
                .copied()
                .flatten()?;
            if boundary < previous_boundary
                || compression.round_count < covered
                || compression.round_count > total
                || compression.round_count < previous_round
            {
                return None;
            }
            previous_boundary = boundary;
            previous_round = compression.round_count;
            latest = Some((boundary, compression));
        }
        latest
    })();
    if let Some((boundary, compression)) = latest {
        start = boundary + 1;
        let model = messages
            .iter()
            .rev()
            .map(|m| text(&m["model"]))
            .find(|m| !matches!(*m, "" | "unknown"))
            .unwrap_or("");
        compression_tokens = token_counter.count(&compression.summary, model);
    }
    messages[start..]
        .iter()
        .filter(|m| {
            matches!(
                text(&m["role"]),
                "user" | "system" | "tool_result" | "assistant"
            )
        })
        .try_fold(compression_tokens, |total, message| {
            total
                .checked_add(history_integer(&message["tokens"])?)
                .ok_or_else(|| "history token count is out of range".into())
        })
}
fn _get_context_tokens(summary: &Value, directory: &Path, token_counter: &dyn TokenCounter) -> i64 {
    if !summary["context_tokens"].is_null() {
        return number(&summary["context_tokens"]);
    }
    if let Ok(count) =
        read_history(directory).and_then(|data| _history_context_tokens(&data, token_counter))
    {
        return count;
    }
    number(&summary["total_tokens"])
}
fn _preview_title(content: &str) -> String {
    content
        .split(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}
fn _first_user_message_title(messages: &[Value], fallback: &str) -> String {
    if !fallback.is_empty() {
        return fallback.to_owned();
    }
    for msg in messages.iter().filter(|m| m["role"] == "user") {
        let content = _preview_title(&msg.get("content").map(value_text).unwrap_or_default());
        if !content.is_empty() {
            return content;
        }
    }
    fallback.to_owned()
}
fn _read_summary_from_history(directory: &Path, repo: &JsonSessionRepository) -> Result<Value> {
    let (data, events, _) = _read_archive(directory, true)?;
    if !data.is_object()
        || data
            .get("messages")
            .is_some_and(|v| !v.is_array() || !arr(v).iter().all(Value::is_object))
    {
        return Err("history.messages must be a list of objects".into());
    }
    if data.get("journal_position").is_some()
        || events.iter().any(|e| e["kind"] == "subagent_usage")
    {
        let session = _load_from_dir(directory, data, &events, repo, true)?;
        return _summary_row(directory, &Value::Object(session.summary()?), 0, 0, 0.0);
    }
    let data = recover_history(&events, data).map_err(err)?;
    let messages = arr(&data["messages"]);
    let count = history_integer(&data["compressed_stats"]["messages"])?
        .checked_add(messages.iter().filter(|m| m["role"] == "user").count() as i64)
        .ok_or("history message count is out of range")?;
    let tokens = _history_context_tokens(&data, &*repo.token_counter)?;
    let mut seen = HashSet::new();
    let models = messages
        .iter()
        .map(|m| text(&m["model"]))
        .filter(|m| !matches!(*m, "" | "unknown") && seen.insert(*m))
        .collect::<Vec<_>>();
    let created = summary_timestamp(data.get("created_at"), 0., true)?;
    let updated = summary_timestamp(data.get("updated_at"), created, true)?;
    let cumulative = cumulative_tokens(&data, tokens, 0, 0)?;
    let label = |ts: f64| {
        if ts == 0.0 {
            "—".to_owned()
        } else {
            format_local(ts, true)
        }
    };
    Ok(json!({
        "id":name(directory),"title":_first_user_message_title(messages,text(&data["title"])),
        "working_dir":text(&data["working_dir"]),"created_at":created,"created":label(created),
        "updated_at":updated,"updated":label(updated),"messages":count,"tokens":tokens,
        "cumulative_tokens":cumulative,
        "cost":0.0,"cost_known":false,"models":models,"last_model":models.last().copied().unwrap_or_default(),
    }))
}
fn summary_timestamp(value: Option<&Value>, default: f64, legacy: bool) -> Result<f64> {
    let Some(value) = value else {
        return Ok(default);
    };
    if legacy && !truthy(value) {
        return Ok(0.);
    }
    // datetime.fromtimestamp rejects strings, including numeric strings.
    if !(value.is_number() || value.is_boolean()) {
        return Err("invalid session timestamp".into());
    }
    let ts = float(value);
    local_timestamp(ts)
        .map(|_| ts)
        .ok_or_else(|| "invalid session timestamp".into())
}

fn summary_tokens(data: &Value, field: &str) -> Result<i64> {
    match data.get(field) {
        None => Ok(0),
        Some(v) if v.is_number() || v.is_boolean() => {
            int_value(v).ok_or_else(|| format!("invalid {field}"))
        }
        _ => Err(format!("invalid {field}")),
    }
}

fn cumulative_tokens(data: &Value, total: i64, input_delta: i64, output_delta: i64) -> Result<i64> {
    [
        summary_tokens(data, "subagent_input_tokens")?,
        summary_tokens(data, "subagent_output_tokens")?,
        input_delta,
        output_delta,
    ]
    .into_iter()
    .try_fold(total, |sum, value| {
        sum.checked_add(value)
            .ok_or_else(|| "cumulative token count is out of range".into())
    })
}

fn _summary_row(
    directory: &Path,
    data: &Value,
    input_delta: i64,
    output_delta: i64,
    cost_delta: f64,
) -> Result<Value> {
    let created = summary_timestamp(data.get("created_at"), 0., false)?;
    let updated = summary_timestamp(data.get("updated_at"), created, false)?;
    let cost = match data.get("total_cost").filter(|v| truthy(v)) {
        Some(v) => coerce_json_float(v).ok_or("invalid total_cost")?,
        None => 0.,
    } + cost_delta;
    let total = summary_tokens(data, "total_tokens")?;
    let cumulative = cumulative_tokens(data, total, input_delta, output_delta)?;
    let mut row = json!({
        "id":name(directory),"title":data.get("title").map(value_text).unwrap_or_default(),"working_dir":text(&data["working_dir"]),
        "created_at":created,"created":data.get("created").cloned().unwrap_or_else(||json!(format_local(created,true))),
        "updated_at":updated,"updated":data.get("updated").cloned().unwrap_or_else(||json!(format_local(updated,true))),
        "messages":number(&data["messages"]),"tokens":data.get("context_tokens").map(number).unwrap_or(total),
        "cumulative_tokens":cumulative,
        "cost":format!("{cost:.8}").parse::<f64>().unwrap_or(cost),"models":arr(&data["models"]),"last_model":text(&data["last_model"]),
    });
    if data["cost_known"] == false || data["total_cost"].is_null() {
        row["cost_known"] = false.into();
    }
    Ok(row)
}
fn _read_summary(
    directory: &Path,
    data: Value,
    events: &[Value],
    prices: &mut Prices,
) -> Option<Value> {
    if !data.is_object() {
        return None;
    }
    let mut usage = JsonMap::new();
    let pending =
        statistics::journal_usage(events, number(&data["journal_position"]), &mut usage).ok()?;
    let cost = statistics::worker_usage_cost(&usage, prices);
    let mut row = _summary_row(
        directory,
        &data,
        pending.input_tokens,
        pending.output_tokens,
        cost,
    )
    .inspect_err(|_| log::debug!("Invalid summary: {}", directory.display()))
    .ok()?;
    row[SUMMARY_RAW] = data;
    row["_journal_cost"] = json!(cost);
    Some(row)
}
fn _enrich_summary(
    info: &mut Value,
    data: &Value,
    repo: &JsonSessionRepository,
    prices: &mut Prices,
) {
    let directory = repo.root.join(text(&info["id"]));
    info["tokens"] = json!(_get_context_tokens(data, &directory, &*repo.token_counter));
    info["cost"] = json!(statistics::summary_cost(data, prices) + float(&info["_journal_cost"]));
    let title = text(&info["title"]).trim_end();
    if title.ends_with("...") || title.ends_with('…') {
        if let Ok(history) = _read_summary_from_history(&directory, repo) {
            if truthy(&history["title"]) {
                info["title"] = history["title"].clone();
            }
        }
    }
}
fn _summary_needs_history(data: &Value, events: &[Value]) -> bool {
    let position = number(&data["journal_position"]);
    events
        .iter()
        .filter(|e| !text(&e["kind"]).starts_with("subagent_"))
        .any(|e| e.get("position").is_none() || number(&e["position"]) > position)
}
fn _list_sessions(repo: &JsonSessionRepository, limit: i64, fast: bool) -> Result<Vec<JsonMap>> {
    let mut rows = Vec::new();
    let mut prices = Prices::new();
    if !repo.root.exists() {
        return Ok(Vec::new());
    }
    let mut conn = db::open(&repo.root)?;
    let tx = conn.transaction().map_err(err)?;
    let mut stmt = tx
        .prepare("SELECT id,summary FROM sessions ORDER BY updated DESC")
        .map_err(err)?;
    let entries = stmt
        .query_map([], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, Option<String>>(1)?))
        })
        .map_err(err)?;
    for entry in entries {
        let (id, raw) = entry.map_err(err)?;
        let dir = repo.location(&id, false)?;
        let events = journal_events(&tx, &id, false, true).map_err(err)?;
        let summary = raw
            .and_then(|s| loads_file_text(&s).ok())
            .and_then(|data| _read_summary(&dir, data, &events, &mut prices))
            .filter(|info| !_summary_needs_history(&info[SUMMARY_RAW], &events));
        let row = summary.or_else(|| {
            let path = dir.join("history.json");
            _read_summary_from_history(&dir, repo)
                .inspect_err(|_| {
                    log::debug!(
                        "_read_summary_from_history: parse {} failed",
                        path.display()
                    )
                })
                .ok()
        });
        if let Some(info) = row.filter(|info| number(&info["messages"]) > 0) {
            rows.push(info);
        }
    }
    rows.sort_by(|a, b| float(&b["updated_at"]).total_cmp(&float(&a["updated_at"])));
    if limit > 0 {
        rows.truncate(limit as usize)
    }
    rows.into_iter()
        .map(|mut info| {
            let data = info.as_object_mut().unwrap().shift_remove(SUMMARY_RAW);
            if let Some(data) = data.filter(|_| !fast) {
                _enrich_summary(&mut info, &data, repo, &mut prices)
            }
            let Value::Object(mut map) = info else {
                return Err("Invalid summary".into());
            };
            map.shift_remove("_journal_cost");
            Ok(map)
        })
        .collect()
}

pub type SessionFactory = fn(
    Option<&str>,
    Option<&str>,
    Option<&str>,
    Arc<dyn PricingCatalog>,
    Arc<dyn TokenCounter>,
) -> Result<Session>;
pub type SnapshotFactory = fn(&Session) -> Result<SessionSnapshot>;
pub type AggregateFactory =
    fn(&SessionSnapshot, Arc<dyn PricingCatalog>, Arc<dyn TokenCounter>) -> Result<Session>;
pub type UsageIterator =
    fn(&[AccountingRow], &dyn TokenCounter, &[(i64, String, String)], i64) -> Result<Vec<UsageRow>>;
#[derive(Clone)]
pub struct JsonSessionRepository {
    pub root: PathBuf,
    pub session_factory: SessionFactory,
    pub snapshot_factory: SnapshotFactory,
    pub aggregate_factory: AggregateFactory,
    pub usage_iterator: UsageIterator,
    pub token_counter: Arc<dyn TokenCounter>,
    pub session_observer: Option<SessionObserver>,
}
impl JsonSessionRepository {
    pub fn new(root: PathBuf, token_counter: Arc<dyn TokenCounter>) -> Self {
        Self {
            root,
            session_factory: Session::new,
            snapshot_factory: snapshot_session,
            aggregate_factory: restore_session,
            usage_iterator: iter_assistant_usage,
            token_counter,
            session_observer: None,
        }
    }
    pub fn with_observer(mut self, observer: SessionObserver) -> Self {
        self.session_observer = Some(observer);
        self
    }
    fn observe(&self, action: SessionIo<'_>) -> Result<()> {
        self.session_observer
            .as_ref()
            .map_or(Ok(()), |observer| observer(action))
    }
    fn payloads(&self) -> SessionPayloads {
        SessionPayloads::with_observer(&self.root, self.session_observer.clone())
    }
}
fn ensure_no_database(directory: &Path) -> Result<()> {
    for entry in fs::read_dir(directory).map_err(err)? {
        let entry = entry.map_err(err)?;
        let path = entry.path();
        if path.is_file()
            && matches!(
                path.extension()
                    .and_then(|s| s.to_str())
                    .map(str::to_ascii_lowercase)
                    .as_deref(),
                Some("db" | "sqlite" | "sqlite3")
            )
        {
            return Err(format!(
                "Session contains a database file: {}",
                path.display()
            ));
        }
        if entry.file_type().map_err(err)?.is_dir() {
            ensure_no_database(&path)?
        }
    }
    Ok(())
}

impl SessionRepository for JsonSessionRepository {
    fn rename(&self, session_id: &str, user_text: &str) -> Result<String> {
        let pieces = session_id.split('_').collect::<Vec<_>>();
        let is_decimal = |s: &str| {
            s.chars().all(|c| {
                unicode_general_category::get_general_category(c)
                    == unicode_general_category::GeneralCategory::DecimalNumber
            })
        };
        if pieces.len() != 3
            || pieces[0].chars().count() != 8
            || pieces[1].chars().count() != 6
            || pieces[2].len() != 6
            || !is_decimal(pieces[0])
            || !is_decimal(pieces[1])
            || !pieces[2].chars().all(|c| "0123456789abcdef".contains(c))
        {
            return Ok(session_id.to_owned());
        }
        let mut slug = String::new();
        for c in user_text.trim().chars() {
            let c = if c.is_alphanumeric() || matches!(c, '_' | '-') {
                c
            } else {
                '_'
            };
            if c != '_' || !slug.ends_with('_') {
                slug.push(c);
            }
        }
        let slug = slug.trim_matches('_').chars().take(20).collect::<String>();
        let slug = slug.trim_end_matches('_');
        let slug = if slug.is_empty() { "chat" } else { slug };
        let stamp = Local::now().format("%Y%m%d_%H%M%S").to_string();
        let new_id = loop {
            let value = format!(
                "{slug}_{stamp}_{}",
                &Uuid::new_v4().simple().to_string()[..4]
            );
            if !self.location(&value, false)?.exists() {
                break value;
            }
        };
        let old = self.location(session_id, false)?;
        let mut conn = db::open(&self.root)?;
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(err)?;
        for table in ["refs", "documents", "pins"] {
            tx.execute(
                &format!("UPDATE {table} SET session=? WHERE session=?"),
                params![new_id, session_id],
            )
            .map_err(err)?;
        }
        tx.execute(
            "UPDATE sessions SET id=?,revision=revision+1 WHERE id=?",
            params![new_id, session_id],
        )
        .map_err(err)?;
        let target = self.location(&new_id, false)?;
        let moved = old.exists();
        if moved {
            fs::rename(&old, &target).map_err(err)?;
        }
        if let Err(e) = tx.commit() {
            if moved {
                fs::rename(target, old).map_err(err)?;
            }
            return Err(err(e));
        }
        Ok(new_id)
    }
    fn delete(&self, session_id: &str) -> Result<()> {
        let directory = self.location(session_id, false)?;
        let mut conn = db::open(&self.root)?;
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(err)?;
        db::remove(&tx, session_id).map_err(err)?;
        if directory.exists() {
            ensure_no_database(&directory)?;
            fs::remove_dir_all(directory).map_err(err)?;
        }
        tx.commit().map_err(err)
    }
    fn location(&self, session_id: &str, create: bool) -> Result<PathBuf> {
        let path = direct_child_path(&self.root, session_id)
            .ok_or_else(|| format!("Invalid session id: {}", string_repr(session_id)))?;
        if create {
            fs::create_dir_all(&path).map_err(err)?;
        }
        Ok(path)
    }
    fn load(&self, session_id: &str) -> Result<Option<SessionSnapshot>> {
        let Some(directory) = _resolve_session_directory(session_id, &self.root) else {
            return Ok(None);
        };
        let path = directory.join("history.json");
        if db::revision(&db::open(&self.root)?, &name(&directory))
            .map_err(err)?
            .is_none()
        {
            return Ok(None);
        }
        self.observe(SessionIo::ReadManifest(&path))?;
        loop {
            let (mut session, published, has_events) = match _read_archive(&directory, false)
                .and_then(|(data, events, published)| {
                    self.observe(SessionIo::ReadJournalPrefix)?;
                    let session = _load_from_dir(&directory, data, &events, self, false)?;
                    Ok((session, published, !events.is_empty()))
                }) {
                Ok(result) => result,
                Err(e) => {
                    log::warn!("session.load: parse error in {}: {e}", path.display());
                    return Ok(None);
                }
            };
            if !has_events {
                return (self.snapshot_factory)(&session).map(Some);
            }
            if session.message_count() != 0 {
                let history = _prepare_history(&session, self)?;
                if !_save_session(&mut session, &directory, &history, self, Some(published))? {
                    continue;
                }
            }
            return (self.snapshot_factory)(&session).map(Some);
        }
    }
    fn history_size(&self, session_id: &str) -> Result<i64> {
        let Some(directory) = _resolve_session_directory(session_id, &self.root) else {
            return Ok(0);
        };
        db::open(&self.root)?
            .query_row(
                "SELECT coalesce((SELECT bytes FROM sessions WHERE id=?1),0)
             +coalesce((SELECT sum(bytes) FROM events WHERE session=?1),0)
             +coalesce((SELECT sum(bytes) FROM refs JOIN payloads USING(key) WHERE session=?1),0)",
                [name(&directory)],
                |r| r.get(0),
            )
            .map_err(err)
    }
    fn save(&self, snapshot: &SessionSnapshot) -> Result<Option<SessionSnapshot>> {
        if self.session_observer.is_some() {
            let compressions = snapshot
                .metadata
                .get("compressions")
                .and_then(Value::as_array)
                .map_or(0, Vec::len);
            self.observe(SessionIo::SaveSnapshot { compressions })?;
        }
        let mut session = (self.aggregate_factory)(
            snapshot,
            Arc::new(ModelPricingCatalog),
            self.token_counter.clone(),
        )?;
        let directory = self.location(&snapshot.session_id, false)?;
        if session.message_count() == 0 {
            let clear = Removal::Cleared {
                created_at: session.created_at,
                position: session.journal_position(),
            };
            if session.messages.is_empty() && directory.is_dir() {
                clear.remove(&directory).map_err(err)?;
            }
            return (self.snapshot_factory)(&session).map(Some);
        }
        fs::create_dir_all(&directory).map_err(err)?;
        let history = _prepare_history(&session, self)?;
        _save_session(&mut session, &directory, &history, self, None)?;
        (self.snapshot_factory)(&session).map(Some)
    }
    fn append_subagent_run(
        &self,
        session_id: &str,
        run_id: &str,
        completion: JsonMap,
    ) -> Result<SubagentRunArchive> {
        let mut payloads = self.payloads();
        let task = completion
            .get("task")
            .and_then(Value::as_object)
            .ok_or("missing subagent task")?;
        let task = payloads.encode_mapping(session_id, &task.clone().into(), TASK_FIELDS)?;
        let mut terminal = completion
            .get("terminal")
            .and_then(Value::as_object)
            .cloned();
        if let Some(run) = terminal.as_mut() {
            let mut buffers = Vec::new();
            for buffer in run
                .get("buffers")
                .and_then(Value::as_array)
                .ok_or("missing terminal buffers")?
            {
                buffers.push(Value::Object(payloads.encode_mapping(
                    session_id,
                    &map(buffer)?.clone().into(),
                    BUFFER_FIELDS,
                )?));
            }
            run.insert("buffers".into(), Value::Array(buffers));
        }
        let telegram = completion
            .get("telegram")
            .map(arr)
            .unwrap_or_default()
            .iter()
            .map(|buffer| payloads.write(session_id, map(buffer)?))
            .collect::<Result<Vec<_>>>()?;
        let event = json!({"kind":"subagent_run_finished","run_id":run_id,"task":task,"terminal":terminal,"telegram":telegram});
        self.append_events(session_id, vec![map(&event)?.clone()])?;
        self.observe(SessionIo::SubagentAppendComplete)?;
        _decode_subagent_run(&payloads, session_id, &event)
    }
    fn read_payload(&self, session_id: &str, key: &str) -> Result<JsonMap> {
        self.payloads().read(session_id, key)
    }
    fn archive_payloads(&self, session_id: &str, payloads: Vec<JsonMap>) -> Result<Vec<String>> {
        if self.session_observer.is_some() {
            let render_summary = payloads.iter().any(|payload| {
                payload.len() == 1 && payload.get("summary").is_some_and(Value::is_string)
            });
            self.observe(SessionIo::ArchivePayloadBatch { render_summary })?;
        }
        self.payloads().batch(|archive| {
            payloads
                .iter()
                .map(|payload| archive.write(session_id, payload))
                .collect()
        })
    }
    fn append_events(&self, session_id: &str, events: Vec<JsonMap>) -> Result<i64> {
        self.observe(SessionIo::AppendEvents)?;
        let directory = self.location(session_id, false)?;
        append_events_with_sync(
            &directory,
            &events.into_iter().map(Value::Object).collect::<Vec<_>>(),
            |_| {
                self.observe(SessionIo::SyncJournal(&directory))
                    .map_err(std::io::Error::other)
            },
        )
        .map_err(err)
    }
    fn save_notes(&self, session_id: &str, session: &dyn SessionNotesSource) -> Result<()> {
        let directory = self.location(session_id, false)?;
        save_session_notes(session, &directory)
    }
    fn list_sessions(&self, limit: i64, fast: bool) -> Result<Vec<JsonMap>> {
        _list_sessions(self, limit, fast)
    }
    fn search(
        &self,
        query: &str,
        exclude_session_id: &str,
        date_from: Option<NaiveDate>,
        date_to: Option<NaiveDate>,
        limit: i64,
        offset: i64,
    ) -> Result<SessionSearchResult> {
        search::query(
            self,
            query,
            exclude_session_id,
            date_from,
            date_to,
            limit,
            offset,
        )
    }
    fn get_statistics(&self, days: Option<i64>) -> Result<JsonMap> {
        statistics::collect(self, days)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::sessions::service::SessionService;

    #[test]
    fn archive_bytes_detect_bom_but_text_summaries_do_not() -> Result<()> {
        let dir = tempfile::tempdir().map_err(err)?;
        let directory = dir.path().join("legacy");
        fs::create_dir(&directory).map_err(err)?;
        let path = directory.join("history.json");
        fs::write(&path, "\u{feff}{\"title\":\"Чат\",\"messages\":[]}").map_err(err)?;
        let (data, _, _) = _read_archive(&directory, false)?;
        assert_eq!(data["title"], "Чат");
        assert!(loads_file_text(&fs::read_to_string(path).map_err(err)?).is_err());
        Ok(())
    }

    #[test]
    fn local_times_round_like_datetime_fromtimestamp_including_before_epoch() {
        for (ts, micros) in [
            (0.0000005, 0),
            (0.0000025, 2),
            (-0.0000025, -2),
            (1_700_000_000.9999993, 1_700_000_000_999_999),
        ] {
            assert_eq!(local_timestamp(ts).unwrap().timestamp_micros(), micros);
        }
        assert!(local_timestamp(f64::INFINITY).is_none());
    }
    #[derive(Debug)]
    struct Characters;
    impl TokenCounter for Characters {
        fn count(&self, text: &str, _: &str) -> i64 {
            text.chars().count() as i64
        }
    }
    fn fixture() -> (
        tempfile::TempDir,
        Arc<JsonSessionRepository>,
        SessionService,
    ) {
        let dir = tempfile::tempdir().unwrap();
        let repo = Arc::new(JsonSessionRepository::new(
            dir.path().into(),
            Arc::new(Characters),
        ));
        let service = SessionService::new(
            repo.clone(),
            Arc::new(ModelPricingCatalog),
            repo.token_counter.clone(),
        );
        (dir, repo, service)
    }

    #[test]
    fn indexed_history_boundaries_preserve_legacy_round_and_id_rules() -> Result<()> {
        let boundary = |id: &str, through: &str, count: i64, text: &str| {
            json!({"id":id,"timestamp":1.0,"model":"fixture","type":"partial",
                   "summary":text,"through_message_id":through,"round_count":count})
        };
        let mut history = json!({
            "compressed_stats":{"messages":2},
            "messages":[
                {"role":"user","id":"a","tokens":7},
                {"role":"assistant","id":"unused","tokens":11},
                {"role":"user","id":"b","tokens":13},
                {"role":"assistant","id":"unused","tokens":17}
            ]
        });
        assert_eq!(_history_context_tokens(&history, &Characters)?, 48);
        let first = boundary("c1", "a", 3, "one");
        let second = boundary("c2", "b", 4, "two");
        history["compressions"] = json!([first, second, boundary("c3", "b", 4, "last")]);
        assert_eq!(_history_context_tokens(&history, &Characters)?, 21);
        for invalid in [
            json!([first, boundary("c2", "unused", 4, "ambiguous")]),
            json!([first, boundary("c2", "missing", 4, "missing")]),
            json!([second, first]),
            json!([first, boundary("c2", "b", 3, "early")]),
            json!([first, boundary("c2", "b", 5, "late")]),
            json!([boundary("c1", "a", 4, "one"), first]),
            json!([first,{"id":"invalid"}]),
        ] {
            history["compressions"] = invalid;
            assert_eq!(_history_context_tokens(&history, &Characters)?, 48);
        }
        Ok(())
    }

    #[test]
    fn session_rows_distinguish_zero_cost_from_missing_rates() -> Result<()> {
        let directory = Path::new("session");
        let mut data = json!({"total_cost":0.0, "total_tokens":100,"subagent_input_tokens":30});
        let row = _summary_row(directory, &data, 2, 1, 0.)?;
        assert_eq!(row["cumulative_tokens"], 133);
        assert_eq!(row["cost"], 0.);
        assert!(row.get("cost_known").is_none());
        data["cost_known"] = false.into();
        let row = _summary_row(directory, &data, 2, 1, 0.02)?;
        assert_eq!(row["cost"], 0.02);
        assert_eq!(row["cost_known"], false);
        let legacy = _summary_row(directory, &json!({}), 0, 0, 0.)?;
        assert_eq!(legacy["cost_known"], false);
        Ok(())
    }

    #[test]
    fn picker_recovers_history_for_invalid_summary_fields() -> Result<()> {
        let (_tmp, repo, _) = fixture();
        let directory = repo.root.join("legacy");
        fs::create_dir(&directory).map_err(err)?;
        let history = json!({
            "messages":[{"role":"user","content":["Привет","мир"],"tokens":"９１"}]
        });
        fs::write(directory.join("history.json"), history.to_string()).map_err(err)?;
        for (field, invalid) in [
            ("total_cost", json!("oops")),
            ("created_at", json!("1715711121.30")),
            ("updated_at", Value::Null),
            ("total_tokens", json!("ninety")),
            ("subagent_input_tokens", json!("4")),
            ("subagent_output_tokens", Value::Null),
        ] {
            let mut summary = json!({"title":"old","messages":1,"total_tokens":83});
            summary[field] = invalid;
            db::open(&repo.root)?
                .execute(
                    "UPDATE sessions SET summary=? WHERE id='legacy'",
                    [summary.to_string()],
                )
                .map_err(err)?;
            let rows = repo.list_sessions(0, true)?;
            assert_eq!(rows.len(), 1, "{field}");
            assert_eq!(rows[0]["title"], "['Привет', 'мир']", "{field}");
            assert_eq!(rows[0]["tokens"], 91, "{field}");
            assert_eq!(rows[0]["cost_known"], false, "{field}");
        }
        Ok(())
    }

    #[test]
    fn malformed_history_tokens_use_the_summary_or_skip_unreadable_history() -> Result<()> {
        let (_tmp, repo, _) = fixture();
        let directory = repo.root.join("malformed");
        fs::create_dir(&directory).map_err(err)?;
        let history = json!({"messages":[{"role":"user","tokens":"oops"}]});
        fs::write(directory.join("history.json"), history.to_string()).map_err(err)?;
        assert!(_history_context_tokens(&history, &Characters).is_err());
        assert!(repo.list_sessions(0, true)?.is_empty());
        let summary = json!({"title":"current","messages":1,"total_tokens":83,"total_cost":"0.02"});
        db::open(&repo.root)?
            .execute(
                "UPDATE sessions SET summary=? WHERE id='malformed'",
                [summary.to_string()],
            )
            .map_err(err)?;
        assert_eq!(repo.list_sessions(0, false)?[0]["tokens"], 83);
        assert_eq!(
            _preview_title("title\u{1d} with\tspaces"),
            "title with spaces"
        );
        Ok(())
    }

    #[test]
    fn archive_round_trip_preserves_unicode_search_and_accounting() -> Result<()> {
        let (_d, repo, service) = fixture();
        let mut session = service.create("/work")?;
        let first = session.add_user_message("Straße в центре", "", None)?;
        let second = session.add_assistant_message(
            "ответ",
            "sample",
            0.,
            json!({"input":20,"output":6}).as_object().cloned(),
            "",
            false,
        )?;
        session.compressions.push(CompressionRecord::new(
            "кратко",
            &second.id,
            "full",
            1,
            "sample",
            None,
            None,
        )?);
        session.add_user_message("второй вопрос", "", None)?;
        session.add_subagent_usage(15, 9, 4, "worker");
        service.save(&mut session)?;
        let location = repo.location(&session.id, false)?;
        let data = read_history(&location)?;
        assert_eq!(data["messages"][0]["content"], "");
        assert!(data["messages"][0]["archive_payload"].is_string());
        assert_eq!(data["messages"][2]["content"], "второй вопрос");
        assert!(
            repo.history_size(&session.id)?
                > db::open(&repo.root)?
                    .query_row(
                        "SELECT length(history) FROM sessions WHERE id=?",
                        [&session.id],
                        |r| r.get::<_, i64>(0)
                    )
                    .map_err(err)?
        );
        let matches = repo.search("STRASSE", "other", None, None, 1, 0)?;
        assert_eq!(matches.matches.len(), 1);
        assert!(matches.warnings.is_empty());
        assert_eq!(matches.matches[0].snippet, "Straße в центре");
        assert_eq!(matches.matches[0].message_id, first.id);
        let restored = service.load(&session.id[..12])?.unwrap();
        assert_eq!(restored.messages[0].content()?, "Straße в центре");
        assert_eq!(restored.active_messages()?.len(), 1);
        assert_eq!(repo.list_sessions(20, false)?[0]["messages"], 2);
        let stats = repo.get_statistics(None)?;
        assert_eq!(stats["subagent_input_tokens"], 15);
        assert_eq!(stats["subagent_output_tokens"], 9);
        assert_eq!(stats["total_output_tokens"], 15);
        assert_eq!(repo.get_statistics(Some(1))?["total_sessions"], 1);
        Ok(())
    }
    #[test]
    fn journal_only_sessions_recover_and_compact() -> Result<()> {
        let (_d, repo, service) = fixture();
        let mut session = service.create("/project")?;
        session.add_user_message("question", "", None)?;
        let location = repo.location(&session.id, false)?;
        let raw = _read_archive(&location, false)?.0;
        session.add_assistant_message("progress", "sample", 0., None, "reason", false)?;
        assert_eq!(_read_archive(&location, false)?.0, raw);
        assert_eq!(
            repo.search("progress", "", None, None, 20, 0)?
                .matches
                .len(),
            1
        );
        let restored = service.load(&session.id)?.unwrap();
        assert_eq!(restored.messages.len(), 2);
        assert_eq!(restored.messages[1].reasoning()?, "reason");
        assert!(_read_archive(&location, false)?.1.is_empty());
        assert_eq!(service.load(&session.id)?.unwrap().messages.len(), 2);
        Ok(())
    }
    #[test]
    fn traversal_ambiguity_and_database_protection() -> Result<()> {
        let (_d, repo, _) = fixture();
        for key in ["", "..", "../../etc", "/x", "a\\b"] {
            assert!(repo.location(key, false).is_err());
            assert!(repo.load(key)?.is_none());
        }
        let a = repo.location("one-a", true)?;
        for id in ["one-a", "one-b"] {
            repo.append_events(id, vec![map(&json!({"kind":"metadata"}))?.clone()])?;
        }
        assert!(_resolve_session_directory("one", &repo.root).is_none());
        assert_eq!(
            _resolve_session_directory("-a", &repo.root),
            Some(a.clone())
        );
        fs::write(a.join("owned.sqlite3"), b"").map_err(err)?;
        assert!(repo.delete("one-a").unwrap_err().contains("database file"));
        assert!(a.exists());
        Ok(())
    }
    #[test]
    fn title_slug_and_unicode_search_offsets() -> Result<()> {
        let (_d, repo, _) = fixture();
        let key = "20250101_101010_abcdef";
        let old = repo.location(key, true)?;
        let next = repo.rename(key, " Подробная   задача!!")?;
        assert!(next.starts_with("Подробная_задача_"));
        assert!(!old.exists());
        assert!(repo.location(&next, false)?.exists());
        assert_eq!(repo.rename(&next, "unchanged")?, next);
        let content = format!("{}Straße{}", "ß".repeat(300), "а".repeat(700));
        let excerpt = _search_excerpt(&content, 600);
        assert_eq!(excerpt.chars().count(), 602);
        assert!(excerpt.starts_with(&format!("…{}Straße", "ß".repeat(150))));
        assert!(excerpt.ends_with('…'));
        Ok(())
    }
    #[test]
    fn subagent_checkpoint_rehydrates_lazy_buffers_without_duplicating_usage() -> Result<()> {
        let (_d, repo, service) = fixture();
        let mut session = service.create("")?;
        session.add_user_message("question", "", None)?;
        let completion = json!({"task":{"id":"run","workers":[{"answer":"ok"}]},"terminal":{"run_id":"run","buffers":[{"prompt":"hidden","model_label":"m"}]},"telegram":[{"out":"tg"}]});
        let archive = repo.append_subagent_run(&session.id, "run", map(&completion)?.clone())?;
        assert_eq!(archive.task.get_item("workers")?[0]["answer"], "ok");
        assert_eq!(archive.telegram[0].load()?["out"], "tg");
        assert_eq!(archive.terminal_buffers[&0].get_item("prompt")?, "hidden");
        for _ in 0..2 {
            let session = service.load(&session.id)?.unwrap();
            assert_eq!(session.task_runs.len(), 1);
            assert!(session.subagent_runs[0]["buffers"][0]
                .get("prompt")
                .is_none());
            assert_eq!(
                session.archived_buffers[&(0, 0)].get_item("prompt")?,
                "hidden"
            );
        }
        Ok(())
    }
}
