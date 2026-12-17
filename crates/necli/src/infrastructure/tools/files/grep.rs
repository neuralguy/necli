use crate::{
    application::workspace_context::{checked_path, resolve_path},
    core::models::{
        agent::AgentMode,
        effects::ResourceEffect,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
    },
    infrastructure::{
        filesystem::policy::is_ignored_dir,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use fancy_regex::{Regex, RegexBuilder};
use glob::{MatchOptions, Pattern};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{self, BufRead, BufReader},
    path::{Path, PathBuf},
    sync::LazyLock,
};
use unicode_casefold::UnicodeCaseFold;

fn walk_visible(
    root: &Path,
    dir: &Path,
    visit: &mut impl FnMut(PathBuf, PathBuf) -> bool,
    scan: &impl Fn(&Path),
) -> bool {
    if checked_path(dir).is_err() {
        return true;
    }
    scan(dir);
    let Ok(entries) = fs::read_dir(dir) else {
        return true;
    };
    let mut directories = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.starts_with('.') || is_ignored_dir(&name) {
            continue;
        }
        let path = entry.path();
        if let Ok(kind) = entry.file_type() {
            if kind.is_dir() {
                directories.push(path);
                continue;
            }
            if let Ok(target) = checked_path(&path) {
                if target.is_file()
                    && !visit(target, path.strip_prefix(root).unwrap_or(&path).to_owned())
                {
                    return false;
                }
            }
        }
    }
    for dir in directories {
        if !walk_visible(root, &dir, visit, scan) {
            return false;
        }
    }
    true
}

fn visible_files(
    root: &Path,
    mut visit: impl FnMut(PathBuf, PathBuf) -> bool,
    scan: &impl Fn(&Path),
) {
    if root.is_file() {
        let name = root.file_name().unwrap_or_default();
        visit(root.to_owned(), PathBuf::from(name));
    } else {
        walk_visible(root, root, &mut visit, scan);
    }
}

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let path = call.args.get("path").and_then(Value::as_str).unwrap_or(".");
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Searches filesystem content".into()],
        },
        operation: "grep".into(),
        resources: vec![path.into()],
        parameters: json!({"path":path}).as_object().unwrap().clone(),
        ..Default::default()
    }
}

/// Detect ambiguous set syntax before the Rust engine interprets it as an
/// extended character class. Treat these warnings as tool errors.
fn check_sets(pattern: &str) -> Result<(), String> {
    let mut chars = pattern.chars().enumerate().peekable();
    let mut class = None;
    while let Some((index, c)) = chars.next() {
        if c == '\\' {
            chars.next();
            continue;
        }
        if let Some((start, negated)) = class {
            if index == start + 1 && c == '[' {
                return Err(format!("Possible nested set at position {index}"));
            }
            if c == ']' && index > start + 1 && !(index == start + 2 && negated) {
                class = None;
                continue;
            }
            if chars.peek().is_some_and(|(_, next)| *next == c) && index > start + 1 {
                let operator = match c {
                    '&' => "intersection",
                    '|' => "union",
                    '~' => "symmetric difference",
                    '-' => "difference",
                    _ => "",
                };
                if !operator.is_empty() {
                    return Err(format!("Possible set {operator} at position {index}"));
                }
            }
        } else if c == '[' {
            class = Some((index, chars.peek().is_some_and(|(_, next)| *next == '^')));
        }
    }
    if let Some((index, _)) = class {
        return Err(format!("unterminated character set at position {index}"));
    }
    Ok(())
}

fn compile(pattern: &str, case_sensitive: bool) -> Result<Regex, String> {
    check_sets(pattern)?;
    let mut builder = RegexBuilder::new(pattern);
    builder.case_insensitive(!case_sensitive);
    builder.build().map_err(|e| e.to_string())
}

