use super::super::definitions::contracts::{CommandUi, MenuItem};
use crate::interfaces::shared::localization::Localization;

pub async fn lang_interactive(
    ui: &dyn CommandUi,
    localization: &Localization<'_>,
) -> Result<(), String> {
    loop {
        let current = localization.get_lang();
        let active = crate::interfaces::cli::ui::configuration::legacy_read::current_ui_settings()
            .get("menu_icons.back", "◄".into());
        let supported = ["en", "ru"];
        let selected = supported
            .iter()
            .position(|code| *code == current)
            .unwrap_or_default();
        let items = supported
            .iter()
            .map(|code| MenuItem {
                label: (*code).into(),
                hint: (*code).into(),
                value: if *code == current {
                    active.as_str().unwrap_or("◄").to_owned()
                } else {
                    String::new()
                },
            })
            .collect();
        let title = localization.t("lang.subtitle", &Default::default())?;
        let Some(code) = ui
            .choose_compact(title, String::new(), items, selected, false)
            .await
            .and_then(|choice| supported.get(choice))
        else {
            return Ok(());
        };
        if *code != current {
            localization.set_lang(code)?;
        }
    }
}
