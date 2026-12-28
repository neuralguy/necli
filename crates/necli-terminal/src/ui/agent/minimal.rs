use super::{tool_read_model::relative_display_path, working_view::style};
use crate::application::workspace_context::get_working_dir;
use crate::core::ports::settings::SettingsPort;
use indexmap::IndexMap;
use ratatui::text::Line;
use serde_json::Value;
use std::collections::HashSet;

pub(crate) fn enabled(settings: &dyn SettingsPort) -> bool {
    settings.get("display_minimal", Value::Null) == true
}

#[derive(Default)]
struct Calls {
    paths: HashSet<String>,
    count: usize,
    failed: usize,
    skipped: usize,
}

#[derive(Default)]
pub struct Summary(IndexMap<String, Calls>);

impl Summary {
    pub(super) fn add(&mut self, name: &str, path: Option<&str>, status: &str) {
        if name == "finish" {
            return;
        }
        let name = if name.is_empty() { "tool" } else { name };
        let calls = self
            .0
            .entry(name.replace(char::is_control, " "))
            .or_default();
        match status {
            "ok" => {
                if matches!(name, "create_file" | "patch_file" | "read") {
                    if let Some(path) = path.filter(|path| !path.is_empty()) {
                        let path =
                            relative_display_path(path, &get_working_dir().to_string_lossy());
                        if !calls.paths.insert(path) {
                            return;
                        }
                    }
                }
                calls.count += 1;
            }
            "skipped" => calls.skipped += 1,
            _ => calls.failed += 1,
        }
    }

    pub(super) fn rows(&self) -> Vec<Line<'static>> {
        let mut rows = Vec::new();
        for (name, calls) in &self.0 {
            let n = calls.count;
            if n > 0 {
                let text = match name.as_str() {
                    "create_file" | "patch_file" | "read" => {
                        let action = match name.as_str() {
                            "create_file" => "Created",
                            "patch_file" => "Patched",
                            _ => "Read",
                        };
                        if n == 1 {
                            let path = calls
                                .paths
                                .iter()
                                .next()
                                .map(String::as_str)
                                .unwrap_or("1 file");
                            format!("{action} {}", path.replace(char::is_control, " "))
                        } else {
                            format!("{action} {n} files")
                        }
                    }
                    "shell" if n == 1 => "Run 1 command".into(),
                    "shell" => format!("Run {n} commands"),
                    _ => {
                        let label = name.replace('_', " ");
                        let mut chars = label.chars();
                        let first = chars.next().unwrap_or_default().to_ascii_uppercase();
                        let unit = if n == 1 { "time" } else { "times" };
                        format!("{first}{} {n} {unit}", chars.as_str())
                    }
                };
                rows.push(Line::styled(text, style("secondary")));
            }
            if calls.failed > 0 {
                rows.push(Line::styled(
                    format!("{name}: {} failed", calls.failed),
                    style("error"),
                ));
            }
            if calls.skipped > 0 {
                rows.push(Line::styled(
                    format!("{name}: {} skipped", calls.skipped),
                    style("warning"),
                ));
            }
        }
        rows
    }
}