// Treat adjacent stars as one ordinary wildcard, not a path-aware "**".
// An unclosed bracket is a literal, not an error.
fn include_pattern(mask: &str) -> Option<Pattern> {
    let folded: String = mask.replace('\\', "/").case_fold().collect();
    if !folded.contains("**") && !folded.contains('[') {
        return Pattern::new(&folded).ok();
    }
    let mut pattern = String::with_capacity(folded.len());
    let mut rest = folded.as_str();
    let mut classes = true;
    while let Some(c) = rest.chars().next() {
        rest = &rest[c.len_utf8()..];
        match c {
            '*' => {
                pattern.push('*');
                rest = rest.trim_start_matches('*');
            }
            '[' => {
                let body = rest.strip_prefix('!').unwrap_or(rest);
                let body = body.strip_prefix(']').unwrap_or(body);
                if let Some((_, tail)) = classes.then(|| body.split_once(']')).flatten() {
                    pattern.push('[');
                    pattern.push_str(&rest[..rest.len() - tail.len()]);
                    rest = tail;
                } else {
                    classes = false;
                    pattern.push_str("[[]");
                }
            }
            _ => pattern.push(c),
        }
    }
    Pattern::new(&pattern).ok()
}

fn find_lines(reader: impl BufRead, regex: &Regex, limit: usize) -> io::Result<Vec<String>> {
    let mut output = Vec::new();
    let mut number = 0usize;
    super::lines::visit_source_lines(reader, false, |line| {
        number += 1;
        if regex.is_match(line).unwrap_or(false) {
            output.push(format!("  {number}: {line}"));
        }
        output.len() < limit
    })?;
    Ok(output)
}

pub fn execute_grep(call: &ToolCall) -> Result<ToolResult, String> {
    execute_grep_with(
        call,
        |_| {},
        |path| Ok(Box::new(BufReader::new(File::open(path)?))),
    )
}

