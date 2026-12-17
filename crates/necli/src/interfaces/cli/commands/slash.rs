use super::{
    definitions::contracts::{CommandContext, SlashResult},
    registry::lookup,
};
use crate::application::{diagnostics::emit, skills::service::format_skill_instructions};
use serde_json::json;

pub fn split_command(line: &str) -> Option<(&str, &str)> {
    let line = line.trim_start();
    if line.is_empty() {
        return None;
    }
    let end = line.find(char::is_whitespace).unwrap_or(line.len());
    Some((&line[..end], line[end..].trim_start()))
}
pub async fn _handle_slash(line: &str, context: CommandContext) -> Result<SlashResult, String> {
    dispatch(line, context, false).await
}

pub(crate) async fn dispatch(
    line: &str,
    mut context: CommandContext,
    interactive: bool,
) -> Result<SlashResult, String> {
    emit(
        context.diagnostics.as_ref(),
        "info",
        "cli.slash.invoked",
        "slash command invoked",
        json!({"command":line.chars().take(80).collect::<String>(),"model":context.model})
            .as_object(),
    );
    let Some((head, rest)) = split_command(line) else {
        return Ok(SlashResult::default());
    };
    let Some(definition) = lookup(head) else {
        if let Some(action) = (context.actions)(head) {
            context.command_name = head.into();
            context.rest = rest.into();
            return action(&context).await;
        }
        if let Some(skills) = &context.skills {
            if let Some(skill) = skills.load(head.strip_prefix('/').unwrap_or(head))? {
                return Ok(SlashResult {
                    skill_prompt: Some(format_skill_instructions(&skill, Some(rest))?),
                    ..Default::default()
                });
            }
        }
        let text = context.localization().t(
            "slash.unknown_command",
            json!({"command":head}).as_object().unwrap(),
        )?;
        context.ui.secondary_notice(text);
        return Ok(SlashResult::default());
    };
    context.command_name = definition.name.into();
    context.rest = rest.into();
    loop {
        let result = (definition.handler)(&context).await;
        let Err(error) = result else { return result };
        if !interactive
            || !rest.is_empty()
            || (definition.action && head != "/proxy")
            || matches!(head, "/export" | "/plan")
        {
            return Err(error);
        }
        context.diagnostics.record(
            "error",
            "terminal.slash_failed",
            "Menu command failed",
            json!({"command":head,"error":error}).as_object().unwrap(),
        );
        if !super::menus::_style::menu_error(context.ui.as_ref(), context.settings.as_ref(), error)
            .await
        {
            return Ok(SlashResult::default());
        }
    }
}
