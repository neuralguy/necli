use super::super::{
    configuration::{
        frontmatter::parse_frontmatter,
        paths::{resource_path, safe_child_path, BASE_DIR},
    },
    persistence::{atomic::atomic_write_text, settings_store::resolve_non_strict},
};
use crate::core::{
    model_mapper::string_repr, models::workspace::AgentPreset,
    ports::workspace::AgentPresetRepository,
};
use serde_json::json;
use std::{
    fs,
    path::{Path, PathBuf},
};

const SYSTEM: [&str; 4] = ["scout", "implement", "verify", "merge"];
const BASE: [&str; 3] = ["scout", "implement", "verify"];

fn text(path: &Path) -> Result<String, String> {
    Ok(fs::read_to_string(path)
        .map_err(|e| e.to_string())?
        .replace("\r\n", "\n")
        .replace('\r', "\n"))
}

fn normalize(s: &str) -> String {
    s.replace("\r\n", "\n")
        .split([
            '\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ])
        .collect::<Vec<_>>()
        .join(" ")
        .trim()
        .to_owned()
}

pub struct FilesystemAgentPresetRepository {
    pub directory: PathBuf,
}
impl Default for FilesystemAgentPresetRepository {
    fn default() -> Self {
        Self::new(None)
    }
}
impl FilesystemAgentPresetRepository {
    pub fn new(directory: Option<PathBuf>) -> Self {
        Self {
            directory: directory.unwrap_or_else(|| BASE_DIR.join("agents")),
        }
    }
    fn _load_info(&self, preset_dir: &Path) -> Result<Option<AgentPreset>, String> {
        let mut name = preset_dir
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        let file = preset_dir.join("AGENT.md");
        let (metadata, mut body) = if file.is_file() {
            let input = text(&file)?;
            let (m, b) = parse_frontmatter(&input);
            (m, b.trim().to_owned())
        } else {
            (indexmap::IndexMap::new(), String::new())
        };
        let system = SYSTEM.contains(&name.as_str());
        let (base, description);
        if system {
            body = text(&resource_path(&["_bundle", "agents", &name, "AGENT.md"]))?
                .trim()
                .to_owned();
            base = name.clone();
            description = name.clone();
            let settings_file = preset_dir.join("settings.json");
            if settings_file.is_file() {
                let settings = crate::core::json_parser::loads_file_text(&text(&settings_file)?)?;
                for key in ["tools", "model", "effort"] {
                    if settings.get(key).is_none() {
                        return Err(string_repr(key));
                    }
                }
                let tools =
                    serde_json::from_value(settings["tools"].clone()).map_err(|e| e.to_string())?;
                let model =
                    serde_json::from_value(settings["model"].clone()).map_err(|e| e.to_string())?;
                let effort = settings["effort"]
                    .as_str()
                    .ok_or("invalid effort")?
                    .to_owned();
                let provider = settings["provider"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned);
                return Ok(Some(AgentPreset {
                    name,
                    description,
                    base,
                    body,
                    path: Some(preset_dir.to_owned()),
                    model,
                    provider,
                    effort,
                    tools,
                    system,
                }));
            }
        } else {
            if !file.is_file() {
                return Ok(None);
            }
            if let Some(declared) = metadata.get("name") {
                name = declared.to_owned();
            }
            base = metadata
                .get("base")
                .cloned()
                .unwrap_or_else(|| "implement".to_owned());
            description = metadata.get("description").cloned().unwrap_or_else(|| {
                body.split("\n\n")
                    .next()
                    .unwrap_or("")
                    .chars()
                    .take(200)
                    .collect()
            });
            if !BASE.contains(&base.as_str()) || SYSTEM.contains(&name.as_str()) {
                return Err(format!(
                    "Invalid user role: {}, base {}",
                    string_repr(&name),
                    string_repr(&base)
                ));
            }
        }
        let tools = metadata.get("tools").map(|s| {
            s.split(',')
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect()
        });
        Ok(Some(AgentPreset {
            name,
            description,
            body,
            model: metadata.get("model").filter(|s| !s.is_empty()).cloned(),
            path: Some(preset_dir.to_owned()),
            base,
            effort: metadata
                .get("effort")
                .cloned()
                .unwrap_or_else(|| "default".into()),
            tools,
            system,
            provider: metadata.get("provider").filter(|s| !s.is_empty()).cloned(),
        }))
    }
}
impl AgentPresetRepository for FilesystemAgentPresetRepository {
    fn directory(&self) -> PathBuf {
        self.directory.clone()
    }

    fn list(&self) -> Result<Vec<AgentPreset>, String> {
        let mut roles = Vec::new();
        for name in SYSTEM {
            roles.push(
                self._load_info(&self.directory.join(name))?
                    .expect("system role"),
            );
        }
        if self.directory.is_dir() {
            let mut entries = fs::read_dir(&self.directory)
                .map_err(|e| e.to_string())?
                .map(|r| r.map(|e| e.path()))
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| e.to_string())?;
            entries.sort();
            for entry in entries {
                if !entry.is_dir()
                    || SYSTEM.contains(
                        &entry
                            .file_name()
                            .unwrap_or_default()
                            .to_string_lossy()
                            .as_ref(),
                    )
                {
                    continue;
                }
                if let Some(role) = self._load_info(&entry)? {
                    if roles.iter().any(|r| r.name == role.name) {
                        return Err(format!("Duplicate user role: {}", role.name));
                    }
                    roles.push(role);
                }
            }
        }
        Ok(roles)
    }

    fn load(&self, name: &str) -> Result<Option<AgentPreset>, String> {
        Ok(self.list()?.into_iter().find(|r| r.name == name.trim()))
    }

    fn create(
        &self,
        name: &str,
        description: &str,
        body: &str,
        model: Option<&str>,
        provider: Option<&str>,
        base: &str,
        effort: &str,
        tools: Option<Vec<String>>,
    ) -> Result<AgentPreset, String> {
        let dir = safe_child_path(&self.directory, name)
            .ok_or_else(|| format!("Invalid agent preset name: {}", string_repr(name)))?;
        let label = dir
            .file_name()
            .unwrap_or_default()
            .to_string_lossy()
            .to_string();
        if SYSTEM.contains(&label.as_str()) {
            return Err(format!("System role is read-only: {name}"));
        }
        if !BASE.contains(&base) {
            return Err(format!("Unknown base role: {base}"));
        }
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        let description = normalize(description);
        let model = model.map(normalize).filter(|m| !m.is_empty());
        let mut fm = vec![
            format!("name: {label}"),
            format!("description: {description}"),
            format!("base: {base}"),
            format!("effort: {effort}"),
        ];
        if let Some(model) = &model {
            fm.push(format!("model: {model}"));
        }
        let provider = provider
            .filter(|p| !p.is_empty() && model.is_some())
            .map(normalize);
        if let Some(p) = provider.as_ref().filter(|p| !p.is_empty()) {
            fm.push(format!("provider: {p}"));
        }
        if let Some(t) = &tools {
            fm.push(format!("tools: {}", t.join(", ")));
        }
        let body = body.trim().to_owned();
        atomic_write_text(
            dir.join("AGENT.md"),
            &format!("---\n{}\n---\n\n{body}\n", fm.join("\n")),
        )
        .map_err(|e| e.to_string())?;
        log::info!("agent_preset create: {name}");
        Ok(AgentPreset {
            name: label,
            description,
            path: Some(dir),
            model,
            body,
            base: base.into(),
            effort: effort.into(),
            tools,
            provider,
            system: false,
        })
    }

    fn configure(
        &self,
        name: &str,
        model: Option<&str>,
        effort: &str,
        tools: Option<Vec<String>>,
        provider: Option<&str>,
    ) -> Result<AgentPreset, String> {
        let role = self
            .load(name)?
            .ok_or_else(|| format!("Unknown role: {name}"))?;
        let provider = if model.is_none_or(str::is_empty) {
            None
        } else if provider.is_none() && model == role.model.as_deref() {
            role.provider.as_deref()
        } else {
            provider
        };
        let dir = role.path.as_ref().ok_or("Missing role directory")?;
        if role.system {
            fs::create_dir_all(dir).map_err(|e| e.to_string())?;
            let settings = json!({"model":model,"provider":provider,"effort":effort,"tools":tools});
            let body = serde_json::to_string_pretty(&settings).map_err(|e| e.to_string())? + "\n";
            atomic_write_text(dir.join("settings.json"), &body).map_err(|e| e.to_string())?;
            return self
                .load(name)?
                .ok_or_else(|| format!("Unknown role: {name}"));
        }
        self.create(
            &dir.file_name().unwrap_or_default().to_string_lossy(),
            &role.description,
            &role.body,
            model,
            provider,
            &role.base,
            effort,
            tools,
        )
    }

    fn remove(&self, name: &str) -> Result<bool, String> {
        let Some(role) = self.load(name)? else {
            return Ok(false);
        };
        if role.system {
            return Err(format!("System role is read-only: {name}"));
        }
        let path = role.path.ok_or("Missing role directory")?;
        if resolve_non_strict(&path)
            .map_err(|e| e.to_string())?
            .parent()
            != Some(&resolve_non_strict(&self.directory).map_err(|e| e.to_string())?)
        {
            return Err(format!("Role is outside the preset directory: {name}"));
        }
        if path.is_symlink() {
            return Err("Cannot call rmtree on a symbolic link".into());
        }
        fs::remove_dir_all(&path).map_err(|e| e.to_string())?;
        log::info!("agent_preset remove: {name}");
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn system_configuration_does_not_replace_role_text() {
        let d = tempfile::tempdir().unwrap();
        let repo = FilesystemAgentPresetRepository::new(Some(d.path().join("agents")));
        let orig = repo.load("scout").unwrap().unwrap();
        assert!(repo.remove("scout").is_err());
        let role = repo
            .configure(
                "scout",
                Some("m1"),
                "max",
                Some(vec!["read".into()]),
                Some("vendor"),
            )
            .unwrap();
        assert_eq!(orig.body, role.body);
        assert!(role.system);
        assert_eq!(role.model.as_deref(), Some("m1"));
        assert_eq!(
            repo.configure("scout", Some("m1"), "high", None, None)
                .unwrap()
                .provider
                .as_deref(),
            Some("vendor")
        );
    }
}
