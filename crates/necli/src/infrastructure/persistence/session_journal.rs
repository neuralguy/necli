use super::{atomic::JsonNumbers, session_db as db};
use crate::core::json_parser::loads_bytes_strict;
use indexmap::IndexMap;
use rusqlite::{params, Connection, TransactionBehavior};
use serde::{ser::SerializeMap, Deserialize, Serializer};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File},
    io::{self, BufRead, BufReader},
    path::{Path, PathBuf},
};

fn bad(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message.into())
}
fn object(value: &Value) -> io::Result<&serde_json::Map<String, Value>> {
    value
        .as_object()
        .ok_or_else(|| bad("Expected a JSON object"))
}
fn string<'a>(value: &'a Value, key: &str) -> io::Result<&'a str> {
    value
        .get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| bad(format!("Expected string field {key}")))
}
fn field<'a>(value: &'a Value, key: &str) -> io::Result<&'a Value> {
    value
        .get(key)
        .ok_or_else(|| bad(format!("Missing journal field: {key}")))
}
fn items<'a>(value: &'a Value, key: &str) -> io::Result<&'a [Value]> {
    match value.get(key) {
        Some(Value::Array(values)) => Ok(values),
        Some(_) => Err(bad(format!("Expected list for {key}"))),
        None => Ok(&[]),
    }
}
fn position_of(event: &Value) -> i64 {
    event.get("position").and_then(Value::as_i64).unwrap_or(0)
}

