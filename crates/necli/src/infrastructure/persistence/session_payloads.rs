//! Immutable, content-addressed session payloads. References own a reader,
//! not the deserialized payload, so old messages do not accumulate in memory.
use super::{
    super::configuration::paths::direct_child_path,
    atomic::{atomic_write_json, sync_directory},
};
use crate::core::{
    json_parser::loads_file_text,
    model_mapper::{json_dumps, string_repr},
    models::{
        archive::{ArchiveReference, ArchivedMapping},
        primitives::JsonMap,
        session::{ArchivedMessage, Message},
    },
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    fs::{self, File},
    path::{Path, PathBuf},
    sync::Arc,
};
use tempfile::NamedTempFile;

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
pub struct SessionPayloads {
    pub root: PathBuf,
    pending_directories: Option<BTreeSet<PathBuf>>,
    observer: Option<SessionObserver>,
}

impl SessionPayloads {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self::with_observer(root, None)
    }

    pub fn with_observer(root: impl Into<PathBuf>, observer: Option<SessionObserver>) -> Self {
        Self {
            root: root.into(),
            pending_directories: None,
            observer,
        }
    }

    fn observe(&self, action: SessionIo<'_>) -> Result<(), String> {
        self.observer
            .as_ref()
            .map_or(Ok(()), |observer| observer(action))
    }

    fn sync(&self, directory: &Path) -> Result<(), String> {
        self.observe(SessionIo::SyncDirectory(directory))?;
        sync_directory(directory).map_err(err)
    }

    pub fn batch<T>(
        &mut self,
        operation: impl FnOnce(&mut Self) -> Result<T, String>,
    ) -> Result<T, String> {
        // A separate batch view is dropped on every exit path, even if a
        // caller unwinds before the final sync.
        let mut batch = Self {
            root: self.root.clone(),
            pending_directories: Some(BTreeSet::new()),
            observer: self.observer.clone(),
        };
        let result = operation(&mut batch)?;
        for dir in batch.pending_directories.take().unwrap_or_default() {
            batch.sync(&dir)?;
            batch.sync(dir.parent().unwrap_or(&dir))?;
        }
        Ok(result)
    }

    fn _sync_payload_directory(&mut self, dir: &Path) -> Result<(), String> {
        if let Some(pending) = &mut self.pending_directories {
            pending.insert(dir.to_path_buf());
        } else {
            self.sync(dir)?;
            self.sync(dir.parent().unwrap_or(dir))?;
        }
        Ok(())
    }

    pub fn path(&self, session_id: &str, key: &str) -> Result<PathBuf, String> {
        let dir = direct_child_path(&self.root, session_id)
            .ok_or_else(|| format!("Invalid session id: {}", string_repr(session_id)))?;
        let payloads = direct_child_path(&dir, "payloads").ok_or("Invalid payload directory")?;
        direct_child_path(&payloads, key)
            .ok_or_else(|| format!("Invalid payload key: {}", string_repr(key)))
    }

    pub fn read(&self, session_id: &str, key: &str) -> Result<JsonMap, String> {
        let path = self.path(session_id, key)?;
        self.observe(SessionIo::ReadPayload { key })?;
        match loads_file_text(&fs::read_to_string(path).map_err(err)?)? {
            Value::Object(data) => Ok(data),
            _ => Err("expected a JSON object".into()),
        }
    }

    pub fn write(&mut self, session_id: &str, payload: &JsonMap) -> Result<String, String> {
        let serialized = json_dumps(&Value::Object(payload.clone()), true);
        let key = format!("{:x}.json", Sha256::digest(serialized.as_bytes()));
        let path = self.path(session_id, &key)?;
        if !path.exists() {
            self.observe(SessionIo::WritePayload)?;
            atomic_write_json(&path, payload).map_err(err)?;
        }
        self._sync_payload_directory(path.parent().unwrap())?;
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
        let source = self.path(&reference.session_id, &reference.key)?;
        let target = self.path(session_id, &reference.key)?;
        let parent = target.parent().unwrap();
        fs::create_dir_all(parent).map_err(err)?;
        if !target.exists() {
            self.observe(SessionIo::WritePayload)?;
            // Match the owner-only permissions of the original atomic write.
            // Keep the temporary private and self-cleaning on every error path.
            let mut source = File::open(source).map_err(err)?;
            let mut temporary = NamedTempFile::new_in(parent).map_err(err)?;
            std::io::copy(&mut source, &mut temporary).map_err(err)?;
            temporary.as_file().sync_all().map_err(err)?;
            if let Err(failure) = temporary.persist_noclobber(&target) {
                // A concurrent branch may have published the same immutable key.
                if failure.error.kind() != std::io::ErrorKind::AlreadyExists
                    || !fs::symlink_metadata(&target).is_ok_and(|info| info.is_file())
                {
                    return Err(err(failure.error));
                }
            }
        }
        self._sync_payload_directory(parent)?;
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
                                "archive_payload" | "content" | "archived_result_ids"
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
        fs::remove_dir_all(d.path().join("session")).map_err(err)?;
        assert_eq!(storage.read("branch", &key)?, *data.as_object().unwrap());
        assert!(r.load().is_err());
        assert!(storage.path("..", "k").is_err());
        assert!(storage.path("ok", "../k").is_err());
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
        fs::remove_dir_all(d.path().join("s")).map_err(err)?;
        assert!(archived.content().is_err());
        Ok(())
    }
}
