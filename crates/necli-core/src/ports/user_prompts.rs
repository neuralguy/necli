use crate::models::prompts::UserPrompt;

/// An action taken on a specific prompt preview, possibly after waiting for input.
#[derive(Clone, Copy, Debug)]
pub enum PromptAction<'a> {
    Select,
    Update(&'a str),
    Delete,
}

/// Read and manage named role prompts
pub trait UserPromptRepository: Send + Sync {
    /// List saved role prompts
    fn list_user_prompts(&self) -> Result<Vec<UserPrompt>, String>;
    /// Read the selected role prompt
    fn get_active_user_prompt(&self) -> Result<Option<UserPrompt>, String>;
    /// Create one named role prompt
    /// Defaults: text=''
    fn create_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String>;
    /// Select a saved role prompt
    fn select_user_prompt(&self, name: &str) -> Result<(), String>;
    /// Delete one named role prompt
    fn delete_user_prompt(&self, name: &str) -> Result<(), String>;
    /// Update one existing named role prompt
    fn update_user_prompt(&self, name: &str, text: &str) -> Result<UserPrompt, String>;

    /// Return false instead of applying an action to a different prompt.
    /// Persistent stores should compare and mutate under the same lock.
    fn apply_if_unchanged(
        &self,
        expected: &UserPrompt,
        action: PromptAction<'_>,
    ) -> Result<bool, String> {
        if !self.list_user_prompts()?.contains(expected) {
            return Ok(false);
        }
        match action {
            PromptAction::Select => self.select_user_prompt(&expected.name)?,
            PromptAction::Update(text) => {
                self.update_user_prompt(&expected.name, text)?;
            }
            PromptAction::Delete => self.delete_user_prompt(&expected.name)?,
        }
        Ok(true)
    }
}
