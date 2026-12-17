use super::session::{CompressionRecord, Message, Session};
use crate::core::{
    models::{
        archive::{ArchiveReference, ArchivedMapping, PayloadMapping},
        primitives::JsonMap,
        session::SessionSnapshot,
    },
    ports::{
        pricing::PricingCatalog, session::SessionRepository, session_notes::SessionNotesSource,
        tokens::TokenCounter,
    },
};
use indexmap::IndexMap;
use parking_lot::{Mutex, ReentrantMutex};
use serde::de::DeserializeOwned;
use serde_json::{json, Value};
use std::{
    cell::RefCell,
    collections::HashSet,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, AtomicI64, Ordering},
        Arc,
    },
};
use uuid::Uuid;

pub type SharedSession = Arc<Mutex<Session>>;
type ArchivedMappings = IndexMap<(String, usize), ArchivedMapping>;

fn pack_mappings(
    records: &[PayloadMapping],
    name: &str,
    archived: &mut ArchivedMappings,
) -> Vec<JsonMap> {
    records
        .iter()
        .enumerate()
        .map(|(i, m)| {
            if let PayloadMapping::Archived(lazy) = m {
                archived.insert((name.into(), i), lazy.clone());
            }
            m.metadata().clone()
        })
        .collect()
}
fn unpack_mappings(snapshot: &SessionSnapshot, name: &str) -> Result<Vec<PayloadMapping>, String> {
    let Some(value) = snapshot.metadata.get(name) else {
        return Ok(vec![]);
    };
    value
        .as_array()
        .ok_or_else(|| format!("{name} must be a list"))?
        .iter()
        .enumerate()
        .map(|(i, value)| {
            if let Some(lazy) = snapshot.archived_mappings.get(&(name.into(), i)) {
                return Ok(lazy.clone().into());
            }
            value
                .as_object()
                .cloned()
                .map(Into::into)
                .ok_or_else(|| format!("{name} must contain objects"))
        })
        .collect()
}
fn archived_buffers(snapshot: &SessionSnapshot) -> IndexMap<(usize, usize), ArchivedMapping> {
    snapshot
        .archived_mappings
        .iter()
        .filter_map(|((key, i), v)| {
            let n = key
                .strip_prefix("subagent_runs[")?
                .strip_suffix("].buffers")?
                .parse()
                .ok()?;
            Some(((n, *i), v.clone()))
        })
        .collect()
}

/// Copy the aggregate without services, callbacks, cached totals, or uncommitted completions.
pub fn snapshot_session(session: &Session) -> Result<SessionSnapshot, String> {
    let mut archived_mappings = IndexMap::new();
    let task_runs = pack_mappings(&session.task_runs, "task_runs", &mut archived_mappings);
    for ((n, i), mapping) in &session.archived_buffers {
        archived_mappings.insert((format!("subagent_runs[{n}].buffers"), *i), mapping.clone());
    }
    let activity = pack_mappings(
        &session.subagent_activity,
        "subagent_activity",
        &mut archived_mappings,
    );
    let mut metadata = session.extra_metadata.clone();
    metadata.extend(json!({
        "title":session.title,"working_dir":session.working_dir,"created_at":session.created_at,"updated_at":session.updated_at,
        "compressions":session.compressions.iter().map(CompressionRecord::to_dict).collect::<Vec<_>>(),
        "compression_error":session.compression_error,"_compressed_stats":session._compressed_stats,
        "system_prompt_tokens":session.system_prompt_tokens,"last_provider_input":session.last_provider_input,
        "_last_assistant_tokens":session._last_assistant_tokens,"subagent_input_tokens":session.subagent_input_tokens,
        "subagent_output_tokens":session.subagent_output_tokens,"subagent_cache_read_tokens":session.subagent_cache_read_tokens,
        "task_runs":task_runs,"subagent_runs":session.subagent_runs,"subagent_activity":activity,
        "subagent_usage":session.subagent_usage,"journal_position":session.journal_position(),
    }).as_object().unwrap().clone());
    Ok(SessionSnapshot {
        session_id: session.id.clone(),
        messages: session.messages.clone(),
        metadata,
        archived_mappings,
    })
}

