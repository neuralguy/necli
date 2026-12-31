//! Immutable, content-addressed session payloads. References own a reader,
//! not the deserialized payload, so old messages do not accumulate in memory.
use super::{super::configuration::paths::direct_child_path, session_db as db};
use crate::core::{
    json_parser::loads_file_text,
    model_mapper::{json_dumps, string_repr},
    models::{
        archive::{ArchiveReference, ArchivedMapping},
        primitives::JsonMap,
        session::{ArchivedMessage, Message},
    },
};
use rusqlite::params;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
    sync::Arc,
};

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

pub use crate::core::models::archive::PayloadMapping;

/// Operational seam for repository-owned fault injection and lazy-I/O checks.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SessionIo<'a> {
    ReadPayload { key: &'a str },
    ReadManifest(&'a Path),
    WritePayload,
    SyncDirectory(&'a Path),
    PublishManifest,
    PublishSummary,
    CompactJournal,
    AppendEvents,
    SyncJournal(&'a Path),
    ReadJournalPrefix,
    SaveSnapshot { compressions: usize },
    ArchivePayloadBatch { render_summary: bool },
    SubagentAppendComplete,
}
pub type SessionObserver = Arc<dyn for<'a> Fn(SessionIo<'a>) -> Result<(), String> + Send + Sync>;
enum PayloadSource {
    New { bytes: Vec<u8>, size: usize },
    Existing(String),
}
struct PendingPayload {
    session: String,
    key: String,
    source: PayloadSource,
}
pub struct SessionPayloads {
    pub root: PathBuf,
    pending: Option<Vec<PendingPayload>>,
    observer: Option<SessionObserver>,
}

impl SessionPayloads {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self::with_observer(root, None)
    }

    pub fn with_observer(root: impl Into<PathBuf>, observer: Option<SessionObserver>) -> Self {
        Self {
            root: root.into(),
            pending: None,
            observer,
        }
    }

    fn observe(&self, action: SessionIo<'_>) -> Result<(), String> {
        self.observer
            .as_ref()
            .map_or(Ok(()), |observer| observer(action))
    }

    fn store(&mut self, id: &str, key: &str, source: PayloadSource) -> Result<(), String> {
        if let Some(pending) = &mut self.pending {
            pending.push(PendingPayload {
                session: id.into(),
                key: key.into(),
                source,
            });
            return Ok(());
        }
        self.batch(|batch| batch.store(id, key, source))
    }

    pub fn batch<T>(
        &mut self,
        operation: impl FnOnce(&mut Self) -> Result<T, String>,
    ) -> Result<T, String> {
        let mut batch = Self {
            root: self.root.clone(),
            pending: Some(Vec::new()),
            observer: self.observer.clone(),
        };
        let result = operation(&mut batch)?;
        let pending = batch.pending.unwrap_or_default();
        if pending.is_empty() {
            return Ok(result);
        }
        let mut conn = db::open(&self.root)?;
        let tx = conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(err)?;
        for PendingPayload {
            session,
            key,
            source,
        } in pending
        {
            match source {
                PayloadSource::New { bytes, size } => {
                    tx.prepare_cached("INSERT OR IGNORE INTO payloads VALUES(?,?,?)")
                        .map_err(err)?
                        .execute(params![key, bytes, size])
                        .map_err(err)?;
                }
                PayloadSource::Existing(owner) => {
                    tx.prepare_cached("SELECT 1 FROM refs WHERE session=? AND key=?")
                        .map_err(err)?
                        .query_row(params![owner, key], |_| Ok(()))
                        .map_err(err)?;
                }
            }
            tx.prepare_cached("INSERT OR IGNORE INTO refs VALUES(?,?)")
                .map_err(err)?
                .execute(params![session, key])
                .map_err(err)?;
        }
        self.observe(SessionIo::SyncDirectory(&self.root))?;
        tx.commit().map_err(err)?;
        Ok(result)
    }

    pub fn path(&self, session_id: &str, key: &str) -> Result<PathBuf, String> {
        let dir = direct_child_path(&self.root, session_id)
            .ok_or_else(|| format!("Invalid session id: {}", string_repr(session_id)))?;
        let payloads = direct_child_path(&dir, "payloads").ok_or("Invalid payload directory")?;
        direct_child_path(&payloads, key)
            .ok_or_else(|| format!("Invalid payload key: {}", string_repr(key)))
    }

    pub fn read(&self, session_id: &str, key: &str) -> Result<JsonMap, String> {
        self.path(session_id, key)?;
        self.observe(SessionIo::ReadPayload { key })?;
        let bytes: Vec<u8> = db::open(&self.root)?
            .query_row(
                "SELECT body FROM refs JOIN payloads USING(key) WHERE session=? AND key=?",
                params![session_id, key],
                |r| r.get(0),
            )
            .map_err(err)?;
        match loads_file_text(&String::from_utf8(db::unpack(&bytes).map_err(err)?).map_err(err)?)? {
            Value::Object(data) => Ok(data),
            _ => Err("expected a JSON object".into()),
        }
    }

    pub fn write(&mut self, session_id: &str, payload: &JsonMap) -> Result<String, String> {
        let serialized = json_dumps(&Value::Object(payload.clone()), true);
        let key = format!("{:x}.json", Sha256::digest(serialized.as_bytes()));
        self.path(session_id, &key)?;
        self.observe(SessionIo::WritePayload)?;
        self.store(
            session_id,
            &key,
            PayloadSource::New {
                bytes: db::pack(serialized.as_bytes()).map_err(err)?,
                size: serialized.len(),
            },
        )?;
        Ok(key)
    }

    pub fn reference(&self, session_id: &str, key: &str) -> ArchiveReference {
        let reader = Self::with_observer(self.root.clone(), self.observer.clone());
        ArchiveReference::new(
            session_id.into(),
            key.into(),
            Arc::new(move |session_id, key| reader.read(session_id, key)),
        )
    }

    pub fn adopt(
        &mut self,
        session_id: &str,
        reference: &ArchiveReference,
    ) -> Result<String, String> {
        if reference.session_id == session_id {
            return Ok(reference.key.clone());
        }
        self.path(&reference.session_id, &reference.key)?;
        self.path(session_id, &reference.key)?;
        self.observe(SessionIo::WritePayload)?;
        self.store(
            session_id,
            &reference.key,
            PayloadSource::Existing(reference.session_id.clone()),
        )?;
        Ok(reference.key.clone())
    }

    pub fn encode_message(
        &mut self,
        session_id: &str,
        message: &Message,
        archive: bool,
    ) -> Result<JsonMap, String> {
        let (mut metadata, key) = if let Some(reference) = &message.archive_reference {
            (
                message.archive_metadata(),
                self.adopt(session_id, reference)?,
            )
        } else {
            let mut payload = message.try_to_dict()?;
            if !archive {
                return Ok(payload);
            }
            let key = self.write(session_id, &payload)?;
            let result_ids: Vec<Value> = payload
                .get("tool_results")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(|r| {
                    r.get("source_call_id")
                        .or_else(|| r.pointer("/execution_record/call/id"))
                        .cloned()
                        .unwrap_or_default()
                })
                .collect();
            payload.retain(|name, _| {
                !matches!(
                    name.as_str(),
                    "content" | "reasoning" | "attachments" | "tool_calls" | "tool_results"
                )
            });
            payload.insert("archived_result_ids".into(), Value::Array(result_ids));
            if message.role == "tool_call" {
                payload.insert(
                    "archived_tool_call_count".into(),
                    json!(message.tool_calls.len()),
                );
            }
            (payload, key)
        };
        metadata.insert("content".into(), json!(""));
        metadata.insert("archive_payload".into(), Value::String(key));
        Ok(metadata)
    }

    pub fn decode_message(&self, session_id: &str, data: &JsonMap) -> Result<Message, String> {
        let Some(key) = data.get("archive_payload") else {
            return Message::from_dict(data);
        };
        let mut metadata = data.clone();
        metadata.shift_remove("content");
        metadata.shift_remove("archive_payload");
        let reference = self.reference(session_id, key.as_str().ok_or("Invalid payload key")?);
        Ok(ArchivedMessage::new(metadata, reference)?.into())
    }

    pub fn encode_mapping(
        &mut self,
        session_id: &str,
        data: &PayloadMapping,
        fields: &[&str],
    ) -> Result<JsonMap, String> {
        let (mut metadata, key) = match data {
            PayloadMapping::Archived(mapping) => (
                mapping.metadata.clone(),
                self.adopt(session_id, &mapping.reference)?,
            ),
            PayloadMapping::Resident(payload) => {
                let key = self.write(session_id, payload)?;
                let mut metadata = payload.clone();
                metadata.retain(|name, _| !fields.contains(&name.as_str()));
                (metadata, key)
            }
        };
        metadata.insert("archive_payload".into(), Value::String(key));
        Ok(metadata)
    }

    pub fn materialize(&self, session_id: &str, value: &Value) -> Result<Value, String> {
        self.materialize_at(session_id, value, &mut BTreeSet::new())
    }

    fn materialize_at(
        &self,
        session_id: &str,
        value: &Value,
        active: &mut BTreeSet<String>,
    ) -> Result<Value, String> {
        match value {
            Value::Array(items) => Ok(Value::Array(
                items
                    .iter()
                    .map(|item| self.materialize_at(session_id, item, active))
                    .collect::<Result<_, _>>()?,
            )),
            Value::Object(data) if data.contains_key("archive_payload") => {
                let key = data["archive_payload"]
                    .as_str()
                    .ok_or("Invalid payload key")?;
                if !active.insert(key.into()) {
                    return Err(format!("Circular archive payload: {key}"));
                }
                let mut payload = self.read(session_id, key)?;
                payload.extend(
                    data.iter()
                        .filter(|(k, _)| {
                            !matches!(
                                k.as_str(),
                                "archive_payload"
                                    | "content"
                                    | "archived_result_ids"
                                    | "archived_tool_call_count"
                            )
                        })
                        .map(|(k, v)| (k.clone(), v.clone())),
                );
                let result = self.materialize_at(session_id, &Value::Object(payload), active);
                active.remove(key);
                result
            }
            Value::Object(data) => {
                let mut result = JsonMap::new();
                for (key, item) in data {
                    result.insert(key.clone(), self.materialize_at(session_id, item, active)?);
                }
                Ok(Value::Object(result))
            }
            other => Ok(other.clone()),
        }
    }

    pub fn decode_mapping(
        &self,
        session_id: &str,
        data: &JsonMap,
    ) -> Result<PayloadMapping, String> {
        let Some(key) = data.get("archive_payload") else {
            return Ok(data.clone().into());
        };
        let mut metadata = data.clone();
        metadata.shift_remove("archive_payload");
        let reference = self.reference(session_id, key.as_str().ok_or("Invalid payload key")?);
        Ok(ArchivedMapping::new(metadata, reference).into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_payload_hash_and_branch_adoption() -> Result<(), String> {
        let d = tempfile::tempdir().map_err(err)?;
        let mut storage = SessionPayloads::new(d.path());
        let data = json!({"z":1,"a":"Привет","x":[3,true,null]});
        let key = storage.batch(|p| p.write("session", data.as_object().unwrap()))?;
        assert_eq!(
            key,
            "5602403f4ddf468f109c73c0898439dbc229238ca2a106f2a528a661d7577784.json"
        );
        let r = storage.reference("session", &key);
        assert_eq!(storage.adopt("branch", &r)?, key);
        let conn = db::open(d.path())?;
        assert_eq!(
            conn.query_row("SELECT count(*) FROM payloads", [], |r| r.get::<_, i64>(0))
                .map_err(err)?,
            1
        );
        db::remove(&conn, "session").map_err(err)?;
        assert_eq!(storage.read("branch", &key)?, *data.as_object().unwrap());
        assert!(r.load().is_err());
        assert!(storage.path("..", "k").is_err());
        assert!(storage.path("ok", "../k").is_err());
        Ok(())
    }
    #[test]
    fn archived_call_count_survives_resave_and_legacy_load() -> Result<(), String> {
        let d = tempfile::tempdir().map_err(err)?;
        let mut storage = SessionPayloads::new(d.path());
        let mut m = Message::new("tool_call", "");
        m.tool_calls = vec![JsonMap::new(), JsonMap::new()];
        let mut metadata = storage.encode_message("s", &m, true)?;
        let archived = storage.decode_message("s", &metadata)?;
        assert_eq!(archived.tool_call_count()?, 2);
        let saved = storage.encode_message("s", &archived, true)?;
        assert_eq!(saved["archived_tool_call_count"], 2);
        let materialized = storage.materialize("s", &Value::Object(saved))?;
        assert_eq!(materialized.get("archived_tool_call_count"), None);
        assert_eq!(Message::from_dict(materialized.as_object().unwrap())?, m);
        metadata.remove("archived_tool_call_count");
        let legacy = storage.decode_message("s", &metadata)?;
        assert_eq!(legacy.tool_call_count()?, 2);
        Ok(())
    }
    #[test]
    fn lazy_archive_and_navigation_fields_round_trip() -> Result<(), String> {
        let d = tempfile::tempdir().map_err(err)?;
        let mut storage = SessionPayloads::new(d.path());
        let mut m = Message::new("tool_result", "payload");
        m.tool_results = vec![json!({"execution_record":{"call":{"id":"call"}}})
            .as_object()
            .unwrap()
            .clone()];
        let metadata = storage.encode_message("s", &m, true)?;
        assert_eq!(metadata["content"], "");
        assert_eq!(metadata["archived_result_ids"], json!(["call"]));
        let archived = storage.decode_message("s", &metadata)?;
        assert_eq!(archived.content()?, "payload");
        let payload = PayloadMapping::Resident(
            json!({"keep":1,"omit":"detail"})
                .as_object()
                .unwrap()
                .clone(),
        );
        let mut mapping = storage.encode_mapping("s", &payload, &["omit"])?;
        assert!(!mapping.contains_key("omit"));
        mapping.insert("keep".into(), json!(2));
        let lazy = storage.decode_mapping("s", &mapping)?;
        assert_eq!(lazy.materialize()?["omit"], "detail");
        assert_eq!(
            storage.materialize("s", &json!([mapping]))?,
            json!([{"keep":2,"omit":"detail"}])
        );
        db::remove(&db::open(d.path())?, "s").map_err(err)?;
        assert!(archived.content().is_err());
        Ok(())
    }
}
