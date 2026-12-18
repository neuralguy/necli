use crate::models::update::UpdateInfo;

/// Own update state, remote revision checks and explicit user actions.
pub trait UpdateService: Send + Sync {
    /// Check the remote when the configured interval has elapsed.
    fn check(&self) -> UpdateInfo;
    /// Decide whether the remote revision should be shown to this user.
    fn should_prompt(&self, info: &UpdateInfo) -> bool;
    /// Defer another offer until the remote revision changes.
    fn mark_skipped_until_next(&self, remote_sha: &str);
    /// Install the selected release or fast-forward the development checkout
    fn apply_update(&self, target: &str) -> (bool, String);
}
