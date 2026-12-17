//! Plugin registry and package discovery.
use super::{
    configuration::{frontmatter::parse_frontmatter, paths::BASE_DIR},
    persistence::{
        atomic::atomic_write_json,
        settings_store::{expanduser, resolve_non_strict},
    },
};
use crate::core::{
    model_mapper::{string_repr, truthy},
    models::{primitives::JsonMap, skills::SkillInfo},
};
use serde_json::{json, Value};
use std::{
    fs, io,
    path::{Path, PathBuf},
};

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}
fn _name(value: &str) -> Result<&str, String> {
    if !value.starts_with(char::is_alphanumeric)
        || !value
            .chars()
            .all(|c| c.is_alphanumeric() || matches!(c, '-' | '_' | '.'))
    {
        return Err(format!("Invalid plugin identifier: {}", string_repr(value)));
    }
    Ok(value)
}
fn _json(path: &Path) -> Result<JsonMap, String> {
    let v: Value = serde_json::from_slice(&fs::read(path).map_err(err)?).map_err(err)?;
    if let Value::Object(data) = v {
        Ok(data)
    } else {
        Err(format!("Expected a JSON object in {}", path.display()))
    }
}
fn expand_str(text: &str, root: &Path) -> String {
    let base = root.to_string_lossy();
    text.replace("${CLAUDE_PLUGIN_ROOT}", &base)
        .replace("${PLUGIN_ROOT}", &base)
}
pub fn _replace_plugin_root(value: &Value, root: &Path) -> Value {
    match value {
        Value::String(s) => Value::String(expand_str(s, root)),
        Value::Array(a) => Value::Array(a.iter().map(|v| _replace_plugin_root(v, root)).collect()),
        Value::Object(o) => Value::Object(
            o.iter()
                .map(|(k, v)| (expand_str(k, root), _replace_plugin_root(v, root)))
                .collect(),
        ),
        _ => value.clone(),
    }
}
fn _inside(root: &Path, value: &str) -> Result<PathBuf, String> {
    let path = resolve_non_strict(&root.join(value)).map_err(err)?;
    if !path.starts_with(resolve_non_strict(root).map_err(err)?) {
        return Err(format!("Component escapes plugin directory: {value}"));
    }
    Ok(path)
}
fn req<'a>(obj: &'a JsonMap, key: &str) -> Result<&'a str, String> {
    obj.get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| string_repr(key))
}
fn object<'a>(obj: &'a JsonMap, key: &str) -> Result<&'a JsonMap, String> {
    obj.get(key)
        .and_then(Value::as_object)
        .ok_or_else(|| string_repr(key))
}
fn object_mut<'a>(obj: &'a mut JsonMap, key: &str) -> Result<&'a mut JsonMap, String> {
    obj.get_mut(key)
        .and_then(Value::as_object_mut)
        .ok_or_else(|| string_repr(key))
}
fn as_object(value: &Value) -> Result<&JsonMap, String> {
    value
        .as_object()
        .ok_or_else(|| "Expected a JSON object".into())
}
fn visit(path: &Path, skills: bool, files: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let path = entry.path();
        if entry.file_type()?.is_dir() {
            visit(&path, skills, files)?;
        } else if (skills && entry.file_name() == "SKILL.md")
            || (!skills && entry.file_name().to_string_lossy().ends_with(".md"))
        {
            files.push(path);
        }
    }
    Ok(())
}

