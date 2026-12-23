use super::file_changes::FileStates;
use crate::core::{models::tools::ToolResult, ports::workspace::FileStateReader};
use std::collections::HashSet;

#[derive(Clone, Debug, Default)]
pub struct StepTracker {
    pub files_changed: HashSet<String>,
    pub files_used: HashSet<String>,
    pub file_states: FileStates,
}
impl StepTracker {
    pub fn record(
        &mut self,
        result: &ToolResult,
        working_dir: &str,
        file_state: &dyn FileStateReader,
    ) {
        self.try_record(result, working_dir, Some(file_state))
            .expect("configured file state");
    }
    pub fn try_record(
        &mut self,
        result: &ToolResult,
        working_dir: &str,
        file_state: Option<&dyn FileStateReader>,
    ) -> Result<(), String> {
        let mut tracked_paths = HashSet::new();
        for effect in &result.effects {
            if effect
                .metadata
                .get("resource_type")
                .and_then(|v| v.as_str())
                != Some("filesystem")
            {
                continue;
            }
            if matches!(effect.kind.as_str(), "create" | "modify" | "delete") {
                self.files_changed.insert(effect.resource.clone());
            }
            if matches!(
                effect.kind.as_str(),
                "read" | "create" | "modify" | "delete"
            ) {
                tracked_paths.insert(effect.resource.clone());
            }
        }
        if tracked_paths.is_empty() {
            return Ok(());
        }
        let states = file_state
            .ok_or("File state not configured")?
            .capture(working_dir, &tracked_paths);
        self.files_used.extend(states.keys().cloned());
        self.file_states.extend(states);
        Ok(())
    }
    pub fn reset(&mut self) {
        self.files_changed.clear();
    }
    pub fn clear(&mut self) {
        self.reset();
        self.files_used.clear();
        self.file_states.clear();
    }
}
