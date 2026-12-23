use crate::infrastructure::tools::{
    finish, plan, poll,
    runtime::{
        catalog::{RegisteredTool, ToolRegistry},
        expand_result,
    },
    search_sessions, shell, skill_tool, tasks,
};
use std::sync::Arc;

/// Create a registry with compact schemas for the native built-in tools.
pub fn create_builtin_tool_registry() -> Arc<ToolRegistry> {
    let registry = Arc::new(ToolRegistry::new());
    let builtin: &[&RegisteredTool] = &[
        &shell::TOOL,
        &crate::infrastructure::tools::files::read::TOOL,
        &crate::infrastructure::tools::files::grep::TOOL,
        &crate::infrastructure::tools::files::create_file::TOOL,
        &crate::infrastructure::tools::files::patch::TOOL,
        &crate::infrastructure::tools::web::web_search::TOOL,
        &crate::infrastructure::tools::web::web_fetch::TOOL,
        &crate::infrastructure::tools::subagent::TOOL,
        &crate::infrastructure::tools::workflow::TOOL,
        &poll::TOOL,
        &plan::TOOL,
        &skill_tool::TOOL,
        &crate::infrastructure::tools::files::docx_tool::TOOL,
        &crate::infrastructure::tools::files::pptx_tool::TOOL,
        &crate::infrastructure::tools::files::pdf_tool::TOOL,
        &expand_result::TOOL,
        &tasks::TOOL,
        &finish::TOOL,
        &crate::infrastructure::tools::compress_history::TOOL,
        &search_sessions::TOOL,
    ];
    for &tool in builtin {
        let mut tool = tool.clone();
        tool.descriptor.compact_model_schema = true;
        registry.register(tool);
    }
    registry
}
