use crate::core::models::{agent::AgentMode, prompts::PromptContext, skills::SkillSummary};
use chrono::NaiveDateTime;
use std::sync::Arc;

type StringSource = Arc<dyn Fn(&str) -> String + Send + Sync>;
type Source<T> = Arc<dyn Fn() -> T + Send + Sync>;

#[derive(Clone)]
pub struct PromptContextAssembler {
    pub working_directory: StringSource,
    pub git_branch: StringSource,
    pub platform_text: Source<String>,
    pub project_instructions: StringSource,
    pub user_role: Source<Option<String>>,
    pub skills: Source<Vec<SkillSummary>>,
    pub clock: Source<NaiveDateTime>,
}

impl PromptContextAssembler {
    pub fn assemble(
        &self,
        proof: &str,
        mode: AgentMode,
        working_dir: &str,
        project_dir: &str,
    ) -> PromptContext {
        let working_directory = (self.working_directory)(working_dir);
        PromptContext {
            mode,
            date_text: (self.clock)().format("%Y-%m-%d").to_string(),
            platform_text: (self.platform_text)(),
            git_branch: (self.git_branch)(&working_directory),
            project_instructions: (self.project_instructions)(if project_dir.is_empty() {
                &working_directory
            } else {
                project_dir
            }),
            working_directory,
            skills: (self.skills)(),
            user_role: (self.user_role)(),
            proof: proof.to_owned(),
            for_subagent: false,
        }
    }

    pub fn assemble_subagent(&self, working_dir: &str) -> PromptContext {
        PromptContext {
            working_directory: (self.working_directory)(working_dir),
            platform_text: (self.platform_text)(),
            for_subagent: true,
            ..Default::default()
        }
    }
}
