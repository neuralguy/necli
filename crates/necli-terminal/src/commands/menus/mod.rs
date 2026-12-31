pub use necli_presentation::commands::menus::{
    _editor, agents, api, autoprune, display, helpers, insights_reports, lang, lsp, mcp,
    notifications, prompt, proxy, routers, sandbox, settings, web,
};

pub mod _style;
pub mod git;
pub mod help;
pub use necli_presentation::commands::menus::insights;
pub mod keybinds;
pub mod params;
pub mod permissions;
pub mod plugins;
pub mod skills;
pub mod stats;
pub mod statusline;
pub mod telegram;
pub mod themes;
pub mod tools;

use super::definitions::contracts::MenuPresentation;
use crate::{
    core::ports::settings::SettingsPort,
    ui::{
        overlay::Overlay,
        overlays::{ChoiceOverlay, ChoiceRequest},
    },
};
use std::sync::Arc;

pub fn render_menu(
    mut request: ChoiceRequest,
    presentation: MenuPresentation,
    settings: Arc<dyn SettingsPort>,
) -> Box<dyn Overlay + Send> {
    match presentation {
        MenuPresentation::Settings {
            active,
            destructive,
        } => Box::new(params::SettingsMenu::new(
            request,
            settings,
            active,
            destructive,
        )),
        MenuPresentation::Permissions { state } => {
            permissions::render(request, state, settings.as_ref())
        }
        MenuPresentation::Skills(details) => Box::new(skills::SkillsCatalog::new(request, details)),
        MenuPresentation::Live(card) => Box::new(telegram::LiveCatalog::new(card, request)),
        MenuPresentation::List {
            details,
            wrap_facts,
        } => Box::new(ChoiceOverlay::list_card(request, details, wrap_facts)),
        MenuPresentation::ExpandedList(details) => {
            Box::new(ChoiceOverlay::expanded_list_card(request, details))
        }
        MenuPresentation::Form(details) => Box::new(ChoiceOverlay::settings_form(request, details)),
        MenuPresentation::Marketplace(handoff) => {
            Box::new(plugins::MarketplaceCard::new(request, handoff))
        }
        MenuPresentation::Secondary(details) => {
            request.subtitle.clear();
            Box::new(ChoiceOverlay::detailed_card(request, details).with_facts_style("secondary"))
        }
        MenuPresentation::Danger => Box::new(ChoiceOverlay::danger_select(
            request,
            ChoiceOverlay::direct_select_footer(settings.as_ref()),
        )),
        MenuPresentation::Direct => {
            Box::new(ChoiceOverlay::direct_select(request, settings.as_ref()))
        }
    }
}
