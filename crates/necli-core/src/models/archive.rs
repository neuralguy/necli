use super::primitives::{JsonMap, JsonValue};
use std::sync::Arc;

pub type ArchiveReader = Arc<dyn Fn(&str, &str) -> Result<JsonMap, String> + Send + Sync>;

/// A clone shares an immutable address and its original repository reader.
#[derive(Clone)]
pub struct ArchiveReference {
    pub session_id: String,
    pub key: String,
    pub read: ArchiveReader,
}
impl ArchiveReference {
    pub fn new(session_id: String, key: String, read: ArchiveReader) -> Self {
        Self {
            session_id,
            key,
            read,
        }
    }
    pub fn load(&self) -> Result<JsonMap, String> {
        (self.read)(&self.session_id, &self.key)
    }
}
impl std::fmt::Debug for ArchiveReference {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ArchiveReference")
            .field("session_id", &self.session_id)
            .field("key", &self.key)
            .finish_non_exhaustive()
    }
}
impl PartialEq for ArchiveReference {
    fn eq(&self, other: &Self) -> bool {
        self.session_id == other.session_id
            && self.key == other.key
            && Arc::ptr_eq(&self.read, &other.read)
    }
}

/// Only the compact navigation metadata is resident. Access to missing fields
/// rereads the isolated payload; neither reads nor cloning populate a cache.
#[derive(Clone, Debug, PartialEq)]
pub struct ArchivedMapping {
    pub metadata: JsonMap,
    pub reference: ArchiveReference,
}
impl ArchivedMapping {
    pub fn new(metadata: JsonMap, reference: ArchiveReference) -> Self {
        Self {
            metadata,
            reference,
        }
    }
    pub fn is_truthy(&self) -> bool {
        true
    }
    pub fn contains_key(&self, key: &str) -> bool {
        self.metadata.contains_key(key)
    }
    pub fn get_item(&self, key: &str) -> Result<JsonValue, String> {
        self.lookup(key)?
            .ok_or_else(|| crate::model_mapper::string_repr(key))
    }
    pub fn lookup(&self, key: &str) -> Result<Option<JsonValue>, String> {
        if let Some(value) = self.metadata.get(key) {
            return Ok(Some(value.clone()));
        }
        Ok(self.reference.load()?.remove(key))
    }
    pub fn get(&self, key: &str, default: JsonValue) -> Result<JsonValue, String> {
        Ok(self.lookup(key)?.unwrap_or(default))
    }
    pub fn materialize(&self) -> Result<JsonMap, String> {
        let mut payload = self.reference.load()?;
        payload.extend(self.metadata.clone());
        Ok(payload)
    }
}

/// Preserve lazy metadata and immutable payloads across the session boundary.
#[derive(Clone, Debug, PartialEq)]
pub enum PayloadMapping {
    Resident(JsonMap),
    Archived(ArchivedMapping),
}
impl PayloadMapping {
    pub fn metadata(&self) -> &JsonMap {
        match self {
            Self::Resident(data) => data,
            Self::Archived(data) => &data.metadata,
        }
    }
    pub fn materialize(&self) -> Result<JsonMap, String> {
        match self {
            Self::Resident(data) => Ok(data.clone()),
            Self::Archived(data) => data.materialize(),
        }
    }
    pub fn into_archive(self) -> Result<ArchivedMapping, String> {
        match self {
            Self::Archived(m) => Ok(m),
            Self::Resident(_) => Err("Expected archived mapping".into()),
        }
    }
}
impl From<JsonMap> for PayloadMapping {
    fn from(data: JsonMap) -> Self {
        Self::Resident(data)
    }
}
impl From<ArchivedMapping> for PayloadMapping {
    fn from(data: ArchivedMapping) -> Self {
        Self::Archived(data)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::sync::atomic::{AtomicUsize, Ordering};
    #[test]
    fn never_retains_payload_and_metadata_wins() {
        let reads = Arc::new(AtomicUsize::new(0));
        let counter = reads.clone();
        let addr = ArchiveReference::new(
            "s".into(),
            "k".into(),
            Arc::new(move |s, k| {
                assert_eq!((s, k), ("s", "k"));
                counter.fetch_add(1, Ordering::SeqCst);
                Ok(json!({"id":"old","detail":20}).as_object().unwrap().clone())
            }),
        );
        let a = ArchivedMapping::new(JsonMap::new(), addr);
        assert!(a.is_truthy());
        let mut b = a.clone();
        b.metadata.insert("id".into(), "latest".into());
        assert_eq!(b.get_item("id").unwrap(), "latest");
        assert!(!a.contains_key("id"));
        assert_eq!(reads.load(Ordering::SeqCst), 0);
        assert_eq!(b.get_item("detail").unwrap(), 20);
        assert_eq!(b.get_item("detail").unwrap(), 20);
        assert_eq!(b.materialize().unwrap()["id"], "latest");
        assert_eq!(reads.load(Ordering::SeqCst), 3);
    }
}