/// Invocation-owned input hooks, preserving the ordinary search implementation.
pub fn execute_grep_with(
    call: &ToolCall,
    scan: impl Fn(&Path),
    open: impl Fn(&Path) -> io::Result<Box<dyn BufRead>>,
) -> Result<ToolResult, String> {
    let args = &call.args;
    let path_arg = args.get("path").and_then(Value::as_str).unwrap_or(".");
    let root = resolve_path(path_arg, None).map_err(|e| e.to_string())?;
    let command = format!("grep {path_arg}");
    let failed = |output| ToolResult {
        name: "grep".into(),
        status: "error".into(),
        command: command.clone(),
        exit_code: 1,
        output,
        ..Default::default()
    };
    if !root.is_dir() && !root.is_file() {
        return Ok(failed(format!(
            "Search path is not a file or directory: {path_arg}"
        )));
    }
    let include: Vec<&str> = match args.get("include") {
        Some(Value::String(mask)) => vec![mask],
        Some(Value::Array(masks)) => masks.iter().filter_map(Value::as_str).collect(),
        _ => vec![],
    };
    let masks = include
        .iter()
        .filter_map(|s| include_pattern(s))
        .collect::<Vec<_>>();
    let regex = match args
        .get("pattern")
        .and_then(Value::as_str)
        .map(|p| {
            compile(
                p,
                args.get("case_sensitive")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            )
        })
        .transpose()
    {
        Ok(regex) => regex,
        Err(error) => return Ok(failed(format!("Invalid regular expression: {error}"))),
    };
    let limit = args
        .get("max_results")
        .and_then(Value::as_u64)
        .unwrap_or(100)
        .max(1) as usize;
    let mut file_matches = Vec::new();
    let mut listing = Vec::new();
    let mut count = 0;
    visible_files(
        &root,
        |path, relative| {
            let relative = relative
                .to_string_lossy()
                .replace(std::path::MAIN_SEPARATOR, "/");
            if !include.is_empty() {
                let folded = relative.case_fold().collect::<String>();
                if !masks.iter().any(|mask| {
                    mask.matches_with(
                        &folded,
                        MatchOptions {
                            case_sensitive: true,
                            require_literal_separator: false,
                            require_literal_leading_dot: false,
                        },
                    )
                }) {
                    return true;
                }
            }
            if let Some(regex) = &regex {
                if let Ok(lines) = open(&path)
                    .and_then(|reader| find_lines(reader, regex, limit.saturating_sub(count)))
                {
                    count += lines.len();
                    if !lines.is_empty() {
                        file_matches.push((relative, lines));
                    }
                }
                count < limit
            } else {
                listing.push(relative);
                listing.len() < limit
            }
        },
        &scan,
    );
    let effects = vec![ResourceEffect {
        kind: "read".into(),
        resource: path_arg.into(),
        metadata: json!({"resource_type":"filesystem"})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    }];
    let (matches, summary, files) = if regex.is_none() {
        (listing.len(), format!("{} file(s)", listing.len()), listing)
    } else {
        let mut blocks = Vec::new();
        for (relative, lines) in file_matches {
            if !blocks.is_empty() {
                blocks.push(String::new());
            }
            blocks.push(format!("{relative}:"));
            blocks.extend(lines);
        }
        (count, format!("{count} matches"), blocks)
    };
    let output = if matches == 0 {
        "No matches found".into()
    } else {
        format!(
            "{summary}{}:\n{}",
            if matches >= limit { " (limited)" } else { "" },
            files.join("\n")
        )
    };
    Ok(ToolResult {
        name: "grep".into(),
        status: "ok".into(),
        output,
        command,
        result_kind: "search_results".into(),
        data: [
            ("matches".into(), Value::from(matches)),
            (
                "files".into(),
                Value::Array(files.into_iter().map(Value::String).collect()),
            ),
        ]
        .into_iter()
        .collect(),
        effects,
        ..Default::default()
    })
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(ToolDescriptor{
    name:"grep".into(),
    description:"Search file contents by pattern or list files by include glob. Supply pattern, include, or both. Directory searches are recursive and skip hidden directories, dependencies, caches, and build output".into(),
    input_schema:json!({"type":"object","properties":{
        "pattern":{"type":"string","description":"Regular expression to find in file contents"},
        "path":{"type":"string","description":"File or directory to search","default":"."},
        "include":{"oneOf":[{"type":"string"},{"type":"array","minItems":1,"items":{"type":"string"}}],"description":"File glob(s), such as '*.py' or 'src/**/*.ts'. This can also specify a file path"},
        "case_sensitive":{"type":"boolean","description":"Match case exactly","default":false},
        "max_results":{"type":"integer","minimum":1,"maximum":200,"description":"Maximum results","default":100}
        },"anyOf":[{"required":["pattern"]},{"required":["include"]}],"additionalProperties":false}).as_object().unwrap().clone(),
    policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Planning,AgentMode::Swarm].into_iter().collect(),
        scheduling:"parallel_safe".into(),stream_phase:"inline".into(),read_only:true,
        allowed_roles:["implement","scout","verify","merge"].into_iter().map(str::to_owned).collect(),..Default::default()},
    category:"files".into(),result_kind:"search_results".into(),nonblank_arguments:["pattern","path","include"].into_iter().map(str::to_owned).collect(),
    ..Default::default()
},ToolHandler::sync(execute_grep),assess_permission)
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn include_uses_fnmatch_not_globstar_semantics() {
        for (mask, path, expected) in [
            ("src/**/*.rs", "src/lib.rs", false),
            (r"src\**\*.RS", "src/lib/mod.rs", true),
            ("a**b.rs", "ab.rs", true),
            ("a***b.rs", "a/nested/b.rs", true),
            ("file[.rs", "file[.rs", true),
            ("a[!x]b.rs", "ayb.rs", true),
            ("a[]*]b.rs", "a]b.rs", true),
            ("a[]*]b.rs", "a*b.rs", true),
        ] {
            let pattern = include_pattern(mask).unwrap();
            assert_eq!(pattern.matches(path), expected, "{mask} against {path}");
        }
    }

    #[test]
    fn class_check_tracks_negation_and_escaped_brackets() {
        for pattern in [r"[^a]", r"[^]]", r"[a][b][c]", r"[\]]", r"\[literal\]"] {
            check_sets(pattern).unwrap();
        }
        assert_eq!(
            check_sets("[^]").unwrap_err(),
            "unterminated character set at position 0"
        );
    }
}