fn extract<T: DeserializeOwned>(data: &mut JsonMap, key: &str, dest: &mut T) -> Result<(), String> {
    if let Some(v) = data.remove(key) {
        *dest = serde_json::from_value(v).map_err(|e| format!("{key}: {e}"))?
    }
    Ok(())
}
pub fn restore_session(
    snapshot: &SessionSnapshot,
    pricing: Arc<dyn PricingCatalog>,
    token_counter: Arc<dyn TokenCounter>,
) -> Result<Session, String> {
    let mut session = Session::new(
        Some(&snapshot.session_id),
        None,
        None,
        pricing,
        token_counter,
    )?;
    let mut extra = snapshot.metadata.clone();
    macro_rules! fields { ($($name:ident),*)=>{$(extract(&mut extra,stringify!($name),&mut session.$name)?;)*}; }
    fields!(
        title,
        working_dir,
        created_at,
        updated_at,
        compression_error,
        _compressed_stats,
        system_prompt_tokens,
        last_provider_input,
        _last_assistant_tokens,
        subagent_input_tokens,
        subagent_output_tokens,
        subagent_cache_read_tokens,
        subagent_runs,
        subagent_usage
    );
    if let Some(values) = extra.remove("compressions") {
        session.compressions = values
            .as_array()
            .ok_or("compressions must be a list")?
            .iter()
            .map(CompressionRecord::from_value)
            .collect::<Result<_, _>>()?;
    }
    session.task_runs = unpack_mappings(snapshot, "task_runs")?;
    session.subagent_activity = unpack_mappings(snapshot, "subagent_activity")?;
    session.archived_buffers = archived_buffers(snapshot);
    extra.remove("task_runs");
    extra.remove("subagent_activity");
    if let Some(pos) = extra.remove("journal_position") {
        session.journal_position.store(
            pos.as_i64().ok_or("invalid journal_position")?,
            Ordering::Release,
        )
    }
    session.extra_metadata = extra;
    session.id = snapshot.session_id.clone();
    session.messages = snapshot.messages.clone();
    *session._cost_cache.get_mut() = None;
    Ok(session)
}

#[derive(Clone)]
struct Notes {
    title: String,
    messages: Vec<Message>,
    compression: Option<CompressionRecord>,
}
impl SessionNotesSource for Notes {
    fn title(&self) -> &str {
        &self.title
    }
    fn active_messages(&self) -> Vec<Message> {
        self.messages.clone()
    }
    fn latest_compression(&self) -> Option<CompressionRecord> {
        self.compression.clone()
    }
}
#[derive(Clone)]
struct Pending {
    id: String,
    events: Vec<JsonMap>,
    position: Arc<AtomicI64>,
    dirty: Arc<AtomicBool>,
    notes: Option<Arc<Notes>>,
}
impl Pending {
    fn new(session: &Session) -> Result<Self, String> {
        let notes = if session.notes_dirty() {
            Some(Arc::new(Notes {
                title: session.title.clone(),
                messages: session.active_messages()?.to_vec(),
                compression: session.latest_compression().cloned(),
            }))
        } else {
            None
        };
        Ok(Self {
            id: session.id.clone(),
            events: vec![],
            position: session.journal_position.clone(),
            dirty: session.notes_dirty.clone(),
            notes,
        })
    }
}
#[derive(Default)]
struct State {
    pending: IndexMap<Uuid, Pending>,
    compression_saves: HashSet<Uuid>,
}
type SharedState = Arc<ReentrantMutex<RefCell<State>>>;
struct CompressionGuard(SharedState, Uuid);
impl Drop for CompressionGuard {
    fn drop(&mut self) {
        self.0.lock().borrow_mut().compression_saves.remove(&self.1);
    }
}

