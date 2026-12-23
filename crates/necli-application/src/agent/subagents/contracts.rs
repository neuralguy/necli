//! Final-answer contracts and bounded continuation for auxiliary model sessions.
use regex::Regex;
use std::collections::HashMap;
use std::sync::OnceLock;

pub const ROLE_HEADINGS: &[(&str, &[&str])] = &[
    ("scout", &["FINDINGS"]),
    ("implement", &["IMPLEMENTATION", "CHANGED", "VERIFICATION"]),
    ("verify", &["CHECKED", "GOAL", "OUTSTANDING"]),
    ("merge", &[]),
];

pub fn parse_scout_reference(line: &str) -> Option<(&str, usize, usize)> {
    let (filename, location) = line.rsplit_once(" - ")?;
    let (start, end) = location.split_once(':')?;
    if filename.is_empty() || !start.bytes().chain(end.bytes()).all(|b| b.is_ascii_digit()) {
        return None;
    }
    let first = start.parse().ok()?;
    let last = end.parse().ok()?;
    (first >= 1 && last >= first).then_some((filename, first, last))
}

fn sections<'a>(answer: &'a str, headings: &[&str]) -> HashMap<&'a str, Vec<&'a str>> {
    static HEADING: OnceLock<Regex> = OnceLock::new();
    let heading = HEADING.get_or_init(|| {
        Regex::new(
            r"^\s*(?:#{1,6}\s+)?(?:\*\*([A-Z][A-Z0-9_ ]*):?\*\*|([A-Z][A-Z0-9_ ]*))\s*:?\s*$",
        )
        .unwrap()
    });
    let mut result: HashMap<_, Vec<_>> = HashMap::new();
    let mut current = None;
    for line in crate::application::splitlines(answer) {
        let name = heading
            .captures(line)
            .and_then(|c| c.get(1).or_else(|| c.get(2)))
            .map(|m| m.as_str().trim())
            .filter(|s| headings.contains(s));
        if let Some(name) = name {
            current = Some(name);
            result.entry(name).or_default();
        } else if let Some(name) = current {
            result.entry(name).or_default().push(line);
        }
    }
    result
}

pub fn required_headings(role: &str, code: bool) -> Result<&'static [&'static str], String> {
    if role == "scout" && code {
        return Ok(&["FINDINGS", "CODE", "IMPORTS"]);
    }
    ROLE_HEADINGS
        .iter()
        .find_map(|&(key, headings)| (role == key).then_some(headings))
        .ok_or_else(|| format!("Unknown role: {role}"))
}

/// Check section structure and exact GOAL coverage; do not infer semantic correctness.
pub fn validate_final_answer(
    answer: &str,
    role: &str,
    goal_ids: Option<&[String]>,
    code: bool,
) -> Result<Vec<String>, String> {
    let required = required_headings(role, code)?;
    if required.is_empty() {
        return Ok(vec![]);
    }
    let sections = sections(answer, required);
    let mut issues = Vec::new();
    for &header in required {
        if !sections.contains_key(header) {
            issues.push(format!("missing heading {header}"));
        }
    }
    if role == "scout" {
        for &line in sections.get("CODE").into_iter().flatten() {
            if !line.trim().is_empty() && parse_scout_reference(line).is_none() {
                issues.push(format!("CODE requires path - N:M without prose: {line}"));
            }
        }
    }
    if let ("verify", Some(expected), Some(lines)) = (role, goal_ids, sections.get("GOAL")) {
        static GOAL_ID: OnceLock<Regex> = OnceLock::new();
        let re =
            GOAL_ID.get_or_init(|| Regex::new(r"^\s*(?:[-*]\s*)?\[(\d+\.\d+)\](?:\s|$)").unwrap());
        let actual: Vec<_> = lines
            .iter()
            .filter_map(|s| re.captures(s).map(|c| c[1].to_owned()))
            .collect();
        let mut a = actual.clone();
        let mut b = expected.to_vec();
        a.sort();
        b.sort();
        if a != b {
            let missing: Vec<_> = expected
                .iter()
                .filter(|x| !actual.contains(x))
                .map(|x| format!("[{x}]"))
                .collect();
            let extra: Vec<_> = actual
                .iter()
                .filter(|x| !expected.contains(x) || actual.iter().filter(|y| y == x).count() > 1)
                .map(|x| format!("[{x}]"))
                .collect();
            let mut details = Vec::new();
            if !missing.is_empty() {
                details.push(format!("missing {}", missing.join(", ")));
            }
            if !extra.is_empty() {
                details.push(format!("unexpected/duplicate {}", extra.join(", ")));
            }
            if details.is_empty() {
                details.push("criterion count mismatch".into());
            }
            issues.push(format!("GOAL criteria: {}", details.join("; ")));
        }
    }
    Ok(issues)
}

#[derive(Debug, Clone, Default)]
pub struct FinalAnswerGuard {
    pub role: String,
    pub goal_ids: Option<Vec<String>>,
    pub code: bool,
    pub pending_message: Option<String>,
}

impl FinalAnswerGuard {
    pub fn should_continue(&mut self, text: &str, called_tools: bool) -> Result<bool, String> {
        self.pending_message = None;
        if called_tools {
            return Ok(true);
        }
        let issues = validate_final_answer(text, &self.role, self.goal_ids.as_deref(), self.code)?;
        if issues.is_empty() {
            return Ok(false);
        }
        let required = required_headings(&self.role, self.code)?;
        self.pending_message = Some(format!(
            "Continue the task with the appropriate tool call, or return your final answer in the required format. Required standalone headings: {}. Format warnings: {}",
            required.join(", "), issues.join("; ")
        ));
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scout_ranges_and_recovery() {
        assert_eq!(parse_scout_reference("a - b - 1:5"), Some(("a - b", 1, 5)));
        for s in ["a - 0:1", "a - 2:1", "a - +2:3", "a - 2:3x", " - 1:2"] {
            assert_eq!(parse_scout_reference(s), None);
        }
        let mut guard = FinalAnswerGuard {
            role: "scout".into(),
            code: true,
            ..Default::default()
        };
        assert!(guard
            .should_continue("FINDINGS\n**CODE**\nOops", false)
            .unwrap());
        assert!(guard
            .pending_message
            .unwrap()
            .contains("missing heading IMPORTS; CODE requires path - N:M without prose: Oops"));
        guard.pending_message = None;
        assert!(!guard
            .should_continue("## FINDINGS\n**CODE:**\na - 2:2\nIMPORTS:", false)
            .unwrap());
        assert!(guard.pending_message.is_none());
    }
    #[test]
    fn duplicate_goal_ids_are_reported_in_original_order() {
        let ids = vec!["1.1".into(), "1.2".into()];
        let issues = validate_final_answer(
            "CHECKED\nGOAL\n* [1.1]\n[1.1] twice\nOUTSTANDING",
            "verify",
            Some(&ids),
            false,
        )
        .unwrap();
        assert_eq!(
            issues,
            vec!["GOAL criteria: missing [1.2]; unexpected/duplicate [1.1], [1.1]"]
        );
    }
}
