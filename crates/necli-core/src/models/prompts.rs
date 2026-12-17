use super::agent::AgentMode;
use super::skills::SkillSummary;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Describe one persisted named role prompt
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct UserPrompt {
    pub name: String,
    pub path: PathBuf,
    pub text: String,
}

/// Hold immutable resource text supplied by composition
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PromptTemplates {
    pub role: String,
    pub role_enforcement: String,
    pub base: String,
    pub mode_planning: String,
    pub subagents_agent: String,
    pub subagents_swarm: String,
}

/// Capture the explicit inputs of one system prompt build
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct PromptContext {
    pub mode: AgentMode,
    pub working_directory: String,
    pub date_text: String,
    pub platform_text: String,
    pub git_branch: String,
    pub project_instructions: String,
    pub skills: Vec<SkillSummary>,
    pub user_role: Option<String>,
    pub proof: String,
    pub for_subagent: bool,
}

impl Default for PromptContext {
    fn default() -> Self {
        Self {
            mode: AgentMode::AGENT,
            working_directory: Default::default(),
            date_text: Default::default(),
            platform_text: Default::default(),
            git_branch: Default::default(),
            project_instructions: Default::default(),
            skills: Default::default(),
            user_role: Default::default(),
            proof: Default::default(),
            for_subagent: Default::default(),
        }
    }
}
