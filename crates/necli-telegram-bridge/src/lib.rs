#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;

mod interfaces {
    pub use necli_presentation as shared;
}

mod infrastructure {
    pub use necli_infra::configuration;
    pub use necli_tools::{integrations, tools};
}

pub mod agent_settings;
pub mod attachments;
pub mod background_views;
pub mod bridge;
pub mod callbacks;
pub mod commands;
pub mod composition;
pub mod constants;
pub mod credentials;
pub mod event_mirror;
pub mod frontend;
pub mod input;
pub mod integration_settings;
pub mod keyboards;
pub mod menu_helpers;
pub mod menu_state;
pub mod model_settings;
pub mod models_menu;
pub mod parameters;
pub mod permissions;
pub mod plugin_settings;
pub mod poll;
pub mod pool_menu;
pub mod presenter;
pub mod projection;
pub mod provider_models;
pub mod providers;
pub mod remote_control;
mod request;
pub mod rich_delivery;
pub mod rich_format;
pub mod rich_input;
pub mod routers_menu;
pub mod session_history;
pub mod sessions_menu;
pub mod settings_panel;
pub mod skill_settings;
mod statistics;
pub mod status;
pub mod subagent_views;
pub mod task_preview;
pub mod tool_settings;
pub mod topics;
mod transport;
mod updates;
pub mod view_helpers;
