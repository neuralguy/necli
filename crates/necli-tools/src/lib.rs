#![deny(unsafe_code)]

use necli_application as application;
use necli_core as core;

mod infrastructure {
    pub use crate::tools;
    pub use necli_documents as documents;
    pub use necli_infra::{configuration, filesystem, persistence};
}

pub mod integrations;
pub mod tools;
pub mod workflow;