pub struct FilesystemPluginManager {
    pub directory: PathBuf,
}
impl Default for FilesystemPluginManager {
    fn default() -> Self {
        Self::new(None)
    }
}
impl FilesystemPluginManager {
    pub fn new(directory: Option<PathBuf>) -> Self {
        Self {
            directory: directory.unwrap_or_else(|| BASE_DIR.join("plugins")),
        }
    }
    fn _load(&self) -> Result<JsonMap, String> {
        let path = self.directory.join("registry.json");
        if !path.exists() {
            return Ok(json!({"plugins":{},"marketplaces":{}})
                .as_object()
                .unwrap()
                .clone());
        }
        _json(&path)
    }
    fn _save(&self, state: &JsonMap) -> Result<(), String> {
        fs::create_dir_all(&self.directory).map_err(err)?;
        atomic_write_json(self.directory.join("registry.json"), state).map_err(err)
    }
    fn entries(&self, key: &str) -> Result<Vec<JsonMap>, String> {
        let state = self._load()?;
        let mut entries = Vec::new();
        for value in object(&state, key)?.values() {
            let item = as_object(value)?;
            req(item, "name")?;
            entries.push(item.clone());
        }
        entries.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
        Ok(entries)
    }
    pub fn list(&self) -> Result<Vec<JsonMap>, String> {
        self.entries("plugins")
    }
    pub fn marketplaces(&self) -> Result<Vec<JsonMap>, String> {
        self.entries("marketplaces")
    }
    fn _components(
        &self,
        root: &Path,
        manifest: &JsonMap,
        key: &str,
        default: &str,
    ) -> Result<Vec<PathBuf>, String> {
        let mut values = vec![default];
        let invalid = || format!("Expected component paths for {key}");
        match manifest.get(key) {
            None => {}
            Some(Value::String(s)) => values.push(s),
            Some(Value::Array(a)) => {
                for v in a {
                    values.push(v.as_str().ok_or_else(invalid)?);
                }
            }
            _ => return Err(invalid()),
        }
        let mut result = Vec::new();
        for value in values {
            let path = _inside(root, value)?;
            if path.exists() && !result.contains(&path) {
                result.push(path);
            }
        }
        Ok(result)
    }
    fn _skills(&self, entry: &JsonMap, root: &Path) -> Result<Vec<SkillInfo>, String> {
        let mut result = Vec::new();
        let mut files = Vec::new();
        let namespace = req(entry, "name")?;
        if root.join("SKILL.md").is_file() {
            files.push((root.join("SKILL.md"), namespace.to_string()));
        }
        for key in ["skills", "commands", "agents"] {
            for component in self._components(root, object(entry, "manifest")?, key, key)? {
                let mut candidates = Vec::new();
                if component.is_file() {
                    candidates.push(component);
                } else {
                    visit(&component, key == "skills", &mut candidates).map_err(err)?;
                    candidates.sort();
                }
                for path in candidates {
                    let rel = path
                        .strip_prefix(resolve_non_strict(root).map_err(err)?)
                        .map_err(err)?;
                    _inside(root, &rel.to_string_lossy())?;
                    let label = if path.file_name().unwrap_or_default() == "SKILL.md" {
                        path.parent().and_then(Path::file_name)
                    } else {
                        path.file_stem()
                    }
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_string();
                    files.push((path, label));
                }
            }
        }
        for (path, label) in files {
            let text = fs::read_to_string(&path)
                .map_err(err)?
                .replace("\r\n", "\n")
                .replace('\r', "\n");
            let (metadata, body) = parse_frontmatter(&text);
            let name = metadata.get("name").unwrap_or(&label);
            result.push(SkillInfo {
                name: format!("{namespace}:{name}"),
                description: metadata.get("description").cloned().unwrap_or_default(),
                path: path.parent().unwrap_or(Path::new(".")).to_path_buf(),
                body: expand_str(body, root).trim().to_owned(),
            });
        }
        Ok(result)
    }
    pub fn skills(&self) -> Result<Vec<SkillInfo>, String> {
        let mut result = Vec::new();
        for entry in self.list()? {
            if entry.get("enabled").is_some_and(truthy) {
                result
                    .extend(self._skills(&entry, &self.directory.join(req(&entry, "directory")?))?);
            }
        }
        Ok(result)
    }
    fn get_component(
        &self,
        entry: &JsonMap,
        root: &Path,
        key: &str,
        default: &str,
    ) -> Result<JsonMap, String> {
        let manifest = object(entry, "manifest")?;
        let value = manifest.get(key).cloned().unwrap_or_else(|| json!(default));
        let data = if let Some(path) = value.as_str() {
            let path = _inside(root, path)?;
            if !path.exists() {
                return Ok(JsonMap::new());
            }
            _json(&path)?
        } else {
            as_object(&value)?.clone()
        };
        match data.get(key) {
            None => Ok(data),
            Some(v) => Ok(as_object(v)?.clone()),
        }
    }
    fn _mcp(&self, entry: &JsonMap, root: &Path) -> Result<Vec<JsonMap>, String> {
        let servers = self.get_component(entry, root, "mcpServers", ".mcp.json")?;
        let mut result = Vec::new();
        for (name, config) in servers {
            let data = as_object(&config)?;
            if ["type", "transport"]
                .iter()
                .any(|k| data.get(*k).is_some_and(|v| v != "stdio"))
                || !data.contains_key("command")
            {
                return Err(format!(
                    "Plugin MCP server {name} requires unsupported transport"
                ));
            }
            let mut cfg = as_object(&_replace_plugin_root(&config, root))?.clone();
            cfg.insert(
                "id".into(),
                json!(format!("plugin_{}_{}", req(entry, "name")?, _name(&name)?)),
            );
            cfg.insert("transport".into(), json!("stdio"));
            cfg.insert("enabled".into(), json!(true));
            result.push(cfg);
        }
        Ok(result)
    }
    pub fn mcp_servers(&self) -> Result<Vec<JsonMap>, String> {
        let mut result = Vec::new();
        for entry in self.list()? {
            if entry.get("enabled").is_some_and(truthy) {
                result.extend(self._mcp(&entry, &self.directory.join(req(&entry, "directory")?))?);
            }
        }
        Ok(result)
    }
}

