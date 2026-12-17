//! Named role prompts. Compare a displayed preview and apply its action
//! while holding the same advisory lock as creation and legacy migration.
use super::{
    super::configuration::paths::{child_name, direct_child_path},
    atomic::{atomic_write_text, lock_file, sync_directory},
};
use crate::core::{
    model_mapper::truthy,
    models::prompts::UserPrompt,
    ports::{
        settings::SettingsPort,
        user_prompts::{PromptAction, UserPromptRepository},
    },
};
use serde_json::Value;
use std::{
    fs, io,
    path::{Path, PathBuf},
    sync::Arc,
};
use unicode_casefold::UnicodeCaseFold;

pub struct FileUserPromptRepository {
    pub directory: PathBuf,
    pub legacy_path: PathBuf,
    pub settings: Arc<dyn SettingsPort>,
}

fn error(e: io::Error) -> String {
    e.to_string()
}

fn normalized(text: &str) -> String {
    text.trim().replace("\r\n", "\n").replace('\r', "\n")
}

fn prompt(path: &Path, text: &str) -> UserPrompt {
    UserPrompt {
        name: path
            .file_stem()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned(),
        path: path.into(),
        text: normalized(text),
    }
}

fn read(path: &Path) -> Result<Option<UserPrompt>, String> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(Some(prompt(path, &text))),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(error(e)),
    }
}

fn write(path: &Path, text: &str) -> Result<UserPrompt, String> {
    let saved = prompt(path, text);
    let mut body = saved.text.clone();
    if !body.is_empty() {
        body.push('\n');
    }
    atomic_write_text(path, &body).map_err(error)?;
    Ok(saved)
}

impl FileUserPromptRepository {
    pub fn new(
        directory: impl Into<PathBuf>,
        legacy_path: impl Into<PathBuf>,
        settings: Arc<dyn SettingsPort>,
    ) -> Self {
        Self {
            directory: directory.into(),
            legacy_path: legacy_path.into(),
            settings,
        }
    }

    fn lock(&self) -> Result<fs::File, String> {
        lock_file(self.directory.join(".prompts.lock")).map_err(error)
    }

    fn prompt_path(&self, name: &str) -> Result<PathBuf, String> {
        let name = child_name(name).ok_or("Invalid prompt name")?;
        direct_child_path(&self.directory, &format!("{name}.md"))
            .ok_or_else(|| "Invalid prompt name".into())
    }

    fn activate(&self, name: &str) -> Result<(), String> {
        self.settings
            .set_value("active_user_prompt", Value::from(name))
    }

