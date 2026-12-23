use super::definitions::{catalog::COMMAND_DEFINITIONS, contracts::CommandDefinition};

pub use super::definitions::contracts::CommandDefinition as SlashCommand;
pub const COMMANDS: &[CommandDefinition] = COMMAND_DEFINITIONS;

pub fn lookup(name: &str) -> Option<&'static SlashCommand> {
    COMMANDS.iter().find(|command| command.name == name)
}
pub fn is_immediate(name: &str) -> bool {
    lookup(name).is_some_and(|c| c.immediate)
}
pub fn command_label(name: &str) -> String {
    if let Some(command) = lookup(name).filter(|c| !c.args_hint.is_empty()) {
        format!("{} {}", command.name, command.args_hint)
    } else {
        name.into()
    }
}
pub fn by_category() -> Vec<(&'static str, &'static str, Vec<&'static SlashCommand>)> {
    [
        ("session", "help.cat_session"),
        ("model", "help.cat_model"),
        ("tools", "help.cat_tools"),
        ("display", "help.cat_display"),
        ("misc", "help.cat_misc"),
    ]
    .into_iter()
    .map(|(category, label)| {
        (
            category,
            label,
            COMMANDS.iter().filter(|c| c.category == category).collect(),
        )
    })
    .collect()
}
