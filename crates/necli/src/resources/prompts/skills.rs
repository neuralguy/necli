use crate::application::prompts::runtime_events::format_runtime_event;

pub fn format_skill_activation(instructions: &str) -> String {
    format_runtime_event(
        "skill_activated",
        &format!("Follow these instructions until deactivation:\n\n{instructions}"),
    )
    .expect("static runtime event kind")
}

pub fn format_skill_deactivation(name: &str) -> String {
    format_runtime_event(
        "skill_deactivated",
        &format!("Skill '{name}' is no longer active. Do not follow its instructions"),
    )
    .expect("static runtime event kind")
}

pub struct RuntimeSkillFormatter;
impl crate::application::skills::service::SkillFormatter for RuntimeSkillFormatter {
    fn format_skill_activation(&self, instructions: &str) -> String {
        format_skill_activation(instructions)
    }
    fn format_skill_deactivation(&self, name: &str) -> String {
        format_skill_deactivation(name)
    }
}
