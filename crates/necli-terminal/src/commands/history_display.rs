use crate::{
    application::sessions::service::SessionService,
    core::ports::{onboarding::OnboardingUi, settings::SettingsPort},
    interfaces::shared::localization::Localization,
};
use serde_json::json;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum HistoryStart {
    #[default]
    Full,
    Tail,
    None,
}

async fn history_choices(
    sessions: &SessionService,
    id: &str,
    settings: &dyn SettingsPort,
) -> Result<Option<(String, Vec<String>)>, String> {
    let sessions = sessions.clone();
    let id = id.to_owned();
    let size = tokio::task::spawn_blocking(move || sessions.history_size(&id))
        .await
        .map_err(|error| error.to_string())??;
    if size <= 1_000_000 {
        return Ok(None);
    }
    let localization = Localization::new(settings);
    let options = ["sh.history_tail", "sh.history_full", "sh.history_none"]
        .into_iter()
        .map(|key| localization.t(key, &Default::default()))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(Some((
        localization.t("sh.history_large", &Default::default())?,
        options,
    )))
}
fn selected(index: Option<usize>) -> HistoryStart {
    match index {
        Some(1) => HistoryStart::Full,
        Some(2) => HistoryStart::None,
        _ => HistoryStart::Tail,
    }
}

/// Determine replay scope from storage metadata without loading the chat.
pub async fn choose_history_start(
    sessions: &SessionService,
    id: &str,
    settings: &dyn SettingsPort,
    ui: &dyn OnboardingUi,
) -> Result<HistoryStart, String> {
    let Some((title, choices)) = history_choices(sessions, id, settings).await? else {
        return Ok(HistoryStart::Full);
    };
    let options = choices
        .into_iter()
        .map(|label| json!({"label":label}).as_object().unwrap().clone())
        .collect();
    Ok(selected(
        ui.select_menu(options, 0, &title)
            .await
            .and_then(|index| usize::try_from(index).ok()),
    ))
}

pub async fn choose_history_start_in_shell(
    sessions: &SessionService,
    id: &str,
    settings: &dyn SettingsPort,
    ui: &dyn super::definitions::contracts::CommandUi,
) -> Result<HistoryStart, String> {
    use super::definitions::contracts::MenuItem;
    let Some((title, choices)) = history_choices(sessions, id, settings).await? else {
        return Ok(HistoryStart::Full);
    };
    let options = choices.into_iter().map(MenuItem::label).collect();
    Ok(selected(
        ui.choose(title, String::new(), options, 0, false).await,
    ))
}
