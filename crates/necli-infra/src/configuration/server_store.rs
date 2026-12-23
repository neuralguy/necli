//! Shared JSON storage for MCP and LSP configuration. Failure belongs to the
//! current read, not a process-wide flag that a different reader can reset.
use super::super::persistence::atomic::{atomic_write_json, lock_file};
use crate::core::models::primitives::JsonMap;
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{fs, io, path::PathBuf};

#[derive(Default, Deserialize, Serialize)]
pub(super) struct ServerSettings {
    #[serde(default)]
    pub servers: Vec<JsonMap>,
    // Unknown top-level and per-server fields must survive changes in older
    // versions of the application too.
    #[serde(flatten)]
    pub extra: JsonMap,
}

pub(super) struct ServerStore {
    path: PathBuf,
    defaults: fn() -> ServerSettings,
    writer: Mutex<()>,
}

impl ServerStore {
    pub fn new(path: PathBuf, defaults: fn() -> ServerSettings) -> Self {
        Self {
            path,
            defaults,
            writer: Mutex::new(()),
        }
    }

    fn read(&self) -> io::Result<ServerSettings> {
        match fs::read(&self.path) {
            Ok(data) => serde_json::from_slice(&data).map_err(|error| {
                // Serde errors can include the offending input. Configuration
                // values may be private, so keep only the file and location.
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!(
                        "Invalid server configuration in {} at line {}, column {}",
                        self.path.display(),
                        error.line(),
                        error.column()
                    ),
                )
            }),
            Err(e) if e.kind() == io::ErrorKind::NotFound && !self.path.is_symlink() => {
                Ok((self.defaults)())
            }
            Err(e) => Err(e),
        }
    }

    pub fn snapshot(&self) -> ServerSettings {
        self.read().unwrap_or_else(|error| {
            log::warn!(
                "Could not load {}: {error}. Changes require a valid file",
                self.path.display()
            );
            (self.defaults)()
        })
    }

    pub fn edit(&self, edit: impl FnOnce(&mut ServerSettings) -> bool) -> io::Result<bool> {
        let _writer = self.writer.lock();
        let _file = lock_file(self.path.with_extension("lock"))?;
        let mut settings = self.read()?;
        if !edit(&mut settings) {
            return Ok(false);
        }
        atomic_write_json(&self.path, &settings)?;
        Ok(true)
    }

    pub fn remove(&self, id: &str) -> io::Result<bool> {
        self.edit(|settings| {
            let count = settings.servers.len();
            settings
                .servers
                .retain(|row| row.get("id").and_then(Value::as_str) != Some(id));
            count != settings.servers.len()
        })
    }

    pub fn set_enabled(&self, id: &str, enabled: bool) -> io::Result<bool> {
        self.edit(|settings| {
            let Some(row) = settings
                .servers
                .iter_mut()
                .find(|row| row.get("id").and_then(Value::as_str) == Some(id))
            else {
                return false;
            };
            row.insert("enabled".into(), Value::Bool(enabled));
            true
        })
    }
}
