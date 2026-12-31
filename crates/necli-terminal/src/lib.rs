#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;
use necli_resources as resources;

mod interfaces {
    pub use crate as cli;
    pub use necli_presentation as shared;
    pub use necli_telegram_bridge as telegram;
}

mod infrastructure {
    pub use necli_infra::{clipboard, configuration, latex, persistence};
    pub use necli_tools::tools;
}

pub mod commands;
pub mod ui;