use super::hooks::schema::{HookMatcher, HookSpec};
use crate::core::ports::plugins::PluginManager;
use std::{
    process::{Command, Stdio},
    time::Duration,
};
use uuid::Uuid;
use wait_timeout::ChildExt;

fn _checkout(source: &str, destination: &Path) -> Result<PathBuf, String> {
    let local = expanduser(Path::new(source)).map_err(err)?;
    if local.is_dir() {
        super::configuration::paths::copytree(&local, destination).map_err(err)?;
    } else {
        let remote = if !source.contains("://") && !source.starts_with("git@") {
            let parts: Vec<_> = source.split('/').collect();
            if parts.len() != 2 || parts.iter().any(|s| s.is_empty()) {
                return Err(format!(
                    "Expected an existing directory, Git URL, or owner/repository: {source}"
                ));
            }
            format!("https://github.com/{source}.git")
        } else {
            source.to_owned()
        };
        let mut process = Command::new("git")
            .args(["clone", "--depth", "1", "--", &remote])
            .arg(destination)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(err)?;
        match process
            .wait_timeout(Duration::from_secs(120))
            .map_err(err)?
        {
            Some(status) if status.success() => {}
            Some(status) => return Err(format!("git clone failed: {status}")),
            None => {
                let _ = process.kill();
                let _ = process.wait();
                return Err("git clone timed out after 120 seconds".into());
            }
        }
    }
    Ok(destination.to_path_buf())
}

fn normalize_source(source: &str) -> Result<String, String> {
    let path = expanduser(Path::new(source)).map_err(err)?;
    if path.is_dir() {
        Ok(resolve_non_strict(&path)
            .map_err(err)?
            .to_string_lossy()
            .to_string())
    } else {
        Ok(source.to_owned())
    }
}
fn manifest_paths() -> [&'static str; 3] {
    [
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "plugin.json",
    ]
}

