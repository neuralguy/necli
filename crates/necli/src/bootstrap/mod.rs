pub use necli_runtime::{
    container, context_pruning, frontend, integrations, lifecycle, model_invocation, model_routes,
    model_selection, observability, planning, presets, prompts, providers, resources, run_tools,
    session, skills, subagents, tool_registry, workspace,
};

pub use necli_presentation::commands::{insights, settings_menu};
pub mod headless_root;
pub mod interactive_bootstrap;
pub mod messenger_root;
pub mod process;
pub mod telegram_frontend;
pub mod telegram_root;
pub mod terminal_actions;
pub mod terminal_entry;
pub mod terminal_launcher;
pub mod terminal_root;
pub mod terminal_shell;
