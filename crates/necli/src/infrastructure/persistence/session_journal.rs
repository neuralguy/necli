//! Append-only JSONL recovery log for a single session.
use super::atomic::{atomic_write_bytes, json_bytes, lock_file, sync_directory, JsonNumbers};
use crate::core::json_parser::loads_bytes_strict;
use indexmap::IndexMap;
use serde::{ser::SerializeMap, Deserialize, Serializer};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File, OpenOptions},
    io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write},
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

pub fn lock_journal(directory: &Path) -> io::Result<File> {
    let path = directory.join("journal.lock");
    file_exists(&path)?;
    let guard = lock_file(path)?;
    file_exists(&directory.join("history.json"))?;
    Ok(guard)
}

pub struct EventReader {
    stream: Option<BufReader<File>>,
    path: PathBuf,
    include_worker_tools: bool,
    include_checkpoint: bool,
    buffer: Vec<u8>,
}

impl Iterator for EventReader {
    type Item = io::Result<Value>;
    fn next(&mut self) -> Option<Self::Item> {
        loop {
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
            if !self.include_worker_tools
                && [
                    &b"{\"kind\":\"subagent_tool_started\","[..],
                    &b"{\"kind\":\"subagent_tool_finished\","[..],
                    &b"{\"kind\":\"subagent_run_finished\","[..],
                ]
                .iter()
                .any(|prefix| self.buffer.starts_with(prefix))
            {
                continue;
            }
            let event: Value = match loads_bytes_strict(&self.buffer) {
                Ok(value) => value,
                Err(err) => {
                    self.stream = None;
                    return Some(Err(err.into()));
                }
            };
            // The prefix fast path above covers our own compact output;
            // other valid JSONL writers can reorder keys or insert spaces.
            if !self.include_worker_tools
                && matches!(
                    event.get("kind").and_then(Value::as_str),
                    Some(
                        "subagent_tool_started"
                            | "subagent_tool_finished"
                            | "subagent_run_finished"
                    )
                )
            {
                continue;
            }
            if !self.include_checkpoint {
                match event.get("kind") {
                    None => {
                        self.stream = None;
                        return Some(Err(bad("Missing journal field: kind")));
                    }
                    Some(k) if k == "checkpoint" => continue,
                    _ => {}
                }
            }
            return Some(Ok(event));
        }
    }
}

pub fn read_events(
    directory: &Path,
    include_worker_tools: bool,
    include_checkpoint: bool,
) -> io::Result<EventReader> {
    let path = directory.join("journal.jsonl");
    let stream = if file_exists(&path)? {
        Some(BufReader::new(File::open(&path)?))
    } else {
        None
    };
    Ok(EventReader {
        stream,
        path,
        include_worker_tools,
        include_checkpoint,
        buffer: Vec::new(),
    })
}

