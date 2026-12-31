use crate::core::models::tools::ToolResult;
use regex::Regex;
use std::sync::LazyLock;

mod test_runs;



pub(crate) const TEST_REPORT: &str = "test_report";
type Optimizer = fn(&str, i64) -> Option<String>;
const OPTIMIZERS: &[(&str, Optimizer)] = &[(TEST_REPORT, test_runs::summarize)];

pub(crate) fn compact(output: &str, exit_code: i64) -> Option<(&'static str, String)> {
    static ANSI: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\x1b\[[0-?]*[ -/]*[@-~]").unwrap());

    if exit_code < 0 || output.starts_with("[cancelled by user]") {
        return None;
    }
    let plain = ANSI.replace_all(output, "");
    OPTIMIZERS
        .iter()
        .find_map(|&(kind, optimize)| optimize(&plain, exit_code).map(|summary| (kind, summary)))
}

pub(crate) fn prepare(result: &mut ToolResult) {
    if result.name != "shell" || result.full_content || result.model_output.is_some() {
        return;
    }
    if let Some((kind, summary)) = compact(&result.output, result.exit_code) {
        result.result_kind = kind.into();
        result.output = summary;
        result.model_output = Some(result.output.clone());
    }
}
