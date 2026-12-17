use crate::models::skills::SkillInfo;
use crate::models::skills::SkillSummary;
use std::path::PathBuf;

/// Define skill listing, content access, and user skill CRUD
pub trait SkillRepository: Send + Sync {
    /// Directory for newly created user skills (presentation hint only).
    fn user_directory(&self) -> PathBuf;
    /// Lists available skill summaries
    fn list(&self) -> Result<Vec<SkillSummary>, String>;
    /// Reads skill content by name
    fn read(&self, name: &str) -> Result<String, String>;
    /// Loads a parsed skill by its canonical name
    fn load(&self, name: &str) -> Result<Option<SkillInfo>, String>;
    /// Writes and returns a new user skill
    fn create(&self, name: &str, description: &str, body: &str) -> Result<SkillInfo, String>;
    /// Deletes a user skill and reports whether it existed
    fn remove(&self, name: &str) -> Result<bool, String>;
    /// Reports whether a skill belongs to the user skill directory
    fn is_user(&self, skill: &SkillInfo) -> bool;
}