/// A sibling archive's lock, history or journal is never a local file.
fn file_exists(path: &Path) -> io::Result<bool> {
    match path.symlink_metadata() {
        Ok(info) if info.is_file() => Ok(true),
        Ok(_) => Err(bad(format!(
            "Expected regular session file: {}",
            path.display()
        ))),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

pub(super) fn events(
    conn: &Connection,
    id: &str,
    workers: bool,
    checkpoint: bool,
) -> io::Result<Vec<Value>> {
    let mut statement = conn.prepare_cached(
        "SELECT body FROM events WHERE session=?1
         AND (?2 OR kind NOT IN ('subagent_tool_started','subagent_tool_finished','subagent_run_finished'))
         AND (?3 OR kind!='checkpoint') ORDER BY seq"
    ).map_err(io::Error::other)?;
    let rows = statement
        .query_map(params![id, workers, checkpoint], |r| r.get::<_, Vec<u8>>(0))
        .map_err(io::Error::other)?;
    rows.map(|row| {
        Ok(loads_bytes_strict(&db::unpack(
            &row.map_err(io::Error::other)?,
        )?)?)
    })
    .collect()
}

pub fn read_events(
    directory: &Path,
    workers: bool,
    checkpoint: bool,
) -> io::Result<impl Iterator<Item = io::Result<Value>>> {
    let (root, id) = db::split(directory)?;
    let conn = db::open(root).map_err(io::Error::other)?;
    Ok(events(&conn, id, workers, checkpoint)?.into_iter().map(Ok))
}

pub(super) struct EventReader {
    stream: Option<BufReader<File>>,
    path: PathBuf,
    buffer: Vec<u8>,
}

impl Iterator for EventReader {
    type Item = io::Result<Value>;
    fn next(&mut self) -> Option<Self::Item> {
        let stream = self.stream.as_mut()?;
        self.buffer.clear();
        match stream.read_until(b'\n', &mut self.buffer) {
            Ok(0) => {
                self.stream = None;
                return None;
            }
            Err(error) => {
                self.stream = None;
                return Some(Err(error));
            }
            Ok(_) => {}
        }
        if !self.buffer.ends_with(b"\n") {
            log::warn!(
                "session journal has an interrupted final write: {}",
                self.path.display()
            );
            self.stream = None;
            return None;
        }
        Some(loads_bytes_strict(&self.buffer).map_err(Into::into))
    }
}

pub(super) fn legacy_events(directory: &Path) -> io::Result<EventReader> {
    let path = directory.join("journal.jsonl");
    let stream = if file_exists(&path)? {
        Some(BufReader::new(File::open(&path)?))
    } else {
        None
    };
    Ok(EventReader {
        stream,
        path,
        buffer: Vec::new(),
    })
}

pub(super) fn write_line(output: &mut Vec<u8>, event: &Value, position: i64) -> io::Result<()> {
    let mut serializer = serde_json::Serializer::with_formatter(
        &mut *output,
        JsonNumbers(serde_json::ser::CompactFormatter),
    );
    let mut row = serializer.serialize_map(None)?;
    for (name, value) in object(event)? {
        if name != "position" {
            row.serialize_entry(name, value)?;
        }
    }
    row.serialize_entry("position", &position)?;
    row.end()?;
    output.push(b'\n');
    Ok(())
}

pub fn append_events(directory: &Path, events: &[Value]) -> io::Result<i64> {
    append_events_with_sync(directory, events, |_| Ok(()))
}
pub(super) fn append_events_with_sync(
    directory: &Path,
    events: &[Value],
    sync: impl FnOnce(&Connection) -> io::Result<()>,
) -> io::Result<i64> {
    let (root, id) = db::split(directory)?;
    fs::create_dir_all(directory)?;
    let mut conn = db::open(root).map_err(io::Error::other)?;
    let tx = conn
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(io::Error::other)?;
    if db::revision(&tx, id).map_err(io::Error::other)?.is_none() {
        let first = events
            .first()
            .ok_or_else(|| bad("Empty initial journal batch"))?;
        let mut metadata = first
            .get("metadata")
            .map(object)
            .transpose()?
            .cloned()
            .unwrap_or_default();
        metadata.insert("messages".into(), json!([]));
        let seed = serde_json::to_vec(&metadata)?;
        tx.execute(
            "INSERT INTO sessions(id,history,updated,bytes) VALUES(?,?,unixepoch('subsec'),?)",
            params![id, db::pack(&seed)?, seed.len()],
        )
        .map_err(io::Error::other)?;
    }
    let mut position: i64 = tx.query_row(
        "SELECT coalesce((SELECT position FROM events WHERE session=? ORDER BY seq DESC LIMIT 1),0)",
        [id],|r|r.get(0)
    ).map_err(io::Error::other)?;
    for event in events {
        position = position
            .checked_add(1)
            .ok_or_else(|| bad("Journal position out of range"))?;
        db::insert_event(&tx, id, event, position)?;
    }
    tx.execute(
        "UPDATE sessions SET revision=revision+1,updated=unixepoch('subsec') WHERE id=?",
        [id],
    )
    .map_err(io::Error::other)?;
    sync(&tx)?;
    tx.commit().map_err(io::Error::other)?;
    Ok(position)
}

fn source_call_id(result: &Value) -> Option<&str> {
    result
        .get("source_call_id")
        .or_else(|| result.pointer("/execution_record/call/id"))
        .and_then(Value::as_str)
}

pub type PendingCalls = IndexMap<String, Value>;
pub fn unresolved_events<'a>(
    events: impl IntoIterator<Item = &'a Value>,
) -> io::Result<(Option<&'a Value>, PendingCalls)> {
    let mut pending = PendingCalls::new();
    let mut stream = None;
    for event in events {
        match string(event, "kind")? {
            "message" => {
                let message = field(event, "message")?;
                if field(message, "role")? == "assistant" {
                    stream = None;
                }
                for result in items(message, "tool_results")? {
                    if let Some(id) = source_call_id(result) {
                        pending.shift_remove(id);
                    }
                }
            }
            "stream" | "response" => {
                stream = Some(event);
                for call in items(event, "calls")? {
                    let timestamp = field(event, "timestamp")?;
                    pending
                        .entry(string(call, "id")?.to_owned())
                        .or_insert_with(
                            || json!({"kind":"tool_started","call":call,"timestamp":timestamp}),
                        );
                }
            }
            "tool_started" => {
                pending
                    .entry(string(&event["call"], "id")?.to_owned())
                    .or_insert_with(|| event.clone());
            }
            "tool_finished" => {
                pending.insert(string(&event["call"], "id")?.to_owned(), event.clone());
            }
            _ => {}
        }
    }
    Ok((stream, pending))
}

fn known_results(messages: &[Value]) -> io::Result<HashSet<String>> {
    let mut results = HashSet::new();
    for m in messages {
        results.extend(
            items(m, "tool_results")?
                .iter()
                .filter_map(source_call_id)
                .map(str::to_owned),
        );
        results.extend(
            items(m, "archived_result_ids")?
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned),
        );
    }
    Ok(results)
}

