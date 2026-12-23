#![deny(unsafe_code)]

use crate as infrastructure;
use necli_application as application;
use necli_core as core;

pub mod configuration;
pub mod persistence;

pub mod filesystem;

pub mod presets;

pub mod plugins;
pub mod skills;

pub mod hooks;

pub mod git;
pub mod latex;
pub mod model_catalog;
pub mod observability;
pub mod pricing;
pub mod session;
pub mod shell_process;
pub mod subagents;
pub mod workspace;

pub mod audio_capture;
pub mod clipboard;
pub mod desktop;
pub mod update;
