use super::super::{
    configuration::{
        frontmatter::parse_frontmatter,
        paths::{resource_path, safe_child_path, USER_SKILLS_DIR},
    },
    persistence::{
        atomic::atomic_write_text,
        settings_store::{expanduser, resolve_non_strict},
    },
    plugins::FilesystemPluginManager,
};
use crate::core::{
    model_mapper::string_repr,
    models::skills::{SkillInfo, SkillSummary},
    ports::skills::SkillRepository,
};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
};
use unicode_casefold::UnicodeCaseFold;

pub const SKILL_FILENAME: &str = "SKILL.md";

pub fn _valid_windows_child_name(name: &str) -> bool {
    let stripped = name.trim();
    if stripped.is_empty()
        || name != stripped
        || name.ends_with(['.', ' '])
        || name.chars().any(|c| c < ' ')
    {
        return false;
    }
    if stripped.contains(['<', '>', ':', '"', '|', '?', '*']) {
        return false;
    }
    let stem: String = stripped
        .split('.')
        .next()
        .unwrap_or("")
        .case_fold()
        .collect();
    !matches!(stem.as_str(), "con" | "prn" | "aux" | "nul")
        && !(1..=9).any(|n| stem == format!("com{n}") || stem == format!("lpt{n}"))
}

pub struct FilesystemSkillRepository {
    pub bundled_dir: PathBuf,
    pub user_dir: PathBuf,
}
impl Default for FilesystemSkillRepository {
    fn default() -> Self {
        Self::new()
    }
}
impl FilesystemSkillRepository {
    pub fn new() -> Self {
        Self {
            bundled_dir: resource_path(&["_bundle", "skills"]),
            user_dir: USER_SKILLS_DIR.clone(),
        }
    }
    fn _discover(&self) -> Result<Vec<SkillInfo>, String> {
        let mut by_name = BTreeMap::new();
        for base in [&self.bundled_dir, &self.user_dir] {
            if !base.exists() {
                continue;
            }
            let mut directories = fs::read_dir(base)
                .map_err(|e| e.to_string())?
                .map(|e| e.map(|e| e.path()))
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| e.to_string())?;
            directories.sort();
            for dir in directories {
                if !dir.join(SKILL_FILENAME).is_file() {
                    continue;
                }
                let skill = self._load_skill_info(&dir)?;
                by_name.insert(skill.name.clone(), skill);
            }
        }
        for skill in FilesystemPluginManager::default().skills()? {
            by_name.insert(skill.name.clone(), skill);
        }
        Ok(by_name.into_values().collect())
    }

    fn _load_skill_info(&self, dir: &Path) -> Result<SkillInfo, String> {
        let text = fs::read_to_string(dir.join(SKILL_FILENAME))
            .map_err(|e| e.to_string())?
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        let (metadata, body) = parse_frontmatter(&text);
        let name = metadata.get("name").cloned().unwrap_or_else(|| {
            dir.file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string()
        });
        let mut description = metadata.get("description").cloned().unwrap_or_default();
        let body = body.trim().to_owned();
        if description.is_empty() && !body.is_empty() {
            description = body
                .split("\n\n")
                .next()
                .unwrap_or("")
                .chars()
                .take(200)
                .collect();
        }
        Ok(SkillInfo {
            name,
            description,
            path: dir.to_owned(),
            body,
        })
    }
}

impl SkillRepository for FilesystemSkillRepository {
    fn user_directory(&self) -> PathBuf {
        self.user_dir.clone()
    }
    fn list(&self) -> Result<Vec<SkillSummary>, String> {
        Ok(self
            ._discover()?
            .into_iter()
            .map(|s| SkillSummary {
                name: s.name,
                description: s.description,
                path: s.path.to_string_lossy().to_string(),
            })
            .collect())
    }
    fn read(&self, name: &str) -> Result<String, String> {
        Ok(self.load(name)?.map(|s| s.body).unwrap_or_default())
    }
    fn load(&self, name: &str) -> Result<Option<SkillInfo>, String> {
        Ok(self
            ._discover()?
            .into_iter()
            .find(|s| s.name == name.trim()))
    }
    fn create(&self, name: &str, description: &str, body: &str) -> Result<SkillInfo, String> {
        fs::create_dir_all(&self.user_dir).map_err(|e| e.to_string())?;
        let dir = safe_child_path(&self.user_dir, name)
            .filter(|_| _valid_windows_child_name(name))
            .ok_or_else(|| format!("Invalid skill name: {}", string_repr(name)))?;
        let label = dir.file_name().unwrap_or_default().to_string_lossy();
        #[cfg(windows)]
        for existing in fs::read_dir(&self.user_dir).map_err(|e| e.to_string())? {
            let existing = existing
                .map_err(|e| e.to_string())?
                .file_name()
                .to_string_lossy()
                .into_owned();
            if existing.as_str().case_fold().eq(label.as_ref().case_fold()) && existing != label {
                return Err(format!(
                    "Skill name collides with existing name: {}",
                    string_repr(name)
                ));
            }
        }
        if dir.exists() && !dir.is_dir() {
            return Err(format!(
                "Skill path is not a directory: {}",
                string_repr(name)
            ));
        }
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        let desc = description
            .replace("\r\n", "\n")
            .split([
                '\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ])
            .collect::<Vec<_>>()
            .join(" ");
        let text = format!(
            "---\nname: {label}\ndescription: {}\n---\n\n{}\n",
            desc.trim(),
            body.trim_end()
        );
        atomic_write_text(dir.join(SKILL_FILENAME), &text).map_err(|e| e.to_string())?;
        self._load_skill_info(&dir)
    }
    fn remove(&self, name: &str) -> Result<bool, String> {
        let Some(skill) = self.load(name)?.filter(|s| self.is_user(s)) else {
            log::warn!("skill remove: user skill not found {name}");
            return Ok(false);
        };
        if skill.path.is_symlink() {
            return Err("Cannot call rmtree on a symbolic link".into());
        }
        fs::remove_dir_all(&skill.path).map_err(|e| e.to_string())?;
        log::info!("skill remove: {name}");
        Ok(true)
    }
    fn is_user(&self, skill: &SkillInfo) -> bool {
        let Some(parent) = skill.path.parent() else {
            return false;
        };
        match (
            resolve_non_strict(parent),
            expanduser(&self.user_dir).and_then(|p| resolve_non_strict(&p)),
        ) {
            (Ok(actual), Ok(expected)) => actual == expected,
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_reserved_device_names_on_every_platform() {
        for name in [
            "NUL.txt", "a.", "b ", "con", "COM8", "lpt9.doc", "a:b", "A?",
        ] {
            assert!(!_valid_windows_child_name(name));
        }
        for name in ["unicode-роль", "COM10", "console"] {
            assert!(_valid_windows_child_name(name));
        }
    }
}
