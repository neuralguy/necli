//! Single authoritative built-in subagent capability matrix.
use crate::core::models::workspace::AgentPreset;

pub const ROLE_TOOLS: &[(&str, &[&str])] = &[
    ("scout", &["grep", "read", "web_search"]),
    (
        "implement",
        &[
            "grep",
            "read",
            "shell",
            "patch_file",
            "create_file",
            "expand_tool_result",
        ],
    ),
    ("verify", &["grep", "read", "shell", "expand_tool_result"]),
    ("merge", &["grep", "read", "patch_file", "shell"]),
];

pub fn role_has_tool(role: &str, name: &str, preset: Option<&AgentPreset>) -> bool {
    if let Some(tools) = preset.and_then(|p| p.tools.as_ref()) {
        return tools.iter().any(|tool| tool == name);
    }
    ROLE_TOOLS
        .iter()
        .any(|&(key, tools)| key == role && tools.contains(&name))
}

pub fn verification_check_tool(name: &str) -> bool {
    matches!(name, "grep" | "read" | "shell")
}
