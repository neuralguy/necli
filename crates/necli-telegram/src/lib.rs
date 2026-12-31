#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;

mod interfaces {
    pub use necli_presentation as shared;
}

pub use necli_telegram_bridge::*;
pub mod command;
pub mod session;
