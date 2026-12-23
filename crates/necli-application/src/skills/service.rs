use crate::{
    application::{diagnostics::emit, workspace_context::resolve_non_strict},
    core::{
        models::skills::{SkillInfo, SkillSummary},
        ports::{diagnostics::DiagnosticSink, skills::SkillRepository},
    },
};
use parking_lot::Mutex;
use serde_json::json;
use std::{collections::HashSet, path::PathBuf, sync::Arc};

pub fn format_skill_instructions(
    skill: &SkillInfo,
    arguments: Option<&str>,
) -> Result<String, String> {
    let mut body = skill.body.clone();
    if let Some(arguments) = arguments {
        if body.contains("$ARGUMENTS") {
            body = body.replace("$ARGUMENTS", arguments).trim().to_owned();
        } else if !arguments.is_empty() {
            body = format!("{body}\n\n{arguments}").trim().to_owned();
        }
    }
    let path = resolve_non_strict(&skill.path).map_err(|e| e.to_string())?;
    Ok(format!(
        "Skill: {}\nSkill directory: {}\n\n{body}",
        skill.name,
        path.display()
    ))
}

#[derive(Clone, Debug, Default)]
pub struct ActiveSkills {
    pub active: HashSet<String>,
    pub pending_messages: Vec<String>,
}

pub trait SkillFormatter: Send + Sync {
    fn format_skill_activation(&self, instructions: &str) -> String;
    fn format_skill_deactivation(&self, name: &str) -> String;
}

#[derive(Clone)]
pub struct SkillService {
    pub repository: Arc<dyn SkillRepository>,
    pub formatter: Arc<dyn SkillFormatter>,
    pub state: Arc<Mutex<ActiveSkills>>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
}

impl SkillService {
    pub fn new(
        repository: Arc<dyn SkillRepository>,
        formatter: Arc<dyn SkillFormatter>,
        diagnostics: Arc<dyn DiagnosticSink>,
        state: Option<Arc<Mutex<ActiveSkills>>>,
    ) -> Self {
        Self {
            repository,
            formatter,
            diagnostics,
            state: state.unwrap_or_default(),
        }
    }
    pub fn user_directory(&self) -> PathBuf {
        self.repository.user_directory()
    }
    pub fn list(&self) -> Result<Vec<SkillSummary>, String> {
        self.repository.list()
    }
    pub fn read(&self, name: &str) -> Result<String, String> {
        self.repository.read(name)
    }
    pub fn load(&self, name: &str) -> Result<Option<SkillInfo>, String> {
        self.repository.load(name)
    }
    pub fn create(&self, name: &str, description: &str, body: &str) -> Result<SkillInfo, String> {
        self.repository.create(name, description, body)
    }
    fn event(&self, level: &str, event: &str, name: &str) {
        emit(
            self.diagnostics.as_ref(),
            level,
            event,
            "",
            json!({"name":name}).as_object(),
        );
    }
    pub fn remove(&self, name: &str) -> Result<bool, String> {
        let skill = self.repository.load(name)?;
        let removed = self.repository.remove(name)?;
        if let Some(skill) = skill.filter(|_| removed) {
            self.state.lock().active.remove(&skill.name);
            self.event("info", "skill.remove", &skill.name);
        }
        Ok(removed)
    }
    pub fn activate(&self, name: &str) -> Result<(), String> {
        let Some(skill) = self.load(name)? else {
            self.event("warning", "skill.activate.not_found", name);
            return Ok(());
        };
        self.event("info", "skill.activate", &skill.name);
        let message = self
            .formatter
            .format_skill_activation(&format_skill_instructions(&skill, None)?);
        let mut state = self.state.lock();
        state.active.insert(skill.name);
        state.pending_messages.push(message);
        Ok(())
    }
    pub fn deactivate(&self, name: &str) {
        self.event("info", "skill.deactivate", name);
        let message = self.formatter.format_skill_deactivation(name);
        let mut state = self.state.lock();
        state.active.remove(name);
        state.pending_messages.push(message);
    }
    pub fn consume_messages(&self) -> Vec<String> {
        std::mem::take(&mut self.state.lock().pending_messages)
    }
    pub fn reset(&self) {
        let mut state = self.state.lock();
        state.active.clear();
        state.pending_messages.clear();
    }
    pub fn is_active(&self, name: &str) -> bool {
        self.state.lock().active.contains(name)
    }
    pub fn is_user(&self, skill: &SkillInfo) -> bool {
        self.repository.is_user(skill)
    }
}
