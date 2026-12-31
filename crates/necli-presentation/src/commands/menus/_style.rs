use super::super::definitions::contracts::{
    localize, CardDetails, CommandUi, MenuItem, MenuPresentation,
};
use crate::core::ports::settings::SettingsPort;

pub(crate) async fn menu_error(
    ui: &dyn CommandUi,
    settings: &dyn SettingsPort,
    error: String,
) -> bool {
    ui.detailed_card(
        localize(settings, "common.error"),
        String::new(),
        vec![MenuItem::label(localize(settings, "common.ok"))],
        0,
        CardDetails {
            status: error,
            status_role: "error",
            ..Default::default()
        },
    )
    .await
    .is_some()
}

pub fn facts_line(parts: &[&str], settings: &dyn SettingsPort) -> String {
    let separator = settings.get("symbols.separator", " · ".into());
    parts
        .iter()
        .filter(|part| !part.is_empty())
        .copied()
        .collect::<Vec<_>>()
        .join(separator.as_str().unwrap_or(" · "))
}

pub struct MenuSpinner<'a>(&'a dyn CommandUi);
impl Drop for MenuSpinner<'_> {
    fn drop(&mut self) {
        self.0.dynamic_line("menu-wait", None);
    }
}
pub fn with_spinner(ui: &dyn CommandUi, label: String) -> MenuSpinner<'_> {
    ui.dynamic_line("menu-wait", Some(label));
    MenuSpinner(ui)
}

pub async fn confirm_delete(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(
        question,
        ["common.cancel", "common.yes_delete"],
        1,
        settings,
        ui,
    )
    .await
}

pub async fn confirm_reset(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(question, ["common.no", "common.yes"], 1, settings, ui).await
}

pub use self::danger_confirm_delete as confirm_server_delete;

pub async fn danger_confirm_delete(
    question: String,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    danger_confirmation(
        question,
        ["common.yes_delete", "common.cancel"],
        0,
        settings,
        ui,
    )
    .await
}

async fn danger_confirmation(
    question: String,
    keys: [&str; 2],
    approve: usize,
    settings: &dyn SettingsPort,
    ui: &dyn CommandUi,
) -> bool {
    let labels = keys.map(|key| MenuItem::label(localize(settings, key)));
    ui.choose_local(
        question,
        String::new(),
        labels.into(),
        1 - approve,
        false,
        MenuPresentation::Danger,
    )
    .await
        == Some(approve)
}

pub async fn list_card(
    ui: &dyn CommandUi,
    title: String,
    items: Vec<MenuItem>,
    selected: usize,
    details: CardDetails,
    wrap_facts: bool,
) -> Option<usize> {
    ui.choose_local(
        title,
        details.facts.join("\n"),
        items,
        selected,
        false,
        MenuPresentation::List {
            details,
            wrap_facts,
        },
    )
    .await
}
