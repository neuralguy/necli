use crate::core::models::{
    agent::AgentMode,
    prompts::{PromptContext, PromptTemplates},
    skills::SkillSummary,
};

#[derive(Debug, Clone)]
pub struct PromptBuilder {
    pub templates: PromptTemplates,
}

impl PromptBuilder {
    pub fn new(templates: PromptTemplates) -> Self {
        Self { templates }
    }
    pub fn build(&self, context: &PromptContext) -> String {
        if context.for_subagent {
            return _build_environment_block(context);
        }
        let role = context
            .user_role
            .as_deref()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| self.templates.role.trim());
        let mode = match context.mode {
            AgentMode::PLANNING => &self.templates.mode_planning,
            AgentMode::SWARM => &self.templates.subagents_swarm,
            _ => &self.templates.subagents_agent,
        };
        let text = [
            role,
            self.templates.role_enforcement.trim(),
            &self.templates.base,
            mode,
        ]
        .join("\n\n");
        let environment = _build_environment_block(context);
        let externals = if context.proof.is_empty() {
            environment
        } else {
            [&context.proof[..], "", &environment].join("\n\n")
        };
        let mut text = text.replace("{externals}", &externals);
        text.push_str(&_build_project_instructions_block(
            &context.project_instructions,
        ));
        text.push_str(&_build_skills_block(&context.skills));
        text
    }
}

pub fn _build_environment_block(context: &PromptContext) -> String {
    if context.for_subagent {
        return format!(
            "# Environment\n- Platform: {}\n- Working directory: {}",
            context.platform_text, context.working_directory
        );
    }
    let mut lines = vec![
        "# Environment".to_owned(),
        format!("- Working directory: {}", context.working_directory),
        format!("- Platform: {}", context.platform_text),
        format!("- Date: {}", context.date_text),
        format!("- Mode: {}", context.mode.value()),
    ];
    if !context.git_branch.is_empty() {
        lines.push(format!("- Git: branch={}", context.git_branch));
    }
    lines.join("\n")
}

pub fn _build_project_instructions_block(instructions: &str) -> String {
    if instructions.is_empty() {
        return String::new();
    }
    format!(
        concat!(
            "\n\n# AGENTS.md contents\n",
            "The following text is the complete contents of the workspace AGENTS.md file. ",
            "It has already been loaded into this system prompt, so do not read AGENTS.md again ",
            "unless you need to edit it or verify changes made after this prompt was built:\n",
            "{}"
        ),
        instructions.trim()
    )
}

pub fn _build_skills_block(skills: &[SkillSummary]) -> String {
    if skills.is_empty() {
        return String::new();
    }
    let mut lines = [
        "\n# Skills",
        "Skills are specialized instruction sets that extend your abilities.",
        "Before starting work that needs a skill, use its instructions if they are already in the current conversation context",
        "Call \x60skill\x60 only if the task needs the skill and its instructions are missing from the current context. A new user message is not a reason to reload it",
        "Resolve relative resource paths from the skill directory shown with the instructions, not from the working directory. Load only the files needed for the task",
        "Available skills:",
    ].join("\n");
    for skill in skills {
        let desc: String = skill.description.trim().chars().take(250).collect();
        lines.push_str(&format!(
            "\n  - {}: {}",
            skill.name,
            if desc.is_empty() {
                "(no description)"
            } else {
                &desc
            }
        ));
    }
    lines.push('\n');
    lines
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn subagent_does_not_inherit_the_main_role() {
        let templates = PromptTemplates {
            role: " main ".into(),
            role_enforcement: " enforce ".into(),
            base: "{externals}".into(),
            subagents_agent: "worker".into(),
            ..Default::default()
        };
        let builder = PromptBuilder::new(templates);
        let mut context = PromptContext {
            working_directory: "~/here".into(),
            platform_text: "test".into(),
            proof: "proof".into(),
            ..Default::default()
        };
        assert!(builder.build(&context).starts_with(
            "main\n\nenforce\n\nproof\n\n\n\n# Environment\n- Working directory: ~/here"
        ));
        context.for_subagent = true;
        assert_eq!(
            builder.build(&context),
            "# Environment\n- Platform: test\n- Working directory: ~/here"
        );
    }
}