    pub fn initialize(&self) -> Result<(), String> {
        if !self.legacy_path.try_exists().map_err(error)? {
            return Ok(());
        }
        let _guard = self.lock()?;
        let source = match fs::symlink_metadata(&self.legacy_path) {
            Ok(info) if info.is_file() => fs::read_to_string(&self.legacy_path).map_err(error)?,
            Ok(_) => return Err("Invalid legacy prompt file".into()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(error(e)),
        };
        let text = normalized(&source);
        if !text.is_empty() {
            let selected = self.migrate(&text)?;
            if !truthy(&self.settings.get("active_user_prompt", Value::from(""))) {
                self.activate(&selected)?;
            }
        }
        // Never retire a newer external edit in place of the migrated bytes.
        if fs::read(&self.legacy_path).map_err(error)? != source.as_bytes() {
            return Err("Legacy prompt changed during migration".into());
        }
        fs::remove_file(&self.legacy_path).map_err(error)
    }

    fn migrate(&self, text: &str) -> Result<String, String> {
        let body = format!("{text}\n");
        let mut selected = "default".to_owned();
        let mut suffix = 2;
        loop {
            let path = self.prompt_path(&selected)?;
            match fs::read(&path) {
                // A failed settings commit or interrupted migration may
                // already have published this exact file.
                Ok(previous) if previous == body.as_bytes() => return Ok(selected),
                Ok(_) => {
                    selected = format!("default-{suffix}");
                    suffix += 1;
                }
                Err(e) if e.kind() == io::ErrorKind::NotFound => {
                    atomic_write_text(&path, &body).map_err(error)?;
                    sync_directory(&self.directory).map_err(error)?;
                    return Ok(selected);
                }
                Err(e) => return Err(error(e)),
            }
        }
    }

    pub fn list_user_prompts(&self) -> Result<Vec<UserPrompt>, String> {
        let entries = match fs::read_dir(&self.directory) {
            Ok(entries) => entries,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
            Err(e) => return Err(error(e)),
        };
        let mut paths = Vec::new();
        for entry in entries {
            let entry = entry.map_err(error)?;
            if !entry.file_type().map_err(error)?.is_file() {
                continue;
            }
            let path = entry.path();
            let Some(ext) = path.extension().and_then(|s| s.to_str()) else {
                continue;
            };
            if ext != "md" && !(cfg!(windows) && ext.eq_ignore_ascii_case("md")) {
                continue;
            }
            let Some(name) = path.file_stem().and_then(|s| s.to_str()) else {
                continue;
            };
            if child_name(name) == Some(name) {
                paths.push(self.prompt_path(name)?);
            }
        }
        paths.sort_by_cached_key(|p| {
            p.file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .as_ref()
                .case_fold()
                .collect::<String>()
        });
        paths
            .into_iter()
            .filter_map(|p| read(&p).transpose())
            .collect()
    }

    pub fn get_active_user_prompt(&self) -> Result<Option<UserPrompt>, String> {
        let current = self.settings.get("active_user_prompt", Value::from(""));
        if !truthy(&current) {
            return Ok(None);
        }
        let selected = current.as_str().ok_or("Invalid prompt name")?;
        read(&self.prompt_path(selected)?)
    }

    pub fn create_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String> {
        let _guard = self.lock()?;
        let path = self.prompt_path(name)?;
        if path.try_exists().map_err(error)? {
            return Err("Prompt already exists".into());
        }
        let saved = write(&path, text)?;
        self.activate(&saved.name)?;
        Ok(saved)
    }

    pub fn select_user_prompt(&self, name: &str) -> Result<(), String> {
        let _guard = self.lock()?;
        let path = self.prompt_path(name)?;
        if !path.is_file() {
            return Err(path.display().to_string());
        }
        self.activate(name.trim())
    }

    pub fn update_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String> {
        let _guard = self.lock()?;
        let path = self.prompt_path(name)?;
        if !path.is_file() {
            return Err(path.display().to_string());
        }
        write(&path, text)
    }

    pub fn delete_user_prompt(&self, name: &str) -> Result<(), String> {
        let _guard = self.lock()?;
        fs::remove_file(self.prompt_path(name)?).map_err(error)
    }
}

impl UserPromptRepository for FileUserPromptRepository {
    fn list_user_prompts(&self) -> Result<Vec<UserPrompt>, String> {
        Self::list_user_prompts(self)
    }
    fn get_active_user_prompt(&self) -> Result<Option<UserPrompt>, String> {
        Self::get_active_user_prompt(self)
    }
    fn create_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String> {
        Self::create_user_prompt(self, name, text)
    }
    fn select_user_prompt(&self, name: &str) -> Result<(), String> {
        Self::select_user_prompt(self, name)
    }
    fn update_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String> {
        Self::update_user_prompt(self, name, text)
    }
    fn delete_user_prompt(&self, name: &str) -> Result<(), String> {
        Self::delete_user_prompt(self, name)
    }
    fn apply_if_unchanged(
        &self,
        expected: &UserPrompt,
        action: PromptAction<'_>,
    ) -> Result<bool, String> {
        let _guard = self.lock()?;
        let path = self.prompt_path(&expected.name)?;
        if path != expected.path || read(&path)?.as_ref() != Some(expected) {
            return Ok(false);
        }
        match action {
            PromptAction::Select => self.activate(&expected.name)?,
            PromptAction::Update(text) => {
                write(&path, text)?;
            }
            PromptAction::Delete => fs::remove_file(path).map_err(error)?,
        }
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::models::primitives::JsonMap;
    #[derive(Default)]
    struct MockSettings(parking_lot::Mutex<JsonMap>);
    impl SettingsPort for MockSettings {
        fn get(&self, key: &str, default: Value) -> Value {
            self.0.lock().get(key).cloned().unwrap_or(default)
        }
        fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
            self.0.lock().insert(key.into(), value);
            Ok(())
        }
        fn set_values(&self, values: JsonMap) -> Result<(), String> {
            self.0.lock().extend(values);
            Ok(())
        }
    }
    #[test]
    fn migration_keeps_existing_selection_and_rejects_traversal() {
        let d = tempfile::tempdir().unwrap();
        let repo = FileUserPromptRepository::new(
            d.path().join("prompts"),
            d.path().join("old.md"),
            Arc::new(MockSettings::default()),
        );
        repo.create_user_prompt("default", " first ").unwrap();
        assert!(repo.create_user_prompt("default", "second").is_err());
        assert!(repo.create_user_prompt("../break", "").is_err());
        fs::write(&repo.legacy_path, " next\r\n").unwrap();
        repo.initialize().unwrap();
        assert!(!repo.legacy_path.exists());
        assert_eq!(
            repo.get_active_user_prompt().unwrap().unwrap().text,
            "first"
        );
        assert_eq!(repo.list_user_prompts().unwrap().len(), 2);
        repo.select_user_prompt("default-2").unwrap();
        assert_eq!(repo.get_active_user_prompt().unwrap().unwrap().text, "next");
        repo.update_user_prompt("default-2", " ").unwrap();
        assert_eq!(
            fs::read_to_string(repo.directory.join("default-2.md")).unwrap(),
            ""
        );
        repo.delete_user_prompt("default-2").unwrap();
        assert_eq!(repo.get_active_user_prompt().unwrap(), None);
    }