#[derive(Clone)]
pub struct SessionService {
    pub repository: Arc<dyn SessionRepository>,
    pub pricing: Arc<dyn PricingCatalog>,
    pub token_counter: Arc<dyn TokenCounter>,
    state: SharedState,
    identity: Uuid,
}
impl SessionService {
    pub fn new(
        repository: Arc<dyn SessionRepository>,
        pricing: Arc<dyn PricingCatalog>,
        token_counter: Arc<dyn TokenCounter>,
    ) -> Self {
        Self {
            repository,
            pricing,
            token_counter,
            state: Arc::new(ReentrantMutex::new(RefCell::new(State::default()))),
            identity: Uuid::new_v4(),
        }
    }
    pub fn create(&self, working_dir: &str) -> Result<Session, String> {
        let mut session = Session::new(
            None,
            None,
            Some(working_dir),
            self.pricing.clone(),
            self.token_counter.clone(),
        )?;
        self.track(&mut session)?;
        Ok(session)
    }
    pub fn load(&self, session_id: &str) -> Result<Option<Session>, String> {
        self._flush_subagent_events()?;
        let Some(snapshot) = self.repository.load(session_id)? else {
            return Ok(None);
        };
        let mut session =
            restore_session(&snapshot, self.pricing.clone(), self.token_counter.clone())?;
        self.attach(&mut session);
        Ok(Some(session))
    }
    pub fn history_size(&self, session_id: &str) -> Result<i64, String> {
        self.repository.history_size(session_id)
    }
    fn attach(&self, session: &mut Session) {
        let writer = self.clone();
        session.on_message = Some(Arc::new(move |s, m, updates| {
            writer.record_message(s, m, Some(updates))
        }));
        let archiver = self.clone();
        session.archive_payloads = Some(Arc::new(move |id, payloads| {
            archiver.archive_payloads(id, payloads)
        }));
        session.tracked_by = Some(self.identity);
    }
    pub fn track(&self, session: &mut Session) -> Result<(), String> {
        if session.tracked_by == Some(self.identity) && session.on_message.is_some() {
            return Ok(());
        }
        if !session.messages.is_empty() {
            self.save(session)?;
        }
        self.attach(session);
        Ok(())
    }

    fn commit(
        &self,
        identity: Uuid,
        session: Option<&Session>,
        mut events: Vec<JsonMap>,
    ) -> Result<(), String> {
        let state = self.state.lock();
        let pending = state.borrow().pending.get(&identity).cloned();
        if pending.is_none() && events.is_empty() {
            return Ok(());
        }
        if let Some(mut pending) = pending {
            // The live session can already contain a reply awaiting journal
            // acknowledgement. Only publish the earlier committed notes;
            // if writing them fails the batch remains available for retry.
            let mut wrote_notes = false;
            if pending.dirty.load(Ordering::Acquire) {
                if let Some(notes) = pending.notes.as_deref() {
                    self.repository.save_notes(&pending.id, notes)?;
                    wrote_notes = true;
                }
            }
            pending.events.append(&mut events);
            let pos = self.repository.append_events(&pending.id, pending.events)?;
            pending.position.store(pos, Ordering::Release);
            if wrote_notes {
                pending.dirty.store(false, Ordering::Release);
            }
        } else if let Some(s) = session {
            let pos = self.repository.append_events(&s.id, events)?;
            s.journal_position.store(pos, Ordering::Release);
        }
        state.borrow_mut().pending.shift_remove(&identity);
        Ok(())
    }
    pub fn _commit_events(&self, session: &Session, events: Vec<JsonMap>) -> Result<(), String> {
        self.commit(session.identity, Some(session), events)
    }
    pub fn _flush_subagent_events(&self) -> Result<(), String> {
        let state = self.state.lock();
        let ids = state.borrow().pending.keys().copied().collect::<Vec<_>>();
        for id in ids {
            self.commit(id, None, vec![])?;
        }
        Ok(())
    }
    pub fn append_event(&self, session: &mut Session, event: JsonMap) -> Result<(), String> {
        let state = self.state.lock();
        if event
            .get("kind")
            .and_then(Value::as_str)
            .ok_or("missing event kind")?
            .starts_with("subagent_")
        {
            session.apply_subagent_progress(&event)?;
            let flush = {
                let mut s = state.borrow_mut();
                let pending = match s.pending.entry(session.identity) {
                    indexmap::map::Entry::Occupied(e) => e.into_mut(),
                    indexmap::map::Entry::Vacant(e) => e.insert(Pending::new(session)?),
                };
                pending.events.push(event);
                pending.events.len() >= 10
            };
            if flush {
                self._commit_events(session, vec![])?;
            }
        } else {
            self._commit_events(session, vec![event])?;
        }
        Ok(())
    }
    pub fn record_message(
        &self,
        session: &mut Session,
        message: &Message,
        token_updates: Option<&JsonMap>,
    ) -> Result<(), String> {
        let mut event=json!({"kind":"message","message":message.try_to_dict()?,"metadata":{
            "id":session.id,"title":session.title,"working_dir":session.working_dir,"created_at":session.created_at,
            "updated_at":session.updated_at,"last_provider_input":session.last_provider_input
        }}).as_object().unwrap().clone();
        if let Some(updates) = token_updates.filter(|u| !u.is_empty()) {
            event.insert("token_updates".into(), json!(updates));
        }
        let _lock = self.state.lock();
        self.append_event(session, event)?;
        session.notes_dirty.store(true, Ordering::Release);
        Ok(())
    }