/// Serialize straight into the batch without cloning nested payloads. Keep
/// position last so a normal append needs only a bounded look at the tail.
fn write_line(output: &mut Vec<u8>, event: &Value, position: i64) -> io::Result<()> {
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

/// Offset after the last newline strictly before `end`, or zero.
fn line_start(stream: &mut File, mut end: u64) -> io::Result<u64> {
    let mut block = [0; 8192];
    while end != 0 {
        let start = end.saturating_sub(block.len() as u64);
        stream.seek(SeekFrom::Start(start))?;
        let slice = &mut block[..(end - start) as usize];
        stream.read_exact(slice)?;
        if let Some(boundary) = slice.iter().rposition(|&b| b == b'\n') {
            return Ok(start + boundary as u64 + 1);
        }
        end = start;
    }
    Ok(0)
}

#[derive(Deserialize)]
struct JournalPosition {
    position: i64,
}

fn end_position(stream: &mut File, size: u64) -> io::Result<i64> {
    let mut tail = [0; 64];
    let start = size.saturating_sub(tail.len() as u64);
    stream.seek(SeekFrom::Start(start))?;
    let tail = &mut tail[..(size - start) as usize];
    stream.read_exact(tail)?;
    const MARKER: &[u8] = b",\"position\":";
    let last = tail
        .strip_suffix(b"\n")
        .ok_or_else(|| bad("Incomplete journal record"))?;
    let line = last.strip_suffix(b"\r").unwrap_or(last);
    let number = line
        .windows(MARKER.len())
        .rposition(|window| window == MARKER)
        .and_then(|offset| line[offset + MARKER.len()..].strip_suffix(b"}"));
    if let Some(number) = number.filter(|n| !n.is_empty() && n.iter().all(u8::is_ascii_digit)) {
        return std::str::from_utf8(number)
            .ok()
            .and_then(|s| s.parse().ok())
            .ok_or_else(|| bad("Journal position out of range"));
    }

    // For imported/reformatted records, read only the last complete line.
    // Never restart numbering at one on an ambiguous or corrupt checkpoint.
    let start = line_start(stream, size - 1)?;
    stream.seek(SeekFrom::Start(start))?;
    let reader = BufReader::new(stream.take(size - start));
    let JournalPosition { position } = serde_json::from_reader(reader)
        .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
    if position < 0 {
        return Err(bad("Journal position out of range"));
    }
    Ok(position)
}

pub fn append_events(directory: &Path, events: &[Value]) -> io::Result<i64> {
    append_events_with_sync(directory, events, File::sync_all)
}
pub(super) fn append_events_with_sync(
    directory: &Path,
    events: &[Value],
    sync: impl FnOnce(&File) -> io::Result<()>,
) -> io::Result<i64> {
    fs::create_dir_all(directory)?;
    let path = directory.join("journal.jsonl");
    let _guard = lock_journal(directory)?;
    let history = directory.join("history.json");
    let initial = if history.try_exists()? {
        None
    } else {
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
        Some(json_bytes(&metadata, 2)?)
    };
    file_exists(&path)?;
    let mut stream = OpenOptions::new()
        .append(true)
        .create(true)
        .read(true)
        .open(&path)?;
    let mut size = stream.seek(SeekFrom::End(0))?;
    let mut position = 0;
    if size != 0 {
        stream.seek(SeekFrom::End(-1))?;
        let mut byte = [0];
        stream.read_exact(&mut byte)?;
        if byte != [b'\n'] {
            log::warn!(
                "session journal discarding an interrupted final write: {}",
                path.display()
            );
            size = line_start(&mut stream, size)?;
            stream.set_len(size)?;
        }
        if size > 0 {
            position = end_position(&mut stream, size)?;
        }
    }
    let mut data = Vec::new();
    for event in events {
        position = position
            .checked_add(1)
            .ok_or_else(|| bad("Journal position out of range"))?;
        write_line(&mut data, event, position)?;
    }
    // Validate the entire batch before publishing its title or accounting.
    // The manifest still precedes durable events for crash recovery.
    if let Some(bytes) = &initial {
        atomic_write_bytes(&history, bytes)?;
    }
    let result: io::Result<()> = (|| {
        stream.write_all(&data)?;
        sync(&stream)?;
        if size == 0 {
            sync_directory(directory)?;
            sync_directory(directory.parent().unwrap_or(directory))?;
        }
        Ok(())
    })();
    if let Err(err) = result {
        stream.set_len(size)?;
        if let Some(bytes) = initial {
            // Retire only the exact seed written by this failed attempt.
            if file_exists(&history)? && fs::read(&history)? == bytes {
                fs::remove_file(&history)?;
                sync_directory(directory)?;
            }
        }
        stream.sync_all()?;
        return Err(err);
    }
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
    directory: &Path,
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
        let bytes = fs::read(directory.join("history.json"))?;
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

pub fn compact_events(
    directory: &Path,
    events: &[Value],
    messages: &[Value],
    position: i64,
    saved_subagent_runs: &HashSet<String>,
) -> io::Result<()> {
    let path = directory.join("journal.jsonl");
    if !file_exists(&path)? {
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
    let mut data = Vec::new();
    for event in retained {
        write_line(&mut data, event, position_of(event))?;
    }
    atomic_write_bytes(&path, &data)?;
    sync_directory(directory)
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
        assert_eq!(
            append_events(
                &dir,
                &[json!({"kind":"metadata","position":90,"metadata":{"title":"Задача"}})]
            )?,
            1
        );
        let path = dir.join("journal.jsonl");
        assert_eq!(
            fs::read_to_string(&path)?,
            "{\"kind\":\"metadata\",\"metadata\":{\"title\":\"Задача\"},\"position\":1}\n"
        );
        OpenOptions::new()
            .append(true)
            .open(&path)?
            .write_all(&vec![b'x'; 20000])?;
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
        let saved: Value = serde_json::from_str(&fs::read_to_string(dir.join("history.json"))?)?;
        assert_eq!(saved, json!({"title":"Задача","messages":[]}));
        Ok(())
    }

    #[test]
    fn concurrent_batches_have_unique_contiguous_positions() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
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
        let dir = tempfile::tempdir()?;
        let batch = vec![
            json!({"kind":"subagent_run_finished","run_id":"saved"}),
            json!({"kind":"subagent_run_finished","run_id":"pending"}),
            json!({"kind":"tool_started","call":{"id":"t"},"timestamp":1}),
            json!({"kind":"other"}),
        ];
        append_events(dir.path(), &batch)?;
        let events = read_events(dir.path(), true, true)?.collect::<io::Result<Vec<_>>>()?;
        compact_events(
            dir.path(),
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
        let dir = tempfile::tempdir()?;
        let initial =
            json!({"kind":"message","metadata":{"title":"not saved","last_provider_input":15}});
        assert!(append_events(dir.path(), &[initial, Value::Null]).is_err());
        let history = dir.path().join("history.json");
        assert!(!history.exists());
        let retry = json!({"kind":"metadata","metadata":{"title":"retry"}});
        assert_eq!(append_events(dir.path(), &[retry])?, 1);
        let saved: Value = serde_json::from_slice(&fs::read(history)?)?;
        assert_eq!(saved, json!({"title":"retry","messages":[]}));
        Ok(())
    }

    #[test]
    fn storage_control_sync_rollback_does_not_remove_a_replacement_history() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let history = dir.path().join("history.json");
        let replacement = br#"{"messages":[],"title":"recovered externally"}"#;
        let batch = [json!({"kind":"metadata","metadata":{"title":"not saved"}})];
        let result = append_events_with_sync(dir.path(), &batch, |_| {
            fs::write(&history, replacement)?;
            Err(io::Error::other("sync failed"))
        });
        assert!(result.is_err());
        assert_eq!(fs::read(history)?, replacement);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn storage_regression_linked_journal_is_not_adopted_as_local_history() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let first = dir.path().join("first");
        let second = dir.path().join("second");
        let event = json!({"kind":"metadata","metadata":{"title":"archive"}});
        append_events(&first, std::slice::from_ref(&event))?;
        let original = fs::read(first.join("journal.jsonl"))?;
        fs::create_dir(&second)?;
        std::os::unix::fs::symlink(first.join("journal.jsonl"), second.join("journal.jsonl"))?;
        assert!(append_events(&second, &[event]).is_err());
        assert!(read_events(&second, true, true).is_err());
        assert_eq!(fs::read(first.join("journal.jsonl"))?, original);
        assert!(!second.join("history.json").exists());
        Ok(())
    }
}