impl FilesystemPluginManager {
    fn _catalog(&self, root: &Path) -> Result<JsonMap, String> {
        let catalog = _json(&root.join(".claude-plugin/marketplace.json"))?;
        _name(req(&catalog, "name")?)?;
        if !catalog.get("plugins").is_some_and(Value::is_array) {
            return Err("Marketplace must contain a plugins array".into());
        }
        Ok(catalog)
    }
    fn _acquire(&self, source: &str, destination: &Path) -> Result<PathBuf, String> {
        let state = self._load()?;
        let markets = object(&state, "marketplaces")?;
        let Some((plugin, market)) = source
            .split_once('@')
            .filter(|(_, m)| markets.contains_key(*m))
        else {
            return _checkout(source, destination);
        };
        let root = _checkout(req(object(markets, market)?, "source")?, destination)?;
        let catalog = self._catalog(&root)?;
        let entry = catalog["plugins"]
            .as_array()
            .unwrap()
            .iter()
            .find(|v| v.get("name").and_then(Value::as_str) == Some(plugin))
            .ok_or_else(|| format!("Plugin not found: {source}"))?;
        let location = entry.get("source").ok_or("'source'")?;
        if let Some(value) = location.as_str() {
            return _inside(&root, value);
        }
        let location = as_object(location)?;
        let remote = match req(location, "source")? {
            "github" => req(location, "repo")?,
            "url" => req(location, "url")?,
            other => return Err(format!("Unsupported marketplace source: {other}")),
        };
        if location.get("ref").is_some_and(truthy) || location.get("sha").is_some_and(truthy) {
            return Err("Pinned marketplace revisions are not supported".into());
        }
        _checkout(
            remote,
            &destination
                .parent()
                .unwrap_or(Path::new("."))
                .join("external"),
        )
    }
    fn _manifest(&self, root: &Path) -> Result<JsonMap, String> {
        for relative in manifest_paths() {
            let path = root.join(relative);
            if path.is_file() {
                let manifest = _json(&path)?;
                _name(req(&manifest, "name")?)?;
                return Ok(manifest);
            }
        }
        if root.join("skills").is_dir() || root.join("SKILL.md").is_file() {
            let name = root.file_name().unwrap_or_default().to_string_lossy();
            return Ok(JsonMap::from_iter([("name".into(), json!(_name(&name)?))]));
        }
        Err("No plugin manifest or skills found".into())
    }
    fn _hooks(&self, entry: &JsonMap, root: &Path) -> Result<JsonMap, String> {
        let mut events = self.get_component(entry, root, "hooks", "hooks/hooks.json")?;
        let mut unsupported: Vec<_> = events
            .keys()
            .filter(|event| {
                !matches!(
                    event.as_str(),
                    "PreToolUse" | "PostToolUse" | "UserPromptSubmit" | "Stop"
                )
            })
            .cloned()
            .collect();
        if !unsupported.is_empty() {
            unsupported.sort();
            log::warn!(
                "Plugin {} skips unsupported hook events: {}",
                req(entry, "name")?,
                unsupported.join(", ")
            );
            for name in unsupported {
                events.shift_remove(&name);
            }
        }
        for groups in events.values() {
            for group in groups.as_array().ok_or("Expected hook groups")? {
                let group = as_object(group)?;
                if group.contains_key("hooks") {
                    for spec in HookMatcher::from_dict(group)?.hooks {
                        spec.validate()?;
                    }
                } else {
                    HookSpec::from_dict(group)?.validate()?;
                }
            }
        }
        Ok(as_object(&_replace_plugin_root(&Value::Object(events), root))?.clone())
    }
    pub fn hooks(&self) -> Result<JsonMap, String> {
        let mut results = JsonMap::new();
        for entry in self.list()? {
            if entry.get("enabled").is_some_and(truthy) {
                for (event, groups) in
                    self._hooks(&entry, &self.directory.join(req(&entry, "directory")?))?
                {
                    results
                        .entry(event)
                        .or_insert_with(|| json!([]))
                        .as_array_mut()
                        .unwrap()
                        .extend(
                            groups
                                .as_array()
                                .ok_or("Expected hook groups")?
                                .iter()
                                .cloned(),
                        );
                }
            }
        }
        Ok(results)
    }
    fn _install(&self, source: &str, expected_name: Option<&str>) -> Result<JsonMap, String> {
        fs::create_dir_all(&self.directory).map_err(err)?;
        let source = normalize_source(source)?;
        let temp = tempfile::Builder::new()
            .prefix("staging-")
            .tempdir_in(&self.directory)
            .map_err(err)?;
        let root = self._acquire(&source, &temp.path().join("source"))?;
        let mut manifest = self._manifest(&root)?;
        if req(&manifest, "name")? == "source"
            && !manifest_paths().iter().any(|p| root.join(p).is_file())
        {
            let label = Path::new(source.split('@').next().unwrap_or(""))
                .file_stem()
                .unwrap_or_default()
                .to_string_lossy();
            manifest.insert("name".into(), json!(_name(&label)?));
        }
        let name = req(&manifest, "name")?.to_owned();
        if let Some(expected) = expected_name.filter(|s| *s != name) {
            return Err(format!(
                "Updated plugin name changed from {expected} to {name}"
            ));
        }
        let mut state = self._load()?;
        let old = object(&state, "plugins")?.get(&name).cloned();
        let enabled = old
            .as_ref()
            .and_then(|v| v.get("enabled"))
            .cloned()
            .unwrap_or(json!(true));
        let folder = Uuid::new_v4().simple().to_string();
        let entry = json!({"name":name,"description":manifest.get("description").cloned().unwrap_or(json!("")),
             "version":manifest.get("version").cloned().unwrap_or(json!("")),"source":source,"enabled":enabled,"directory":folder,"manifest":manifest});
        let record = as_object(&entry)?;
        self._skills(record, &root)?;
        self._mcp(record, &root)?;
        self._hooks(record, &root)?;
        let dest = self.directory.join(folder);
        super::configuration::paths::copytree(&root, &dest).map_err(err)?;
        object_mut(&mut state, "plugins")?.insert(name, entry.clone());
        if let Err(error) = self._save(&state) {
            fs::remove_dir_all(&dest).map_err(err)?;
            return Err(error);
        }
        drop(temp);
        if let Some(previous) = old {
            self.remove_snapshot(as_object(&previous)?)?;
        }
        Ok(record.clone())
    }
    fn remove_snapshot(&self, entry: &JsonMap) -> Result<(), String> {
        let dir = _inside(&self.directory, req(entry, "directory")?)?;
        if dir.parent() != Some(resolve_non_strict(&self.directory).map_err(err)?.as_path()) {
            return Err("Invalid installed snapshot directory".into());
        }
        fs::remove_dir_all(dir).map_err(err)
    }
}