    pub fn _apply_saved_snapshot(
        &self,
        session: &mut Session,
        snapshot: &SessionSnapshot,
        persisted: Option<&SessionSnapshot>,
    ) -> Result<(), String> {
        let Some(persisted) = persisted else {
            return Ok(());
        };
        let messages = persisted
            .messages
            .iter()
            .filter(|m| m.archive_reference.is_some())
            .map(|m| (&m.id, m))
            .collect::<std::collections::HashMap<_, _>>();
        for message in &mut session.messages {
            if let Some(replacement) = messages.get(&message.id) {
                *message = (*replacement).clone()
            }
        }
        let tasks = unpack_mappings(persisted, "task_runs")?;
        for task in &mut session.task_runs {
            if let Some(replacement) = tasks
                .iter()
                .rev()
                .find(|r| r.metadata().get("id") == task.metadata().get("id"))
            {
                *task = replacement.clone()
            }
        }
        let count = snapshot
            .metadata
            .get("subagent_runs")
            .and_then(Value::as_array)
            .map_or(0, Vec::len)
            .min(session.subagent_runs.len());
        let runs: Vec<JsonMap> = serde_json::from_value(
            persisted
                .metadata
                .get("subagent_runs")
                .cloned()
                .unwrap_or_else(|| json!([])),
        )
        .map_err(|e| e.to_string())?;
        let n = runs.len();
        session.subagent_runs.splice(..count, runs);
        let mut buffers = archived_buffers(persisted);
        for ((i, j), record) in &session.archived_buffers {
            if *i >= count {
                buffers.insert((i - count + n, *j), record.clone());
            }
        }
        session.archived_buffers = buffers;
        if snapshot
            .metadata
            .get("journal_position")
            .and_then(Value::as_i64)
            == Some(session.journal_position())
            && !self
                .state
                .lock()
                .borrow()
                .pending
                .contains_key(&session.identity)
        {
            let activity = unpack_mappings(persisted, "subagent_activity")?;
            for worker in &mut session.subagent_activity {
                if let Some(replacement) = activity.iter().rev().find(|w| {
                    let data = w.metadata();
                    data.get("finished") == Some(&Value::Bool(true))
                        && ["run_id", "index"]
                            .iter()
                            .all(|k| data.get(*k) == worker.metadata().get(*k))
                }) {
                    *worker = replacement.clone()
                }
            }
        }
        Ok(())
    }
    pub fn save(&self, session: &mut Session) -> Result<(), String> {
        let state = self.state.lock();
        self._commit_events(session, vec![])?;
        if state.borrow().compression_saves.contains(&session.identity) {
            return Ok(());
        }
        let snapshot = snapshot_session(session)?;
        session.notes_dirty.store(false, Ordering::Release);
        let persisted = self
            .repository
            .save(&snapshot)
            .inspect_err(|_| session.notes_dirty.store(true, Ordering::Release))?;
        self._apply_saved_snapshot(session, &snapshot, persisted.as_ref())
    }
    /// Validate and write an independent compression snapshot before making it visible.
    pub async fn save_compression<F>(&self, session: SharedSession, apply: F) -> Result<(), String>
    where
        F: FnOnce(&mut Session) -> Result<(), String> + Send + 'static,
    {
        let (snapshot, _guard) = {
            let session = session.lock();
            let state = self.state.lock();
            self._commit_events(&session, vec![])?;
            let snapshot = snapshot_session(&session)?;
            state
                .borrow_mut()
                .compression_saves
                .insert(session.identity);
            (
                snapshot,
                CompressionGuard(self.state.clone(), session.identity),
            )
        };
        let service = self.clone();
        let (snapshot, compressed, persisted) = tokio::task::spawn_blocking(move || {
            let mut compressed =
                restore_session(&snapshot, service.pricing, service.token_counter)?;
            apply(&mut compressed)?;
            let saved =
                snapshot_session(&compressed).and_then(|current| service.repository.save(&current));
            let persisted = match saved {
                Ok(value) => value,
                Err(error) => {
                    if let Err(rollback) = service.repository.save(&snapshot) {
                        log::error!("Compression rollback failed: {rollback}");
                    }
                    return Err(error);
                }
            };
            Ok::<_, String>((snapshot, compressed, persisted))
        })
        .await
        .map_err(|e| e.to_string())??;
        let mut s = session.lock();
        let _state = self.state.lock();
        self._apply_saved_snapshot(&mut s, &snapshot, persisted.as_ref())?;
        s.compressions = compressed.compressions;
        s.compression_error = compressed.compression_error;
        *s._cost_cache.get_mut() = None;
        s.last_provider_input = compressed.last_provider_input;
        s.updated_at = s.updated_at.max(compressed.updated_at);
        if snapshot
            .metadata
            .get("journal_position")
            .and_then(Value::as_i64)
            == Some(s.journal_position())
        {
            s.notes_dirty.store(false, Ordering::Release);
        }
        Ok(())
    }
    pub async fn save_subagent_run(
        &self,
        session: SharedSession,
        run_id: &str,
    ) -> Result<Vec<ArchiveReference>, String> {
        let (id, completion) = {
            let mut s = session.lock();
            let _state = self.state.lock();
            self._commit_events(&s, vec![])?;
            let completion = s
                .pending_subagent_runs
                .shift_remove(run_id)
                .ok_or_else(|| format!("missing pending subagent run: {run_id}"))?;
            (s.id.clone(), completion)
        };
        let repo = self.repository.clone();
        let run_id = run_id.to_owned();
        let archive =
            tokio::task::spawn_blocking(move || repo.append_subagent_run(&id, &run_id, completion))
                .await
                .map_err(|e| e.to_string())??;
        let mut session = session.lock();
        let _state = self.state.lock();
        let n = session.subagent_runs.len();
        session.apply_subagent_archive(archive.task, archive.terminal)?;
        if session.subagent_runs.len() > n {
            for (index, mapping) in archive.terminal_buffers {
                session.archived_buffers.insert((n, index), mapping);
            }
        }
        Ok(archive.telegram)
    }
    pub fn archive_payloads(
        &self,
        session_id: &str,
        payloads: Vec<JsonMap>,
    ) -> Result<Vec<ArchiveReference>, String> {
        Ok(self
            .repository
            .archive_payloads(session_id, payloads)?
            .into_iter()
            .map(|key| {
                let repo = self.repository.clone();
                ArchiveReference::new(
                    session_id.into(),
                    key,
                    Arc::new(move |id, key| repo.read_payload(id, key)),
                )
            })
            .collect())
    }
    pub fn rename(&self, session: &mut Session, user_text: &str) -> Result<(), String> {
        let _state = self.state.lock();
        self._commit_events(session, vec![])?;
        session.id = self.repository.rename(&session.id, user_text)?;
        Ok(())
    }
    pub fn delete(&self, session_id: &str) -> Result<(), String> {
        let state = self.state.lock();
        self.repository.delete(session_id)?;
        state.borrow_mut().pending.retain(|_, p| p.id != session_id);
        Ok(())
    }
    pub fn location(&self, session: &Session, create: bool) -> Result<PathBuf, String> {
        self.repository.location(&session.id, create)
    }
    pub fn list_sessions(&self, limit: i64, fast: bool) -> Result<Vec<JsonMap>, String> {
        self._flush_subagent_events()?;
        self.repository.list_sessions(limit, fast)
    }
    /// Catalog of persisted summaries without committing pending subagent
    /// events. A passive terminal view doesn't own the active writer.
    pub(crate) fn saved_session_summaries(&self) -> Result<Vec<JsonMap>, String> {
        self.repository.list_sessions(0, true)
    }
    pub fn get_statistics(&self, days: Option<i64>) -> Result<JsonMap, String> {
        self._flush_subagent_events()?;
        self.repository.get_statistics(days)
    }
}
