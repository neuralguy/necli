use crate::{
    core::models::tools::ToolResult,
    interfaces::shared::{
        formatting::{format_tokens, is_extended_whitespace},
        localization::format_duration,
    },
};

pub fn emit_tool_progress(name: &str, detail: &str, result: &ToolResult) {
    eprintln!("{}", tool_progress_line(name, detail, result));
}

pub fn tool_progress_line(name: &str, detail: &str, result: &ToolResult) -> String {
    let mut line = format!("· {name}");
    if !detail.is_empty() {
        line.push(' ');
        line.push_str(detail);
    }
    if result.status == "ok" {
        line.push_str(" ✓");
    } else {
        let error: String = result
            .output
            .split(is_extended_whitespace)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(160)
            .collect();
        line.push_str(" ✗");
        if !error.is_empty() {
            line.push_str(": ");
            line.push_str(&error);
        }
    }
    line
}

pub fn summary_line(
    duration: f64,
    model_calls: usize,
    tool_calls: usize,
    input_tokens: i64,
    output_tokens: i64,
    cache_read_tokens: i64,
) -> String {
    format!(
        "✓ Worked {} ⎿ {model_calls}⟳ · {tool_calls}⚒︎ · ♻{} ↑{} ↓{}",
        format_duration(duration, "en", false, false),
        format_tokens(cache_read_tokens),
        format_tokens(input_tokens - cache_read_tokens),
        format_tokens(output_tokens)
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compact_progress_and_totals() {
        let failed = ToolResult {
            status: "error".into(),
            output: " invalid \n\u{1d}path ".into(),
            ..Default::default()
        };
        assert_eq!(
            tool_progress_line("read", "file.txt", &failed),
            "· read file.txt ✗: invalid path"
        );
        assert_eq!(
            summary_line(61.0, 2, 1, 1_200, 100, 200),
            "✓ Worked 1m 1s ⎿ 2⟳ · 1⚒︎ · ♻200 ↑1.0K ↓100"
        );
    }
}
