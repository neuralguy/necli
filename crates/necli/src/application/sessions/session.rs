mod progress;

use super::{
    accounting::{derived_reply, UsageAccounting, UsageRow},
    transcript::serialize_tool_result,
};
pub use crate::core::models::session::{CompressionBoundary as CompressionRecord, Message};
use crate::{
    application::prompts::runtime_events::is_runtime_event,
    core::{
        model_mapper::{string_repr, truthy},
        models::{
            archive::{ArchiveReference, ArchivedMapping, PayloadMapping},
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
            usage::{int_value, try_cache_cost_params},
        },
        ports::{pricing::PricingCatalog, session_notes::SessionNotesSource, tokens::TokenCounter},
    },
};
use chrono::Local;
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    collections::{HashMap, HashSet},
    sync::{
        atomic::{AtomicBool, AtomicI64, Ordering},
        Arc,
    },
    time::{SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

pub(super) fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
pub fn _validate_session_id(session_id: &str) -> Result<String, String> {
    let value = session_id.trim();
    if matches!(value, "" | "." | "..") || value.contains(['\0', '/', '\\', '\n', '\r']) {
        return Err(format!("Invalid session id: {}", string_repr(session_id)));
    }
    Ok(value.into())
}
pub type AccountingRow = (String, f64, String, i64, String, Option<JsonMap>);
pub fn _usage_rows(messages: &[Message]) -> Vec<AccountingRow> {
    messages
        .iter()
        .map(|message| {
            (
                message.id.clone(),
                message.timestamp,
                if message.role == "user" && _is_runtime_history_message(message) {
                    "runtime_event".into()
                } else {
                    message.role.clone()
                },
                message.tokens,
                message.model.clone(),
                message.usage.clone(),
            )
        })
        .collect()
}
fn num(d: Option<&JsonMap>, key: &str) -> i64 {
    d.and_then(|m| m.get(key)).and_then(int_value).unwrap_or(0)
}
fn read_usage(d: Option<&JsonMap>, key: &str) -> Result<i64, String> {
    match d.and_then(|u| u.get(key)).filter(|n| truthy(n)) {
        Some(v) => int_value(v).ok_or_else(|| format!("invalid usage {key}")),
        None => Ok(0),
    }
}

/// Exact usage takes precedence over a summary and a prefix of active raw messages.
pub fn iter_assistant_usage(
    rows: &[AccountingRow],
    token_counter: &dyn TokenCounter,
    compressions: &[(i64, String, String)],
    base_round_count: i64,
) -> Result<Vec<UsageRow>, String> {
    let mut indexes = HashMap::with_capacity(rows.len());
    let mut prefix_tokens = vec![0_i64];
    let mut round_numbers = Vec::with_capacity(rows.len());
    let mut round_number = base_round_count;
    for (index, (message_id, _, role, tokens, _, _)) in rows.iter().enumerate() {
        let lookup_id = if message_id.is_empty() {
            Cow::Owned(format!("__row_{index}"))
        } else {
            Cow::Borrowed(message_id.as_str())
        };
        if indexes.insert(lookup_id, index).is_some() {
            return Err(format!(
                "duplicate message id in accounting rows: {}",
                string_repr(message_id)
            ));
        }
        if role == "user" {
            round_number = round_number
                .checked_add(1)
                .ok_or("session round count exceeds supported range")?;
        }
        round_numbers.push(round_number);
        let context = if matches!(
            role.as_str(),
            "user" | "system" | "tool_result" | "assistant" | "runtime_event"
        ) {
            *tokens
        } else {
            0
        };
        prefix_tokens.push(
            prefix_tokens[index]
                .checked_add(context)
                .ok_or("session token count exceeds supported range")?,
        );
    }
    let mut normalized = Vec::with_capacity(compressions.len());
    let mut previous_boundary = None;
    let mut previous_round_count = base_round_count;
    for (count, through_id, summary) in compressions {
        let boundary = *indexes.get(through_id.as_str()).ok_or_else(|| {
            format!(
                "compression accounting boundary references missing message: {}",
                string_repr(through_id)
            )
        })?;
        if previous_boundary.is_some_and(|b| boundary < b) {
            return Err("compression accounting boundaries must not move backwards".into());
        }
        if *count < previous_round_count {
            return Err("compression accounting round counts must not move backwards".into());
        }
        if *count < round_numbers[boundary] {
            return Err("compression accounting round count is before its boundary".into());
        }
        if *count > round_number {
            return Err("compression accounting round count exceeds history".into());
        }
        normalized.push((*count, boundary, summary));
        previous_boundary = Some(boundary);
        previous_round_count = *count;
    }
    // Both sequences are monotone. Advance each boundary at most once;
    // only the last strictly earlier summary contributes to this answer.
    let mut next = 0;
    let mut active = None;
    let mut output = Vec::new();
    for (index, (_, _, role, tokens, model, usage)) in rows.iter().enumerate() {
        if role != "assistant" {
            continue;
        }
        if derived_reply(usage.as_ref()) {
            output.push((model.clone(), 0, 0, None));
            continue;
        }
        try_cache_cost_params(usage.as_ref())?;
        let (all_input, output_tokens) = if usage.as_ref().is_some_and(|u| {
            ["input", "output"]
                .iter()
                .any(|key| u.get(*key).is_some_and(truthy))
        }) {
            let input = read_usage(usage.as_ref(), "input")?;
            let out = read_usage(usage.as_ref(), "output")?;
            (input, if out == 0 { *tokens } else { out })
        } else {
            while let Some(&(count, boundary, summary)) = normalized.get(next) {
                if count >= round_numbers[index] {
                    break;
                }
                active = Some((boundary + 1, summary));
                next += 1;
            }
            let (start, summary_tokens) = active.map_or((0, 0), |(start, summary)| {
                (start, token_counter.count(summary, model))
            });
            (
                prefix_tokens[index]
                    .checked_sub(prefix_tokens[start])
                    .and_then(|value| value.checked_add(summary_tokens))
                    .ok_or("session token count exceeds supported range")?,
                *tokens,
            )
        };
        output.push((model.clone(), all_input, output_tokens, usage.clone()));
    }
    Ok(output)
}

pub fn _is_runtime_history_message(message: &Message) -> bool {
    message.synthetic
}
fn user_round(m: &Message) -> bool {
    m.role == "user" && !_is_runtime_history_message(m)
}
pub type MessageListener =
    Arc<dyn Fn(&mut Session, &Message, &JsonMap) -> Result<(), String> + Send + Sync>;
pub type PayloadArchiver =
    Arc<dyn Fn(&str, Vec<JsonMap>) -> Result<Vec<ArchiveReference>, String> + Send + Sync>;

/// Only token estimates affected by provider reconciliation need an undo
/// record. Never clone the conversation or materialize archived messages.
struct TokenCorrection {
    index: usize,
    previous: i64,
    count: i64,
}

struct ReplyCheckpoint {
    journal_position: i64,
    history_len: usize,
    provider_input: i64,
    assistant_tokens: i64,
    updated_at: f64,
    cost_cache: Option<JsonMap>,
}

impl ReplyCheckpoint {
    fn capture(session: &mut Session) -> Self {
        Self {
            journal_position: session.journal_position(),
            history_len: session.messages.len(),
            provider_input: session.last_provider_input,
            assistant_tokens: session._last_assistant_tokens,
            updated_at: session.updated_at,
            cost_cache: session._cost_cache.get_mut().take(),
        }
    }

    fn restore(self, session: &mut Session, reply_id: &str, corrections: &[TokenCorrection]) {
        // A custom listener can commit or change the session before returning
        // an error. Never pop a different message or undo an acknowledged write.
        if self.journal_position != session.journal_position()
            || session.messages.len() != self.history_len + 1
            || session._last_message_id() != reply_id
        {
            return;
        }
        session.messages.pop();
        for change in corrections {
            session.messages[change.index].tokens = change.previous;
        }
        session.last_provider_input = self.provider_input;
        session._last_assistant_tokens = self.assistant_tokens;
        session.updated_at = self.updated_at;
        *session._cost_cache.get_mut() = self.cost_cache;
    }
}

/// Store one conversation; messages before a compression remain part of the archive.
pub struct Session {
    pub id: String,
    pub title: String,
    pub working_dir: String,
    pub created_at: f64,
    pub updated_at: f64,
    pub messages: Vec<Message>,
    pub compressions: Vec<CompressionRecord>,
    pub compression_error: Option<String>,
    pub _cost_cache: Mutex<Option<JsonMap>>,
    pub _compressed_stats: Option<JsonMap>,
    pub system_prompt_tokens: i64,
    pub last_provider_input: i64,
    pub _last_assistant_tokens: i64,
    pub(crate) last_compression_reminder: (usize, i64),
    pub subagent_input_tokens: i64,
    pub subagent_output_tokens: i64,
    pub subagent_cache_read_tokens: i64,
    pub task_runs: Vec<PayloadMapping>,
    pub archive_payloads: Option<PayloadArchiver>,
    pub subagent_runs: Vec<JsonMap>,
    pub pending_subagent_runs: IndexMap<String, JsonMap>,
    pub subagent_activity: Vec<PayloadMapping>,
    /// Lazy buffer payloads inside subagent_runs, indexed by run and buffer position.
    pub archived_buffers: IndexMap<(usize, usize), ArchivedMapping>,
    pub subagent_usage: JsonMap,
    pub accounting: UsageAccounting,
    pub token_counter: Arc<dyn TokenCounter>,
    pub on_message: Option<MessageListener>,
    pub journal_position: Arc<AtomicI64>,
    pub notes_dirty: Arc<AtomicBool>,
    pub extra_metadata: JsonMap,
    pub(super) identity: Uuid,
    pub(super) tracked_by: Option<Uuid>,
}
impl Session {
    pub fn new(
        session_id: Option<&str>,
        title: Option<&str>,
        working_dir: Option<&str>,
        pricing: Arc<dyn PricingCatalog>,
        token_counter: Arc<dyn TokenCounter>,
    ) -> Result<Self, String> {
        let id = match session_id.filter(|s| !s.is_empty()) {
            Some(s) => _validate_session_id(s)?,
            None => Self::_generate_id(),
        };
        Ok(Self {
            id,
            title: title.unwrap_or("").into(),
            working_dir: working_dir.unwrap_or("").into(),
            created_at: now(),
            updated_at: now(),
            messages: vec![],
            compressions: vec![],
            compression_error: None,
            _cost_cache: Mutex::new(None),
            _compressed_stats: None,
            system_prompt_tokens: 0,
            last_provider_input: 0,
            _last_assistant_tokens: 0,
            last_compression_reminder: (0, 0),
            subagent_input_tokens: 0,
            subagent_output_tokens: 0,
            subagent_cache_read_tokens: 0,
            task_runs: vec![],
            archive_payloads: None,
            subagent_runs: vec![],
            pending_subagent_runs: IndexMap::new(),
            subagent_activity: vec![],
            archived_buffers: IndexMap::new(),
            subagent_usage: JsonMap::new(),
            accounting: UsageAccounting::new(pricing),
            token_counter,
            on_message: None,
            journal_position: Arc::new(AtomicI64::new(0)),
            notes_dirty: Arc::new(AtomicBool::new(false)),
            extra_metadata: JsonMap::new(),
            identity: Uuid::new_v4(),
            tracked_by: None,
        })
    }
    /// Identity of this loaded session, independent of title or archive ID.
    pub(crate) fn process_identity(&self) -> Uuid {
        self.identity
    }

    pub fn journal_position(&self) -> i64 {
        self.journal_position.load(Ordering::Acquire)
    }
    pub fn notes_dirty(&self) -> bool {
        self.notes_dirty.load(Ordering::Acquire)
    }
    pub fn copy_history_from(&mut self, source: &Session) -> Result<(), String> {
        self.messages = source.messages.clone();
        self.compressions = source
            .compressions
            .iter()
            .map(|c| CompressionRecord::from_dict(&c.to_dict()))
            .collect::<Result<_, _>>()?;
        self._compressed_stats = source._compressed_stats.clone().filter(|s| !s.is_empty());
        self.system_prompt_tokens = source.system_prompt_tokens;
        self.last_provider_input = source.last_provider_input;
        self._last_assistant_tokens = source._last_assistant_tokens;
        self.subagent_input_tokens = source.subagent_input_tokens;
        self.subagent_output_tokens = source.subagent_output_tokens;
        self.subagent_cache_read_tokens = source.subagent_cache_read_tokens;
        self.subagent_runs = source.subagent_runs.clone();
        self.archived_buffers = source.archived_buffers.clone();
        self.subagent_activity = source.subagent_activity.clone();
        self.task_runs = source.task_runs.clone();
        self.subagent_usage = source.subagent_usage.clone();
        self.title = source.title.clone();
        *self._cost_cache.get_mut() = None;
        Ok(())
    }
    pub fn _generate_id() -> String {
        format!(
            "{}_{}",
            Local::now().format("%Y%m%d_%H%M%S"),
            &Uuid::new_v4().simple().to_string()[..6]
        )
    }
    pub fn _last_message_id(&self) -> &str {
        self.messages.last().map(|m| m.id.as_str()).unwrap_or("")
    }
    fn new_message(&self, role: &str, content: &str, model: &str, linked: bool) -> Message {
        let mut m = Message::new(role, content);
        m.tokens = self.token_counter.count(content, model);
        m.model = model.into();
        if linked {
            m.parent_id = Some(self._last_message_id().into())
        }
        m
    }
    fn append_message(&mut self, m: Message, updates: JsonMap) -> Result<Message, String> {
        self.messages.push(m.clone());
        if matches!(
            m.role.as_str(),
            "user" | "assistant" | "system" | "tool_result"
        ) {
            *self._cost_cache.get_mut() = None;
        }
        self.updated_at = if m.role == "background_result" {
            m.timestamp
        } else {
            now()
        };
        if user_round(&m) {
            self._auto_title(&m.content);
        }
        if let Some(cb) = self.on_message.clone() {
            cb(self, &m, &updates)?;
        }
        Ok(m)
    }
    pub fn add_user_message(
        &mut self,
        content: &str,
        model: &str,
        attachments: Option<Vec<Value>>,
    ) -> Result<Message, String> {
        let mut m = self.new_message("user", content, model, true);
        m.attachments = attachments.unwrap_or_default();
        self.append_message(m, JsonMap::new())
    }
    pub fn add_assistant_message(
        &mut self,
        content: &str,
        model: &str,
        duration: f64,
        usage: Option<JsonMap>,
        reasoning: &str,
        intermediate: bool,
    ) -> Result<Message, String> {
        let mut m = Message::new("assistant", content);
        m.model = model.into();
        m.duration = Some(duration);
        m.usage = usage;
        m.parent_id = Some(self._last_message_id().into());
        m.reasoning = reasoning.into();
        m.intermediate = intermediate;
        m.tokens = read_usage(m.usage.as_ref(), "output")?;
        if m.tokens == 0 {
            m.tokens = self.token_counter.count(content, model)
        }
        let input = read_usage(m.usage.as_ref(), "input")?;
        let corrections = self.input_corrections(input, model)?;
        let checkpoint = self
            .on_message
            .is_some()
            .then(|| ReplyCheckpoint::capture(self));
        let updates = self.apply_token_corrections(&corrections);
        if input > 0 {
            self.last_provider_input = input;
        }
        self._last_assistant_tokens = m.tokens;
        let id = m.id.clone();
        self.append_message(m, updates).inspect_err(|_| {
            if let Some(checkpoint) = checkpoint {
                checkpoint.restore(self, &id, &corrections);
            }
        })
    }
    pub fn _reconcile_input_tokens(
        &mut self,
        real_input: i64,
        model: &str,
    ) -> Result<JsonMap, String> {
        let corrections = self.input_corrections(real_input, model)?;
        Ok(self.apply_token_corrections(&corrections))
    }
    fn apply_token_corrections(&mut self, corrections: &[TokenCorrection]) -> JsonMap {
        let mut updates = JsonMap::new();
        for change in corrections {
            let message = &mut self.messages[change.index];
            message.tokens = change.count;
            updates.insert(message.id.clone(), change.count.into());
        }
        if !updates.is_empty() {
            *self._cost_cache.get_mut() = None;
        }
        updates
    }
    fn input_corrections(
        &self,
        real_input: i64,
        model: &str,
    ) -> Result<Vec<TokenCorrection>, String> {
        let mut changes = Vec::new();
        if real_input <= 0 || self.messages.is_empty() {
            return Ok(changes);
        }
        let start = self.active_start_index()?;
        let (mut assistant_tokens, mut heuristic_sum) = (0i64, 0i64);
        for m in &self.messages[start..] {
            let total = if m.role == "assistant" {
                &mut assistant_tokens
            } else {
                &mut heuristic_sum
            };
            *total = total
                .checked_add(m.tokens)
                .ok_or("session token count exceeds supported range")?;
        }
        let compression_tokens = self
            .latest_compression()
            .map(|c| self.token_counter.count(&c.summary, model))
            .unwrap_or(0);
        let target = real_input
            .checked_sub(assistant_tokens)
            .and_then(|n| n.checked_sub(compression_tokens))
            .and_then(|n| n.checked_sub(self.system_prompt_tokens))
            .ok_or("session token count exceeds supported range")?;
        if target <= 0 || heuristic_sum <= 0 {
            return Ok(changes);
        }
        let ratio = target as f64 / heuristic_sum as f64;
        if (ratio - 1.0).abs() < 0.02 {
            return Ok(changes);
        }
        for (index, m) in self.messages.iter().enumerate().skip(start) {
            if m.role != "assistant" && m.tokens > 0 {
                let tokens = ((m.tokens as f64 * ratio).round_ties_even() as i64).max(1);
                if tokens != m.tokens {
                    changes.push(TokenCorrection {
                        index,
                        previous: m.tokens,
                        count: tokens,
                    });
                }
            }
        }
        Ok(changes)
    }
    pub fn add_system_message(&mut self, content: &str, model: &str) -> Result<Message, String> {
        self.append_message(
            self.new_message("system", content, model, false),
            JsonMap::new(),
        )
    }
    pub fn add_runtime_event(&mut self, content: &str, model: &str) -> Result<Message, String> {
        if !is_runtime_event(content) {
            return Err("Runtime events must use the NeCLI event envelope".into());
        }
        let mut m = self.new_message("user", content, model, true);
        m.synthetic = true;
        self.append_message(m, JsonMap::new())
    }
    pub fn add_tool_result(
        &mut self,
        content: &str,
        model: &str,
        tool_results: Option<Vec<JsonMap>>,
    ) -> Result<Message, String> {
        let mut m = self.new_message("tool_result", content, model, true);
        m.tool_results = tool_results.unwrap_or_default();
        self.append_message(m, JsonMap::new())
    }
    pub fn add_background_result(
        &mut self,
        call: &ToolCall,
        result: &ToolResult,
    ) -> Result<Message, String> {
        let mut m = Message::new("background_result", &result.output);
        m.tool_calls = vec![json!({"id":call.id,"name":call.tool_name,"args":call.args})
            .as_object()
            .unwrap()
            .clone()];
        m.tool_results = vec![serialize_tool_result(result)];
        self.append_message(m, JsonMap::new())
    }
    pub fn add_worked_message(&mut self, content: &str, model: &str) -> Result<Message, String> {
        self.append_message(
            self.new_message("worked", content, model, false),
            JsonMap::new(),
        )
    }
    pub fn add_tool_call_message(
        &mut self,
        content: &str,
        model: &str,
        tool_calls: Option<Vec<JsonMap>>,
    ) -> Result<Message, String> {
        let mut m = self.new_message("tool_call", content, model, false);
        m.tool_calls = tool_calls.unwrap_or_default();
        self.append_message(m, JsonMap::new())
    }
    pub fn _message_index(&self, message_id: &str) -> Result<usize, String> {
        let mut matches = self
            .messages
            .iter()
            .enumerate()
            .filter(|(_, m)| m.id == message_id);
        if let (Some((i, _)), None) = (matches.next(), matches.next()) {
            Ok(i)
        } else {
            Err(format!(
                "compression boundary references invalid message id: {}",
                string_repr(message_id)
            ))
        }
    }
    pub fn validate_compressions(&self) -> Result<(), String> {
        if self.compressions.is_empty() {
            return Ok(());
        }
        // Index only referenced IDs. A duplicate unreferenced ID in a
        // legacy archive must not invalidate an otherwise valid boundary.
        enum Boundary {
            Missing,
            Found(usize, i64),
            Ambiguous,
        }
        let mut references: HashMap<_, _> = self
            .compressions
            .iter()
            .map(|record| (record.through_message_id.as_str(), Boundary::Missing))
            .collect();
        let legacy = self.base("messages");
        let mut total = legacy;
        for (index, message) in self.messages.iter().enumerate() {
            if user_round(message) {
                total = total
                    .checked_add(1)
                    .ok_or("session round count exceeds supported range")?;
            }
            if let Some(slot) = references.get_mut(message.id.as_str()) {
                *slot = match slot {
                    Boundary::Missing => Boundary::Found(index, total),
                    _ => Boundary::Ambiguous,
                };
            }
        }
        let mut seen = HashSet::with_capacity(self.compressions.len());
        let mut previous_boundary = None;
        let mut previous_round_count = legacy;
        for c in &self.compressions {
            if !seen.insert(&c.id) {
                return Err(format!("duplicate compression id: {}", string_repr(&c.id)));
            }
            let Some(&Boundary::Found(boundary, covered)) =
                references.get(c.through_message_id.as_str())
            else {
                return Err(format!(
                    "compression boundary references invalid message id: {}",
                    string_repr(&c.through_message_id)
                ));
            };
            if previous_boundary.is_some_and(|b| boundary < b) {
                return Err("compression boundaries must not move backwards".into());
            }
            if c.round_count < covered {
                return Err("compression round_count is before its message boundary".into());
            }
            if c.round_count > total {
                return Err("compression round_count exceeds the session history".into());
            }
            if c.round_count < previous_round_count {
                return Err("compression round counts must not move backwards".into());
            }
            previous_boundary = Some(boundary);
            previous_round_count = c.round_count;
        }
        Ok(())
    }
    pub fn latest_compression(&self) -> Option<&CompressionRecord> {
        self.compressions.last()
    }
    pub fn active_start_index(&self) -> Result<usize, String> {
        match self.latest_compression() {
            Some(c) => Ok(self._message_index(&c.through_message_id)? + 1),
            None => Ok(0),
        }
    }
    pub fn active_messages(&self) -> Result<&[Message], String> {
        Ok(&self.messages[self.active_start_index()?..])
    }
    pub fn active_compression_tokens(&self) -> i64 {
        self.latest_compression()
            .map(|c| self.token_counter.count(&c.summary, self.last_model()))
            .unwrap_or(0)
    }
    pub fn legacy_compression_summary(&self) -> Result<String, String> {
        if !self.compressions.is_empty()
            || self
                ._compressed_stats
                .as_ref()
                .is_none_or(JsonMap::is_empty)
            || self.messages.len() < 2
        {
            return Ok(String::new());
        }
        let meta = &self.messages[0];
        let summary = &self.messages[1];
        if meta.role == "system"
            && meta.content()?.trim_start().starts_with("[compressed")
            && summary.role == "system"
        {
            return summary.content();
        }
        Ok(String::new())
    }
    pub fn _round_boundaries(&self) -> Result<Vec<usize>, String> {
        Ok(self
            .messages
            .iter()
            .enumerate()
            .skip(self.active_start_index()?)
            .filter_map(|(i, m)| user_round(m).then_some(i))
            .collect())
    }
    pub fn tail_split_index(&self, keep_recent_rounds: i64) -> Result<usize, String> {
        let bounds = self._round_boundaries()?;
        if bounds.len() as i64 <= keep_recent_rounds {
            return Ok(0);
        }
        bounds
            .get((bounds.len() as i64 - keep_recent_rounds) as usize)
            .copied()
            .ok_or_else(|| "list index out of range".into())
    }
    pub fn _auto_title(&mut self, user_text: &str) {
        if self.title.is_empty() {
            self.title = user_text.split_whitespace().collect::<Vec<_>>().join(" ")
        }
    }
    pub fn models_used(&self) -> Vec<String> {
        let mut seen = HashSet::new();
        self.messages
            .iter()
            .filter(|m| !matches!(m.model.as_str(), "" | "unknown") && seen.insert(&m.model))
            .map(|m| m.model.clone())
            .collect()
    }
    pub fn last_model(&self) -> &str {
        self.messages
            .iter()
            .rev()
            .map(|m| m.model.as_str())
            .find(|m| !matches!(*m, "" | "unknown"))
            .unwrap_or("")
    }
    fn base(&self, key: &str) -> i64 {
        num(self._compressed_stats.as_ref(), key)
    }
    pub fn cache_read_tokens(&self) -> i64 {
        self.base("cache_read_tokens")
            + self
                .messages
                .iter()
                .filter(|m| m.role == "assistant")
                .map(|m| num(m.usage.as_ref(), "cache_read"))
                .sum::<i64>()
    }
    pub fn input_tokens(&self) -> Result<i64, String> {
        self._compute_cost()?
            .values()
            .map(|s| num(s.as_object(), "input_tokens"))
            .try_fold(self.base("input_tokens"), i64::checked_add)
            .ok_or_else(|| "session token count exceeds supported range".into())
    }
    pub fn output_tokens(&self) -> i64 {
        self.base("output_tokens")
            + self
                .messages
                .iter()
                .filter(|m| m.role == "assistant" && !derived_reply(m.usage.as_ref()))
                .map(|m| m.tokens)
                .sum::<i64>()
    }
    pub fn total_tokens(&self) -> Result<i64, String> {
        self.input_tokens()?
            .checked_add(self.output_tokens())
            .ok_or_else(|| "session token count exceeds supported range".into())
    }
    pub fn apply_subagent_archive(
        &mut self,
        task: ArchivedMapping,
        terminal: Option<JsonMap>,
    ) -> Result<(), String> {
        let run_id = task.get_item("id")?;
        if !self
            .task_runs
            .iter()
            .any(|r| r.metadata().get("id") == Some(&run_id))
        {
            self.task_runs.push(task.into())
        }
        if let Some(run) = terminal {
            if !self
                .subagent_runs
                .iter()
                .any(|r| r.get("run_id") == Some(&run_id))
            {
                self.subagent_runs.push(run)
            }
        }
        for worker in &mut self.subagent_activity {
            let data = match worker {
                PayloadMapping::Resident(d) => d,
                PayloadMapping::Archived(w) => &mut w.metadata,
            };
            if data.get("run_id") == Some(&run_id) {
                data.insert("finished".into(), true.into());
            }
        }
        Ok(())
    }
    pub fn add_subagent_run(&mut self, run: JsonMap) {
        self.subagent_runs.push(run);
        self.updated_at = now();
    }
    pub fn context_tokens(&self) -> Result<i64, String> {
        if self.last_provider_input > 0 {
            return Ok(self.last_provider_input + self._last_assistant_tokens);
        }
        let active = self
            .active_messages()?
            .iter()
            .filter(|m| {
                matches!(
                    m.role.as_str(),
                    "user" | "system" | "tool_result" | "assistant"
                )
            })
            .map(|m| m.tokens)
            .sum::<i64>();
        Ok(active + self.active_compression_tokens() + self.system_prompt_tokens)
    }
    pub fn assistant_usage(&self) -> Result<Vec<UsageRow>, String> {
        let compressions = self
            .compressions
            .iter()
            .map(|c| {
                (
                    c.round_count,
                    c.through_message_id.clone(),
                    c.summary.clone(),
                )
            })
            .collect::<Vec<_>>();
        iter_assistant_usage(
            &_usage_rows(&self.messages),
            self.token_counter.as_ref(),
            &compressions,
            self.base("messages"),
        )
    }
    pub fn _compute_cost(&self) -> Result<JsonMap, String> {
        let mut cache = self._cost_cache.lock();
        if let Some(c) = cache.as_ref() {
            return Ok(c.clone());
        }
        let cost = self.accounting.try_compute(self.assistant_usage()?)?;
        *cache = Some(cost.clone());
        Ok(cost)
    }
    pub fn subagent_cost(&self) -> f64 {
        self.accounting.subagent_cost(&self.subagent_usage)
    }
    fn agent_cost_from_rows(&self, rows: &JsonMap) -> f64 {
        let base = self
            ._compressed_stats
            .as_ref()
            .and_then(|d| d.get("total_cost"))
            .and_then(Value::as_f64)
            .unwrap_or(0.);
        base + rows
            .values()
            .filter_map(|row| row["total_cost"].as_f64())
            .sum::<f64>()
    }
    pub fn agent_cost(&self) -> Result<f64, String> {
        Ok(self.agent_cost_from_rows(&self._compute_cost()?))
    }
    pub(crate) fn agent_cost_estimate(&self) -> Result<Option<f64>, String> {
        let rows = self._compute_cost()?;
        if rows.values().any(|row| row["cost_known"] == false) {
            return Ok(None);
        }
        let cost = self.agent_cost_from_rows(&rows);
        if !cost.is_finite() {
            return Err("session cost exceeds supported range".into());
        }
        Ok(Some(cost))
    }
    pub fn total_cost(&self) -> Result<f64, String> {
        let total = self.agent_cost()? + self.accounting.try_subagent_cost(&self.subagent_usage)?;
        if !total.is_finite() {
            return Err("session cost exceeds supported range".into());
        }
        Ok(total)
    }
    pub fn total_duration(&self) -> f64 {
        self.messages
            .iter()
            .filter(|m| m.role == "assistant")
            .filter_map(|m| m.duration)
            .sum()
    }
    pub fn compression_round_count(&self) -> i64 {
        self.latest_compression()
            .map(|c| c.round_count)
            .unwrap_or_else(|| self.base("messages"))
    }
    pub fn message_count(&self) -> i64 {
        self.base("messages") + self.messages.iter().filter(|m| user_round(m)).count() as i64
    }
    pub fn summary(&self) -> Result<JsonMap, String> {
        let mut cost = self._compute_cost()?;
        let total = self.total_cost()?;
        let cost_known = !cost.values().any(|row| row["cost_known"] == false);
        let round = |n: f64, p: usize| format!("{n:.p$}").parse::<f64>().unwrap_or(n);
        cost.retain(|model, _| !matches!(model.as_str(), "" | "unknown"));
        for values in cost.values_mut().filter_map(Value::as_object_mut) {
            for value in values.values_mut().filter(|v| v.is_f64()) {
                *value = round(value.as_f64().unwrap(), 8).into();
            }
        }
        let mut summary = json!({
            "id":self.id,"title":self.title,"working_dir":self.working_dir,"created_at":self.created_at,"updated_at":self.updated_at,
            "models":self.models_used(),"last_model":self.last_model(),"messages":self.message_count(),
            "cache_read_tokens":self.cache_read_tokens(),"input_tokens":self.input_tokens()?,"output_tokens":self.output_tokens(),
            "subagent_input_tokens":self.subagent_input_tokens,"subagent_output_tokens":self.subagent_output_tokens,
            "subagent_cache_read_tokens":self.subagent_cache_read_tokens,"subagent_usage":self.subagent_usage,
            "total_tokens":self.total_tokens()?,"context_tokens":self.context_tokens()?,"total_cost":round(total,8),
            "total_duration":round(self.total_duration(),2),"cost_by_model":cost,"compressed_stats":self._compressed_stats
        }).as_object().unwrap().clone();
        if !cost_known {
            summary.insert("cost_known".into(), false.into());
        }
        Ok(summary)
    }
}
impl SessionNotesSource for Session {
    fn title(&self) -> &str {
        &self.title
    }
    fn active_messages(&self) -> Vec<Message> {
        self.active_messages()
            .expect("invalid compression boundary in session notes")
            .to_vec()
    }
    fn latest_compression(&self) -> Option<CompressionRecord> {
        self.latest_compression().cloned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Counter;
    impl TokenCounter for Counter {
        fn count(&self, text: &str, _: &str) -> i64 {
            text.chars().count() as i64
        }
    }

    #[test]
    fn malformed_archive_accounting_is_reported_instead_of_panicking() {
        let row = |id: &str, tokens, usage: Value| {
            (
                id.to_string(),
                0.0,
                "assistant".into(),
                tokens,
                "model".into(),
                usage.as_object().cloned(),
            )
        };
        for (key, bad) in [
            ("cache_read", json!("bad")),
            ("cache_creation", json!([1])),
            ("cache_creation_factor", Value::Null),
            ("cache_read_factor", json!("not a float")),
        ] {
            let rows = [row("a", 1, json!({(key):bad}))];
            assert_eq!(
                iter_assistant_usage(&rows, &Counter, &[], 0).unwrap_err(),
                format!("invalid usage {key}")
            );
        }
        let rows = [row("a", i64::MAX, Value::Null), row("b", 1, Value::Null)];
        assert!(iter_assistant_usage(&rows, &Counter, &[], 0).is_err());
    }
}
