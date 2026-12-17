//! Format tool argument titles and bounded previews without changing requests.
use crate::core::{
    model_mapper::{value_text, truthy},
    models::primitives::JsonMap,
};
use serde_json::Value;
use std::path::{Component, Path, PathBuf};
pub fn tool_title_arg(name: &str) -> Option<&'static str> {
    Some(match name {
        "web_fetch" => "urls",
        "web_search" => "queries",
        "search_sessions" => "query",
        "skill" => "name",
        "poll" => "question",
        "subagent" => "role",
        "workflow" => "workflow",
        "expand_tool_result" | "tasks" => "id",
        "read" | "docx" => "path",
        _ => return None,
    })
}
pub fn compact_content(text: &str, head: usize, tail: usize) -> String {
    let lines = text.split('\n').collect::<Vec<_>>();
    let total = lines.len();
    if total <= head.saturating_add(tail).saturating_add(2) {
        return text.into();
    }
    format!(
        "{}\n\n… {} lines\n\n{}",
        lines[..head].join("\n"),
        total - head - tail,
        lines[total - tail..].join("\n")
    )
}
fn normalize(path: &Path) -> PathBuf {
    let mut result = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                result.pop();
            }
            value => result.push(value.as_os_str()),
        }
    }
    result
}
/// Inject the filesystem's relative-path derivation for fallible consumers.
/// A path outside the project remains absolute, never a chain of "..".
pub fn try_relative_display_path_with(
    path: &str,
    workdir: &str,
    derive: impl FnOnce(&Path, &Path) -> std::io::Result<PathBuf>,
) -> std::io::Result<String> {
    let source = Path::new(path);
    if !source.is_absolute() {
        return Ok(path.to_owned());
    }
    let relative = derive(source, Path::new(workdir))?;
    Ok(if relative.starts_with("..") {
        path.to_owned()
    } else if relative.as_os_str().is_empty() {
        ".".into()
    } else {
        relative.to_string_lossy().into_owned()
    })
}
pub fn relative_display_path(path: &str, workdir: &str) -> String {
    try_relative_display_path_with(path, workdir, |source, base| {
        let base = normalize(&std::path::absolute(base)?);
        let source = normalize(source);
        Ok(source
            .strip_prefix(base)
            .map(Path::to_owned)
            .unwrap_or(source))
    })
    .unwrap_or_else(|_| path.to_owned())
}
pub fn format_path_for_title(
    path: &Value,
    workdir: &str,
    pluralize: impl Fn(usize, &str, &str) -> String,
) -> String {
    let display = |v: &Value| {
        if let Some(arg) = v.get("path") {
            if !truthy(arg) {
                return String::new();
            }
            return relative_display_path(&value_text(arg), workdir);
        }
        if !v.is_object() && !truthy(v) {
            return String::new();
        }
        relative_display_path(&value_text(v), workdir)
    };
    if let Some(items) = path.as_array() {
        let mut names = items
            .iter()
            .map(display)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>();
        match names.len() {
            0 => String::new(),
            1 => names.pop().unwrap(),
            n => format!("{n} {}", pluralize(n, "file", "files")),
        }
    } else {
        display(path)
    }
}
pub fn compact_display_value(value: &str, expanded: bool, head: usize, tail: usize) -> String {
    if expanded {
        value.into()
    } else {
        compact_content(value, head, tail)
    }
}
pub(super) fn dedent(text: &str) -> String {
    let mut margin = None::<&str>;
    for line in text.split('\n') {
        let rest = line.trim_start_matches([' ', '\t']);
        if rest.is_empty() {
            continue;
        }
        let indent = &line[..line.len() - rest.len()];
        let n = margin.map_or(indent.len(), |prior| {
            prior
                .bytes()
                .zip(indent.bytes())
                .take_while(|(a, b)| a == b)
                .count()
        });
        margin = Some(&indent[..n]);
    }
    text.split('\n')
        .map(|line| {
            if line.trim_matches([' ', '\t']).is_empty() {
                ""
            } else {
                line.strip_prefix(margin.unwrap_or_default())
                    .unwrap_or(line)
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}
pub fn prepare_display_args(args: &JsonMap, expanded: bool, head: usize, tail: usize) -> JsonMap {
    let mut display = args.clone();
    if let Some(value) = display.get_mut("b64") {
        let n = match value {
            Value::String(s) => s.chars().count(),
            Value::Array(v) => v.len(),
            Value::Object(v) => v.len(),
            _ => 0,
        };
        *value = Value::String(format!("({n} chars base64)"));
    }
    if let Some(Value::String(text)) = display.get_mut("content") {
        *text = compact_display_value(text, expanded, head, tail);
    }
    if let Some(Value::Array(patches)) = display.get_mut("patches") {
        for patch in patches {
            for key in ["find", "replace"] {
                if let Some(Value::String(text)) = patch.get_mut(key) {
                    *text = compact_display_value(&dedent(text), expanded, head, tail);
                }
            }
        }
    }
    display
}
