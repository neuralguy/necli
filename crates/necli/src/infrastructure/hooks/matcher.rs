use crate::core::{
    model_mapper::{value_text, truthy},
    models::primitives::JsonMap,
};
use regex::Regex;
use serde_json::Value;
use std::sync::LazyLock;

static RULE_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^\s*([A-Za-z_*][\w*]*)\s*(?:\(([^)]*)\))?\s*$").unwrap());

fn fnmatch(name: &str, pat: &str) -> bool {
    #[cfg(windows)]
    let (normalized_name, normalized_pat) = (
        name.to_lowercase().replace('/', "\\"),
        pat.to_lowercase().replace('/', "\\"),
    );
    #[cfg(windows)]
    let (name, pat) = (normalized_name.as_str(), normalized_pat.as_str());
    // Treat adjacent stars as one; '/' and '.' have no special meaning.
    let mut pattern = String::new();
    for c in pat.chars() {
        if c != '*' || !pattern.ends_with('*') {
            pattern.push(c);
        }
    }
    glob::Pattern::new(&pattern)
        .map(|p| p.matches(name))
        .unwrap_or_else(|_| name == pat)
}

pub fn matcher_matches(matcher: &str, tool_name: &str) -> bool {
    let matcher = matcher.trim();
    if matches!(matcher, "" | "*") {
        return true;
    }
    if matcher.contains('|') {
        return matcher.split('|').any(|p| matcher_matches(p, tool_name));
    }
    fnmatch(tool_name, matcher)
}

fn _arg_haystack(tool_input: Option<&JsonMap>) -> Vec<String> {
    let Some(input) = tool_input else {
        return Vec::new();
    };
    let mut args = Vec::new();
    for key in [
        "command",
        "path",
        "file",
        "file_path",
        "target",
        "url",
        "query",
        "name",
    ] {
        if let Some(value) = input
            .get(key)
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            args.push(value.to_owned());
        }
    }
    if let Some(paths) = input.get("paths").and_then(Value::as_array) {
        args.extend(paths.iter().filter(|v| truthy(v)).map(value_text));
    }
    args
}

pub fn if_matches(rule: Option<&str>, tool_name: &str, tool_input: Option<&JsonMap>) -> bool {
    let Some(rule) = rule.map(str::trim).filter(|s| !s.is_empty()) else {
        return true;
    };
    let Some(parsed) = RULE_RE.captures(rule) else {
        return false;
    };
    let tool = &parsed[1];
    if tool != "*" && tool != tool_name && !fnmatch(tool_name, tool) {
        return false;
    }
    let Some(pattern) = parsed
        .get(2)
        .map(|m| m.as_str().trim())
        .filter(|p| !matches!(*p, "" | "*"))
    else {
        return true;
    };
    _arg_haystack(tool_input)
        .iter()
        .any(|s| fnmatch(s, pattern) || s.contains(pattern))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn inclusion_globs_and_substrings() {
        let obj = json!({"paths":["src/path/file.txt", "notes.md"],"query":"the needle"});
        assert!(matcher_matches("run | read*", "read_file"));
        assert!(if_matches(
            Some("read*(src/*.txt)"),
            "read_file",
            obj.as_object()
        ));
        assert!(if_matches(Some("*(needle)"), "read_file", obj.as_object()));
        assert!(!if_matches(
            Some("read_file(x))"),
            "read_file",
            obj.as_object()
        ));
        assert!(!if_matches(
            Some("read_file(secret)"),
            "read_file",
            obj.as_object()
        ));
    }
}