/// A journal position orders writes, not the contents of a particular
/// in-memory session. Two owners can each have a different prefix, even if
/// the last one to append has the highest sequence number.
pub(super) fn check_snapshot(
    conn: &Connection,
    id: &str,
    events: &[Value],
    messages: &[Value],
    position: i64,
) -> io::Result<()> {
    #[derive(Deserialize)]
    struct PublishedMessage<'a> {
        #[serde(borrow, default)]
        id: std::borrow::Cow<'a, str>,
    }
    #[derive(Deserialize)]
    struct PublishedHistory<'a> {
        #[serde(borrow, default)]
        messages: Vec<PublishedMessage<'a>>,
    }

    let has_checkpoint = events.iter().any(|event| event["kind"] == "checkpoint");
    let mut pending = events
        .iter()
        .filter(|event| event["kind"] == "message" && position_of(event) <= position)
        .peekable();
    if pending.peek().is_none() && !has_checkpoint {
        return Ok(());
    }

    let ids: HashSet<_> = messages.iter().filter_map(|m| m["id"].as_str()).collect();
    let stale =
        || io::Error::other("The session changed in another instance. Reopen it before saving.");
    for event in pending {
        if let Some(id) = event["message"]["id"].as_str().filter(|id| !id.is_empty()) {
            if !ids.contains(id) {
                return Err(stale());
            }
        }
    }

    if has_checkpoint {
        // Another owner may already have compacted its own rows. Even the
        // same watermark can describe a different restored archive. In this
        // case checking the live journal alone cannot detect missing turns.
        // Deserialize just the message IDs, never the archived payload files.
        let bytes = db::history(conn, id)?;
        let published: PublishedHistory<'_> = serde_json::from_slice(&bytes)?;
        if published
            .messages
            .iter()
            .any(|m| !m.id.is_empty() && !ids.contains(m.id.as_ref()))
        {
            return Err(stale());
        }
    }
    Ok(())
}

pub(super) fn compact_events(
    conn: &Connection,
    id: &str,
    events: &[Value],
    messages: &[Value],
    position: i64,
    saved_subagent_runs: &HashSet<String>,
) -> io::Result<()> {
    if events.is_empty() {
        return Ok(());
    }
    let (stream, pending) =
        unresolved_events(events.iter().filter(|e| position_of(e) <= position))?;
    let results = known_results(messages)?;
    let mut retained: Vec<&Value> = pending
        .iter()
        .filter(|(id, _)| !results.contains(*id))
        .map(|(_, e)| e)
        .collect();
    if let Some(stream) = stream {
        let id = field(stream, "id")?;
        if !messages.iter().any(|m| m.get("id") == Some(id)) {
            retained.insert(0, stream);
        }
    }
    for event in events {
        match string(event, "kind")? {
            "subagent_run_finished" => {
                if !saved_subagent_runs.contains(string(event, "run_id")?) {
                    retained.push(event);
                }
            }
            "checkpoint" => {}
            _ if position_of(event) > position => retained.push(event),
            _ => {}
        }
    }
    let watermark = position.max(events.iter().map(position_of).max().unwrap_or(0));
    let checkpoint = json!({"kind":"checkpoint","position":watermark});
    retained.push(&checkpoint);
    conn.execute("DELETE FROM events WHERE session=?", [id])
        .map_err(io::Error::other)?;
    for event in retained {
        db::insert_event(conn, id, event, position_of(event))?;
    }
    Ok(())
}