impl PluginManager for FilesystemPluginManager {
    fn list(&self) -> Result<Vec<JsonMap>, String> {
        Self::list(self)
    }
    fn marketplaces(&self) -> Result<Vec<JsonMap>, String> {
        Self::marketplaces(self)
    }
    fn add_marketplace(&self, source: &str) -> Result<JsonMap, String> {
        let temporary = tempfile::Builder::new()
            .prefix("plugin-marketplace-")
            .tempdir()
            .map_err(err)?;
        let root = _checkout(source, &temporary.path().join("source"))?;
        let catalog = self._catalog(&root)?;
        drop(temporary);
        let source = normalize_source(source)?;
        let name = req(&catalog, "name")?;
        let entry = json!({"name":name,"source":source});
        let mut state = self._load()?;
        object_mut(&mut state, "marketplaces")?.insert(name.into(), entry.clone());
        self._save(&state)?;
        Ok(as_object(&entry)?.clone())
    }
    fn remove_marketplace(&self, name: &str) -> Result<(), String> {
        let mut state = self._load()?;
        object_mut(&mut state, "marketplaces")?
            .shift_remove(name)
            .ok_or_else(|| string_repr(name))?;
        self._save(&state)
    }
    fn discover(&self, name: &str) -> Result<Vec<JsonMap>, String> {
        let state = self._load()?;
        let entry = object(object(&state, "marketplaces")?, name)?;
        let temporary = tempfile::Builder::new()
            .prefix("plugin-marketplace-")
            .tempdir()
            .map_err(err)?;
        let root = _checkout(req(entry, "source")?, &temporary.path().join("source"))?;
        self._catalog(&root)?["plugins"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| as_object(v).cloned())
            .collect()
    }
    fn install(&self, source: &str) -> Result<JsonMap, String> {
        self._install(source, None)
    }
    fn update(&self, name: &str) -> Result<JsonMap, String> {
        let state = self._load()?;
        let entry = object(object(&state, "plugins")?, name)?;
        self._install(req(entry, "source")?, Some(name))
    }
    fn remove(&self, name: &str) -> Result<(), String> {
        let mut state = self._load()?;
        let entry = object_mut(&mut state, "plugins")?
            .shift_remove(name)
            .ok_or_else(|| string_repr(name))?;
        self._save(&state)?;
        self.remove_snapshot(as_object(&entry)?)
    }
    fn set_enabled(&self, name: &str, enabled: bool) -> Result<(), String> {
        let mut state = self._load()?;
        object_mut(object_mut(&mut state, "plugins")?, name)?
            .insert("enabled".into(), json!(enabled));
        self._save(&state)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn local_package_registration_and_update_keep_enablement() {
        let d = tempfile::tempdir().unwrap();
        let src = d.path().join("sample");
        let mgr = FilesystemPluginManager::new(Some(d.path().join("plugins")));
        fs::create_dir(&src).unwrap();
        fs::write(
            src.join("SKILL.md"),
            "---\nname: read\ndescription: Hello\n---\n\n${PLUGIN_ROOT}/file",
        )
        .unwrap();
        fs::write(
            src.join(".mcp.json"),
            r#"{"srv":{"command":"read","args":["${CLAUDE_PLUGIN_ROOT}"]}}"#,
        )
        .unwrap();
        let entry = mgr.install(src.to_str().unwrap()).unwrap();
        assert_eq!(entry["name"], "sample");
        assert_eq!(mgr.skills().unwrap()[0].name, "sample:read");
        assert_eq!(mgr.mcp_servers().unwrap()[0]["id"], "plugin_sample_srv");
        assert_eq!(
            mgr.skills().unwrap()[0].body,
            mgr.directory
                .join(entry["directory"].as_str().unwrap())
                .join("file")
                .to_string_lossy()
        );
        mgr.set_enabled("sample", false).unwrap();
        let updated = mgr.update("sample").unwrap();
        assert_eq!(updated["enabled"], false);
        assert!(mgr.skills().unwrap().is_empty());
        assert!(!mgr
            .directory
            .join(entry["directory"].as_str().unwrap())
            .exists());
        mgr.remove("sample").unwrap();
        assert!(mgr.list().unwrap().is_empty());
    }
    #[test]
    fn invalid_components_not_published() {
        let d = tempfile::tempdir().unwrap();
        let src = d.path().join("pkg");
        fs::create_dir(&src).unwrap();
        fs::write(
            src.join("plugin.json"),
            r#"{"name":"demo","skills":"../outside"}"#,
        )
        .unwrap();
        let mgr = FilesystemPluginManager::new(Some(d.path().join("plugins")));
        assert!(mgr
            .install(src.to_str().unwrap())
            .unwrap_err()
            .contains("escapes plugin"));
        assert!(mgr.list().unwrap().is_empty());
    }
}
