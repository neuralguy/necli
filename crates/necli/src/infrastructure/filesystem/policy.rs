use crate::core::models::filesystem::IGNORE_DIRS;

pub fn is_ignored_dir(name: &str) -> bool {
    IGNORE_DIRS.contains(&name) || name.ends_with(".egg-info")
}