pub fn unapplied_progress<'a>(
    events: impl IntoIterator<Item = &'a Value>,
    position: i64,
) -> impl Iterator<Item = &'a Value> {
    events.into_iter().filter(move |event| {
        matches!(
            event["kind"].as_str(),
            Some("subagent_tool_started" | "subagent_tool_finished" | "subagent_usage")
        ) && position_of(event) > position
    })
}

fn _repair_message_ids(messages: &mut [Value]) {
    // When no IDs collide, every parent already points to the right name.
    // Borrow each ID once; allocate owned replacements only when necessary.
    let mut seen = HashSet::with_capacity(messages.len());
    if messages
        .iter()
        .filter_map(|m| m["id"].as_str())
        .filter(|s| !s.is_empty())
        .all(|s| seen.insert(s))
    {
        return;
    }
    drop(seen);
    let mut reserved: HashSet<String> = messages
        .iter()
        .filter_map(|m| m["id"].as_str())
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect();
    let mut latest = HashMap::<String, String>::new();
    for (i, message) in messages.iter_mut().enumerate() {
        if let Some(new_parent) = message["parent_id"].as_str().and_then(|id| latest.get(id)) {
            message["parent_id"] = Value::String(new_parent.clone());
        }
        let Some(id) = message["id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
        else {
            continue;
        };
        if !latest.contains_key(&id) {
            latest.insert(id.clone(), id);
            continue;
        }
        let mut number = i + 1;
        let mut repaired = format!("{id}-recovered-{number}");
        while reserved.contains(&repaired) {
            number += 1;
            repaired = format!("{id}-recovered-{number}");
        }
        message["id"] = Value::String(repaired.clone());
        latest.insert(id, repaired.clone());
        reserved.insert(repaired);
    }
}

pub fn recover_history(events: &[Value], mut data: Value) -> io::Result<Value> {
    object(&data)?;
    // The manifest is owned. Move out the array instead of deep-copying
    // every message (including nested tool outputs) merely to append events.
    let mut messages = match data.get_mut("messages") {
        Some(Value::Array(values)) => std::mem::take(values),
        Some(_) => return Err(bad("Expected list for messages")),
        None => Vec::new(),
    };
    let mut by_id = HashMap::new();
    let mut recorded = HashSet::new();
    let identity = |m: &Value| (m["id"].clone(), m["role"].clone(), m["timestamp"].clone());
    // A compacted journal often has just a checkpoint or no events.
    // Keep result validation and duplicate-ID repair even on that path.
    let has_messages = events.iter().any(|e| e["kind"] == "message");
    if has_messages
        || events
            .iter()
            .any(|e| matches!(e["kind"].as_str(), Some("stream" | "response")))
    {
        by_id.reserve(messages.len());
        if has_messages {
            recorded.reserve(messages.len());
        }
        for (n, m) in messages.iter().enumerate() {
            by_id.insert(m["id"].clone(), n);
            if has_messages {
                recorded.insert(identity(m));
            }
        }
    }
    let position = data
        .get("journal_position")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    for event in events {
        if string(event, "kind")? != "message" {
            continue;
        }
        let message = field(event, "message")?;
        let id = field(message, "id")?;
        let seq = position_of(event);
        if seq > 0 && seq <= position && by_id.contains_key(id) {
            continue;
        }
        if seq > position {
            if let Some(updates) = event.get("token_updates") {
                for (key, tokens) in object(updates)? {
                    let index = *by_id
                        .get(&Value::from(key.as_str()))
                        .ok_or_else(|| bad(format!("Unknown token update: {key}")))?;
                    messages[index]["tokens"] = tokens.clone();
                }
            }
        }
        field(message, "role")?;
        if !recorded.insert(identity(message)) {
            continue;
        }
        by_id.insert(id.clone(), messages.len());
        messages.push(message.clone());
        data.as_object_mut()
            .unwrap()
            .extend(object(field(event, "metadata")?)?.clone());
    }
    let (stream, pending) = unresolved_events(events)?;
    let results = known_results(&messages)?;
    if let Some(stream) = stream {
        let id = field(stream, "id")?;
        if !by_id.contains_key(id) {
            let text = string(stream, "text")?;
            let reasoning = field(stream, "reasoning")?;
            if !text.is_empty() || reasoning.as_str().is_some_and(|s| !s.is_empty()) {
                let content = if stream["kind"] == "stream" {
                    format!("{text}\n\n[Interrupted]")
                } else {
                    text.to_owned()
                };
                let model = field(stream, "model")?;
                let timestamp = field(stream, "timestamp")?;
                messages.push(json!({"id":id, "role":"assistant", "content":content, "reasoning":reasoning,
                     "model":model, "timestamp":timestamp, "usage":stream["usage"], "tokens":stream["usage"]["output"]}));
            }
        }
    }
    for (id, event) in pending {
        if results.contains(&id) {
            continue;
        }
        let call = field(&event, "call")?;
        let timestamp = field(&event, "timestamp")?;
        let result = if event["result"].is_null() {
            let name = field(call, "name")?;
            json!({"name":name, "status":"error", "exit_code":1,
                   "output":"Interrupted by process termination. Execution outcome is unknown. Do not retry automatically",
                   "source_call_id":id})
        } else {
            event["result"].clone()
        };
        for message in &mut messages {
            if let Some(calls) = message.get_mut("tool_calls").and_then(Value::as_array_mut) {
                calls.retain(|recorded| recorded["id"] != id);
            }
        }
        messages.push(json!({"id":format!("recovered-call-{id}"),"role":"tool_call","content":"","tool_calls":[call],"timestamp":timestamp}));
        messages.push(json!({"id":format!("recovered-result-{id}"),"role":"tool_result","content":"","tool_results":[result],"timestamp":timestamp}));
    }
    _repair_message_ids(&mut messages);
    data["messages"] = Value::Array(messages);
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compacted_history_still_validates_results_and_repairs_colliding_ids() -> io::Result<()> {
        let history = json!({"title":"kept","messages":[
            {"id":"a","role":"user","content":"one"},
            {"id":"a","role":"assistant","content":"two","parent_id":"a"},
            {"id":"b","role":"tool_result","parent_id":"a","tool_results":[{"output":"ok"}]}
        ]});
        for events in [vec![], vec![json!({"kind":"checkpoint","position":7})]] {
            let data = recover_history(&events, history.clone())?;
            assert_eq!(data["messages"][1]["id"], "a-recovered-2");
            assert_eq!(data["messages"][2]["parent_id"], "a-recovered-2");
            assert_eq!(data["messages"][2]["tool_results"][0]["output"], "ok");
            assert_eq!(data["title"], "kept");
            assert!(
                recover_history(&events, json!({"messages":[{"tool_results":"wrong"}]})).is_err()
            );
        }
        assert!(recover_history(&[], json!({"messages":null})).is_err());
        assert_eq!(recover_history(&[], json!({}))?, json!({"messages":[]}));
        Ok(())
    }

    #[test]
    fn replay_does_not_duplicate_a_persisted_stream_without_message_events() -> io::Result<()> {
        let data = json!({"messages":[{"id":"saved","role":"assistant","content":"done"}]});
        let events = [json!({"kind":"stream","id":"saved","text":"old fragment","calls":[]})];
        assert_eq!(recover_history(&events, data.clone())?, data);
        Ok(())
    }

    #[test]
    fn compact_record_preserves_numeric_format_and_position_order() -> io::Result<()> {
        let event = json!({"kind":"checkpoint","position":92,"cost":1.23e-5,"name":"ёж"});
        let mut line = Vec::new();
        write_line(&mut line, &event, 5)?;
        assert_eq!(
            String::from_utf8(line).unwrap(),
            "{\"kind\":\"checkpoint\",\"cost\":1.23e-05,\"name\":\"ёж\",\"position\":5}\n"
        );
        Ok(())
    }
    #[test]
    fn incomplete_multiblock_tail_is_removed_before_resuming() -> io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let dir = tmp.path().join("session");
        fs::create_dir(&dir)?;
        fs::write(
            dir.join("history.json"),
            r#"{"title":"Задача","messages":[]}"#,
        )?;
        fs::write(
            dir.join("journal.jsonl"),
            format!(
                "{{\"kind\":\"metadata\",\"position\":1}}\n{}",
                "x".repeat(20000)
            ),
        )?;
        assert_eq!(read_events(&dir, true, false)?.count(), 1);
        assert_eq!(
            append_events(
                &dir,
                &[
                    json!({"kind":"subagent_tool_started"}),
                    json!({"kind":"checkpoint"})
                ]
            )?,
            3
        );
        assert_eq!(read_events(&dir, false, false)?.count(), 1);
        assert_eq!(read_events(&dir, true, true)?.count(), 3);
        let saved: Value = serde_json::from_slice(&db::history(
            &db::open(tmp.path()).map_err(io::Error::other)?,
            "session",
        )?)?;
        assert_eq!(saved, json!({"title":"Задача","messages":[]}));
        Ok(())
    }

    #[test]
    fn concurrent_batches_have_unique_contiguous_positions() -> io::Result<()> {
        let root = tempfile::tempdir()?;
        let dir = tempfile::tempdir_in(root.path())?;
        std::thread::scope(|scope| {
            for _ in 0..6 {
                scope.spawn(|| {
                    append_events(dir.path(), &[json!({"kind":"a"}), json!({"kind":"b"})]).unwrap()
                });
            }
        });
        let saved = read_events(dir.path(), true, true)?.collect::<io::Result<Vec<_>>>()?;
        assert_eq!(saved.len(), 12);
        for (i, e) in saved.iter().enumerate() {
            assert_eq!(e["kind"], if i % 2 == 0 { "a" } else { "b" });
            assert_eq!(position_of(e), i as i64 + 1);
        }
        Ok(())
    }

    #[test]
    fn recovery_links_collisions_and_unknown_calls_without_retrying() -> io::Result<()> {
        let data = json!({"messages":[{"id":"a","role":"user","timestamp":1},{"id":"a-recovered-3","role":"user"}],"journal_position":1});
        let events = vec![
            json!({"kind":"message","message":{"id":"a","role":"user","timestamp":2},"position":2,"metadata":{"title":"after"},"token_updates":{"a":42}}),
            json!({"kind":"message","message":{"id":"b","parent_id":"a","role":"assistant","tool_calls":[{"id":"t"}]},"position":3,"metadata":{}}),
            json!({"kind":"stream","id":"c","model":"test","text":"partial","reasoning":"","timestamp":4,"calls":[{"id":"t","name":"read"}],"usage":{"output":12}}),
        ];
        let recovered = recover_history(&events, data)?;
        let m = &recovered["messages"];
        assert_eq!(m[0]["tokens"], 42);
        assert_eq!(m[2]["id"], "a-recovered-4");
        assert_eq!(m[3]["parent_id"], "a-recovered-4");
        assert_eq!(m[3]["tool_calls"], json!([]));
        assert_eq!(m[4]["content"], "partial\n\n[Interrupted]");
        assert_eq!(m[4]["tokens"], 12);
        assert_eq!(m[6]["tool_results"][0]["source_call_id"], "t");
        assert_eq!(m[6]["tool_results"][0]["status"], "error");
        assert_eq!(recovered["title"], "after");
        Ok(())
    }

    #[test]
    fn checkpoint_preserves_high_watermark_and_unsaved_runs() -> io::Result<()> {
        let root = tempfile::tempdir()?;
        let dir = tempfile::tempdir_in(root.path())?;
        let batch = vec![
            json!({"kind":"subagent_run_finished","run_id":"saved"}),
            json!({"kind":"subagent_run_finished","run_id":"pending"}),
            json!({"kind":"tool_started","call":{"id":"t"},"timestamp":1}),
            json!({"kind":"other"}),
        ];
        append_events(dir.path(), &batch)?;
        let events = read_events(dir.path(), true, true)?.collect::<io::Result<Vec<_>>>()?;
        compact_events(
            &db::open(root.path()).map_err(io::Error::other)?,
            db::split(dir.path())?.1,
            &events,
            &[json!({"id":"m","archived_result_ids":["t"]})],
            3,
            &HashSet::from(["saved".into()]),
        )?;
        let retained = read_events(dir.path(), true, true)?.collect::<io::Result<Vec<_>>>()?;
        assert_eq!(retained.len(), 3);
        assert_eq!(retained[0]["run_id"], "pending");
        assert_eq!(retained[1]["kind"], "other");
        assert_eq!(retained[2], json!({"kind":"checkpoint","position":4}));
        assert_eq!(append_events(dir.path(), &[json!({"kind":"other"})])?, 5);
        Ok(())
    }

    #[test]
    fn storage_regression_invalid_initial_batch_has_no_published_metadata() -> io::Result<()> {
        let root = tempfile::tempdir()?;
        let dir = tempfile::tempdir_in(root.path())?;
        let initial =
            json!({"kind":"message","metadata":{"title":"not saved","last_provider_input":15}});
        assert!(append_events(dir.path(), &[initial, Value::Null]).is_err());
        let conn = db::open(root.path()).map_err(io::Error::other)?;
        let id = db::split(dir.path())?.1;
        assert_eq!(db::revision(&conn, id).map_err(io::Error::other)?, None);
        let retry = json!({"kind":"metadata","metadata":{"title":"retry"}});
        assert_eq!(append_events(dir.path(), &[retry])?, 1);
        let saved: Value = serde_json::from_slice(&db::history(&conn, id)?)?;
        assert_eq!(saved, json!({"title":"retry","messages":[]}));
        Ok(())
    }

    #[test]
    fn sync_rollback_preserves_previous_batch() -> io::Result<()> {
        let root = tempfile::tempdir()?;
        let dir = tempfile::tempdir_in(root.path())?;
        append_events(dir.path(), &[json!({"kind":"metadata"})])?;
        let batch = [json!({"kind":"metadata","metadata":{"title":"not saved"}})];
        let result =
            append_events_with_sync(dir.path(), &batch, |_| Err(io::Error::other("sync failed")));
        assert!(result.is_err());
        assert_eq!(
            read_events(dir.path(), true, true)?.collect::<io::Result<Vec<_>>>()?,
            vec![json!({"kind":"metadata","position":1})]
        );
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn storage_regression_linked_journal_is_not_adopted_as_local_history() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let first = dir.path().join("first");
        let second = dir.path().join("second");
        let event = json!({"kind":"metadata","metadata":{"title":"archive"}});
        fs::create_dir(&first)?;
        fs::create_dir(&second)?;
        let original = b"{\"kind\":\"metadata\",\"position\":1}\n";
        fs::write(first.join("journal.jsonl"), original)?;
        fs::write(second.join("history.json"), "{}")?;
        std::os::unix::fs::symlink(first.join("journal.jsonl"), second.join("journal.jsonl"))?;
        assert!(append_events(&second, &[event]).is_err());
        assert!(read_events(&second, true, true).is_err());
        assert_eq!(fs::read(first.join("journal.jsonl"))?, original);
        assert_eq!(fs::read(second.join("history.json"))?, b"{}");
        Ok(())
    }
}
