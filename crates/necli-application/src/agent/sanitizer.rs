use regex::Regex;
use std::sync::OnceLock;

// Compile only the immutable, built-in expressions; don't recompile per chunk.
macro_rules! strip {
    ($source:expr, $pattern:literal, $replacement:literal) => {{
        static RE: OnceLock<Regex> = OnceLock::new();
        RE.get_or_init(|| Regex::new($pattern).unwrap())
            .replace_all($source, $replacement)
    }};
}

/// Remove echoed runtime tool-result envelopes from assistant text.
pub fn strip_fake_runtime_tool_results(text: &str) -> String {
    let result = strip!(
        text,
        r"(?is)<runtime_tool_results(?:_summary)?\b.*?</runtime_tool_results(?:_summary)?>",
        ""
    );
    strip!(&result, r"(?i)<runtime_tool_results_summary\b[^>]*/?>", "").into_owned()
}

/// Return assistant prose without provider and transport artifacts.
pub fn sanitize_response(text: &str) -> String {
    let result = strip_fake_runtime_tool_results(text);
    let result = strip!(
        &result,
        r"(?is)<tool_(?:result|output)\b[^>]*>.*?</tool_(?:result|output)>",
        ""
    );
    // Rust regex has no lookahead: capture and restore the first uppercase character.
    let result = strip!(
        &result,
        r"(?m)^[ \t]*(?:assistant|assistan|assista|assist|assis|assi|ass)([A-ZА-ЯЁ])",
        "$1"
    );
    let result = strip!(
        &result,
        r"(?i)</?(?:antml:)?(?:parameter|invoke|function_calls)(?:\s+[^>]*)?>",
        ""
    );
    let result = strip!(&result, r"(?s)<svg[^>]*>.*?</svg>", "");
    let result = strip!(
        &result,
        r"</?(?:div|span|pre|button|code|path|a|img|br|hr|p|ul|ol|li|table|tr|td|th|thead|tbody|h[1-6])\b[^>]*>",
        ""
    );
    let result = strip!(&result, r"\n{3,}", "\n\n");
    result.trim().to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn echo_removal_is_ordered_and_case_sensitive_for_html() {
        let input = "  assistaПривет!<TOOL_OUTPUT k='v'>\nno\n</tool_result>\n\n\nassistantOK<svg><path/></svg><BR>\n<div>assistant no</div>";
        assert_eq!(sanitize_response(input), "Привет!\n\nOK<BR>\nassistant no");
        assert_eq!(strip_fake_runtime_tool_results("a<RUNTIME_TOOL_RESULTS>hidden\n</runtime_tool_results_summary>b<runtime_tool_results_summary omitted='1'/>"), "ab");
        assert_eq!(
            sanitize_response("assistantnormal\nassistance\nassЁж"),
            "assistantnormal\nassistance\nЁж"
        );
    }
}