    #[cfg(unix)]
    #[test]
    fn storage_regression_prompt_inventory_only_lists_independent_regular_files() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let repo = FileUserPromptRepository::new(
            temp.path().join("prompts"),
            temp.path().join("legacy.md"),
            Arc::new(MockSettings::default()),
        );
        let valid = repo.create_user_prompt("proper", "saved").unwrap();
        symlink("proper.md", repo.directory.join("alias.md")).unwrap();
        fs::create_dir(repo.directory.join("folder.md")).unwrap();
        assert_eq!(
            repo.list_user_prompts().unwrap().as_slice(),
            std::slice::from_ref(&valid)
        );
        assert!(repo.delete_user_prompt("alias").is_err());
        assert_eq!(fs::read_to_string(valid.path).unwrap(), "saved\n");
    }

    #[test]
    fn storage_regression_prompt_migration_retry_reuses_verified_output() {
        let temp = tempfile::tempdir().unwrap();
        let repo = FileUserPromptRepository::new(
            temp.path().join("prompts"),
            temp.path().join("legacy.md"),
            Arc::new(MockSettings::default()),
        );
        fs::create_dir(&repo.directory).unwrap();
        fs::write(repo.directory.join("default.md"), "existing\n").unwrap();
        // Simulate an interrupted migration after the file commit but before
        // recording the active selection and removing the legacy source.
        fs::write(repo.directory.join("default-2.md"), "migrated\n").unwrap();
        fs::write(&repo.legacy_path, "migrated\r\n").unwrap();
        repo.initialize().unwrap();
        assert!(!repo.legacy_path.exists());
        assert_eq!(repo.list_user_prompts().unwrap().len(), 2);
        assert_eq!(
            repo.get_active_user_prompt().unwrap().unwrap().name,
            "default-2"
        );
    }

    #[test]
    fn storage_regression_saved_prompt_matches_its_normalized_readback() {
        let temp = tempfile::tempdir().unwrap();
        let repo = FileUserPromptRepository::new(
            temp.path().join("prompts"),
            temp.path().join("legacy.md"),
            Arc::new(MockSettings::default()),
        );
        let saved = repo
            .create_user_prompt("test", "one\r\ntwo\rthree")
            .unwrap();
        assert_eq!(repo.get_active_user_prompt().unwrap(), Some(saved));
        let updated = repo.update_user_prompt("test", "four\rfive").unwrap();
        assert_eq!(repo.get_active_user_prompt().unwrap(), Some(updated));
    }
}
