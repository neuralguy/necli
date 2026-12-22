use super::{changes::changed_block, contracts::parse_scout_reference};
use crate::{
    application::splitlines,
    core::{
        models::{
            subagents::{SubagentResult, SubagentTask},
            tools::ToolCall,
        },
        ports::tools::ToolExecutor,
    },
};
use serde_json::json;
use std::{collections::HashSet, path::Path};

pub async fn expand_scout_ranges(
    text: &str,
    executor: &dyn ToolExecutor,
    working_directory: &Path,
) -> String {
    let mut parts = vec![];
    let mut section = "";
    for line in splitlines(text) {
        let heading = line
            .trim()
            .trim_start_matches('#')
            .trim()
            .trim_matches(['*', ':']);
        if matches!(heading, "FINDINGS" | "CODE" | "IMPORTS") {
            section = heading;
            parts.push(line.to_owned());
            continue;
        }
        let Some((filename, start, end)) =
            parse_scout_reference(line).filter(|_| section == "CODE")
        else {
            parts.push(line.to_owned());
            continue;
        };
        let header = format!("{filename} - {start}:{end}");
        let result = executor
            .execute(
                ToolCall {
                    command: format!("read {filename}"),
                    tool_name: "read".into(),
                    args: json!({"path":filename, "offset":start-1,"limit":end-start+1})
                        .as_object()
                        .unwrap()
                        .clone(),
                    ..Default::default()
                },
                working_directory,
            )
            .await;
        if result.status == "error" {
            parts.push(format!("{header}\n[source unavailable: {}]", result.output));
            continue;
        }
        let body = result
            .output
            .split_once('\n')
            .map(|(_, body)| body)
            .unwrap_or_default();
        let body = splitlines(body)
            .into_iter()
            .enumerate()
            .map(|(i, line)| {
                line.strip_prefix(&format!("{}: ", start + i))
                    .unwrap_or(line)
            })
            .collect::<Vec<_>>()
            .join("\n");
        let mut fence = "\x60".repeat(3);
        while body.contains(&fence) {
            fence.push('\x60');
        }
        parts.push(format!("{header}\n{fence}\n{body}\n{fence}"));
    }
    parts.join("\n")
}

pub fn _format_duration(seconds: f64) -> String {
    let minutes = (seconds as i64).div_euclid(60);
    let secs = (seconds as i64).rem_euclid(60);
    if minutes != 0 {
        format!("{minutes}m {secs}s")
    } else {
        format!("{secs}s")
    }
}
pub fn _format_tokens(tokens: i64) -> String {
    if tokens >= 1000 {
        format!("{}k", (tokens as f64 / 1000.).round_ties_even() as i64)
    } else {
        tokens.to_string()
    }
}
fn nonempty(s: &Option<String>) -> Option<&str> {
    s.as_deref().filter(|s| !s.is_empty())
}
pub fn _status_word(result: &SubagentResult) -> &'static str {
    if result.status == "skipped" {
        "skipped"
    } else if result.status != "ok" || nonempty(&result.error).is_some() {
        "failed"
    } else {
        "done"
    }
}
pub fn _git_lines(result: &SubagentResult) -> Vec<String> {
    let mut lines = vec![format!(
        "branch: {}",
        result.branch.as_deref().unwrap_or("None")
    )];
    if !result.has_changes {
        lines.push("no changes (nothing to merge)".into());
        return lines;
    }
    let error = nonempty(&result.error).is_some();
    if error && result.commits_count == 0 {
        lines.push("uncommitted changes kept for inspection".into());
        if let Some(path) = nonempty(&result.worktree_path) {
            lines.push(format!("worktree: {path}"));
        }
    } else if error {
        lines.push("partial implementation committed for verification".into());
    }
    let count = result.files_changed.len();
    if count > 0 {
        lines.push(format!("files ({count}):"));
        lines.extend(
            result
                .files_changed
                .iter()
                .take(30)
                .map(|p| format!("  {p}")),
        );
        if count > 30 {
            lines.push(format!("  ... +{} more", count - 30));
        }
    }
    if !result.diff_stat.is_empty() {
        lines.push(String::new());
        lines.push(result.diff_stat.clone());
    }
    if error {
        return lines;
    }
    if let Some(sha) = nonempty(&result.commit_sha) {
        lines.push(format!(
            "commit: {}",
            sha.chars().take(12).collect::<String>()
        ));
    }
    lines
}

pub fn format_subagent_block(result: &SubagentResult, name: Option<&str>) -> String {
    let worker = if result.label.is_empty() {
        name.filter(|s| !s.is_empty()).unwrap_or("worker")
    } else {
        &result.label
    };
    let model = if result.model_label.is_empty() {
        "n/a"
    } else {
        &result.model_label
    };
    let heading = format!(
        "{}. {worker} — {} (model {model}, {}, {} tokens)",
        result.task_index + 1,
        _status_word(result),
        _format_duration(result.elapsed),
        _format_tokens(result.tokens)
    );
    render_report(result, heading)
}

fn render_report(result: &SubagentResult, heading: String) -> String {
    let mut lines = vec![heading];
    if let Some(error) = nonempty(&result.error) {
        lines.push(format!("error: {error}"));
    }
    lines.push(result.response.trim().to_owned());
    if !result.changed_ranges.is_empty() {
        lines.push(changed_block(&result.changed_ranges));
    }
    if nonempty(&result.branch).is_some() {
        lines.push(String::new());
        lines.push("--- Git ---".into());
        lines.extend(_git_lines(result));
    }
    lines.join("\n")
}

pub(crate) fn model_report(result: &SubagentResult, requested_model: Option<&str>) -> String {
    let mut heading = _status_word(result).to_owned();
    if !result.model_label.is_empty() && requested_model != Some(result.model_label.as_str()) {
        heading.push_str(&format!(" (model {})", result.model_label));
    }
    heading.push_str(&format!(
        ", {}, {} tokens",
        _format_duration(result.elapsed),
        _format_tokens(result.tokens)
    ));
    render_report(result, heading)
}

pub fn format_subagent_results(
    results: &[SubagentResult],
    tasks: Option<&[SubagentTask]>,
) -> String {
    let Some(tasks) = tasks else {
        return results
            .iter()
            .map(|r| format_subagent_block(r, None))
            .collect::<Vec<_>>()
            .join("\n\n");
    };
    let predecessors: HashSet<_> = tasks
        .iter()
        .flat_map(|t| t.depends_on.iter().map(|n| n - 1))
        .collect();
    let mut blocks = vec![];
    for result in results {
        let index = result.task_index;
        let role = tasks[index as usize].role.as_str();
        if !predecessors.contains(&index)
            || role == "scout"
            || (role == "verify" && result.status != "ok")
        {
            blocks.push(format_subagent_block(result, Some(role)));
        }
    }
    blocks.join("\n\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn report_uses_even_rounding_and_short_commit() {
        let result = SubagentResult {
            elapsed: 129.8,
            tokens: 2500,
            branch: Some("topic".into()),
            has_changes: true,
            commit_sha: Some("0123456789abcdef".into()),
            ..Default::default()
        };
        assert_eq!(format_subagent_block(&result,None), "1. worker — done (model n/a, 2m 9s, 2k tokens)\n\n\n--- Git ---\nbranch: topic\ncommit: 0123456789ab");
    }
}
