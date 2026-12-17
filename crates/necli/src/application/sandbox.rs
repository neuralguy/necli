use super::workspace_context::expand_user;
use crate::core::ports::settings::SettingsPort;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Component, Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SandboxMode {
    All,
    Workspace,
    Custom,
}

impl SandboxMode {
    pub const ALL: Self = Self::All;
    pub const WORKSPACE: Self = Self::Workspace;
    pub const CUSTOM: Self = Self::Custom;
    pub fn value(self) -> &'static str {
        match self {
            Self::All => "all",
            Self::Workspace => "workspace",
            Self::Custom => "custom",
        }
    }
}

pub fn parse_sandbox_directories(text: &str, workspace: &Path) -> Result<Vec<PathBuf>, String> {
    let mut directories = vec![];
    for raw in text.split(';').map(str::trim).filter(|s| !s.is_empty()) {
        let directory = workspace
            .join(expand_user(raw))
            .canonicalize()
            .map_err(|e| e.to_string())?;
        if !directory.is_dir() {
            return Err(directory.display().to_string());
        }
        if !directories.contains(&directory) {
            directories.push(directory);
        }
    }
    if directories.is_empty() {
        return Err("No directories specified".into());
    }
    Ok(directories)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SandboxSettings {
    pub mode: SandboxMode,
    pub directories: Vec<PathBuf>,
}

impl SandboxSettings {
    pub fn load(settings: &dyn SettingsPort) -> Result<Self, String> {
        Self::from_value(&settings.get("sandbox", Value::Null))
    }
    fn from_value(saved: &Value) -> Result<Self, String> {
        if saved.is_null() {
            return Ok(Self {
                mode: SandboxMode::All,
                directories: vec![],
            });
        }
        let saved = saved.as_object().ok_or("Invalid sandbox settings")?;
        let mode = match saved.get("mode").and_then(Value::as_str) {
            Some("all") => SandboxMode::All,
            Some("workspace") => SandboxMode::Workspace,
            Some("custom") => SandboxMode::Custom,
            Some(s) => return Err(format!("'{s}' is not a valid SandboxMode")),
            None => return Err("None is not a valid SandboxMode".into()),
        };
        const INVALID: &str = "Invalid sandbox directory list";
        let mut directories = vec![];
        if let Some(values) = saved.get("directories") {
            for value in values.as_array().ok_or(INVALID)? {
                let directory = PathBuf::from(value.as_str().ok_or(INVALID)?);
                if !directory.is_absolute()
                    || directory.components().any(|c| c == Component::ParentDir)
                {
                    return Err(INVALID.into());
                }
                directories.push(directory);
            }
        }
        if mode == SandboxMode::Custom && directories.is_empty() {
            return Err(INVALID.into());
        }
        Ok(Self { mode, directories })
    }

    pub fn save(&self, settings: &dyn SettingsPort) -> Result<(), String> {
        settings.set_value(
            "sandbox",
            json!({"mode": self.mode.value(), "directories": self.directories}),
        )
    }

    pub fn roots(&self, workspace: &Path) -> Result<Option<Vec<PathBuf>>, String> {
        match self.mode {
            SandboxMode::All => Ok(None),
            SandboxMode::Workspace => Ok(Some(vec![workspace
                .canonicalize()
                .map_err(|e| e.to_string())?])),
            SandboxMode::Custom => Ok(Some(
                self.directories
                    .iter()
                    .filter(|p| p.is_dir() && p.canonicalize().as_ref().is_ok_and(|r| r == *p))
                    .cloned()
                    .collect(),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn malformed_settings_never_grant_access() {
        for v in [
            json!({"mode":"custom"}),
            json!({"mode":"other"}),
            json!({"mode":"custom","directories":["/a/../b"]}),
            json!({"mode":"workspace","directories":["relative"]}),
            json!([]),
        ] {
            assert!(SandboxSettings::from_value(&v).is_err());
        }
        let temp = tempfile::tempdir().unwrap();
        assert_eq!(
            parse_sandbox_directories(" ; .; .; ", temp.path()).unwrap(),
            [temp.path().canonicalize().unwrap()]
        );
    }
}
