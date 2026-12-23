//! Strict, deterministic gate for publishing an independently reviewed integration.
use super::contracts::validate_final_answer;
use indexmap::IndexMap;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

pub fn assess_integration_review(
    response: &str,
    criteria: &[(String, String)],
    observed_checks: i64,
) -> (bool, String) {
    let (verdict, _, reason) = assess_verification(response, criteria, observed_checks, true);
    (verdict == "pass", reason)
}

fn criterion(s: &str) -> &str {
    let s = s.trim();
    s.strip_suffix('.').unwrap_or(s)
}

pub fn assess_verification(
    response: &str,
    criteria: &[(String, String)],
    observed_checks: i64,
    execution_ok: bool,
) -> (&'static str, IndexMap<String, String>, String) {
    static HEADING: OnceLock<Regex> = OnceLock::new();
    static GOAL: OnceLock<Regex> = OnceLock::new();
    let heading = HEADING.get_or_init(|| Regex::new(r"^\s*(?:#{1,6}\s+)?\*\*?(CHECKED|GOAL|OUTSTANDING):?\*\*?\s*$|^\s*(?:#{1,6}\s+)?(CHECKED|GOAL|OUTSTANDING):?\s*$").unwrap());
    let goal = GOAL.get_or_init(|| {
        Regex::new(r"^\s*(?:[-*]\s*)?\[(\d+\.\d+)\]\s+(.+?)\s+-\s+(PASS|FAIL|✅|❌)\s*$").unwrap()
    });
    let expected: IndexMap<_, _> = criteria
        .iter()
        .map(|(key, text)| (key.clone(), criterion(text)))
        .collect();
    let ids: Vec<_> = expected.keys().cloned().collect();
    let mut issues = validate_final_answer(response, "verify", Some(&ids), false)
        .expect("verify is a known role");
    let mut sections: HashMap<&str, Vec<&str>> = HashMap::new();
    let mut current = None;
    for line in crate::application::splitlines(response) {
        if let Some(name) = heading
            .captures(line)
            .and_then(|c| c.get(1).or_else(|| c.get(2)))
        {
            let name = name.as_str();
            current = Some(name);
            sections.insert(name, vec![]);
        } else if let Some(name) = current {
            if !line.trim().is_empty() {
                sections.get_mut(name).unwrap().push(line.trim());
            }
        }
    }
    if observed_checks <= 0 {
        issues.push("no successful read/grep/shell check was observed by the runtime".into());
    }
    if sections
        .get("CHECKED")
        .into_iter()
        .flatten()
        .all(|s| matches!(s.to_lowercase().as_str(), "none" | "not checked" | "n/a"))
    {
        issues.push("CHECKED does not report any performed check".into());
    }
    let mut verdicts = HashMap::new();
    for &line in sections.get("GOAL").into_iter().flatten() {
        let Some(m) = goal.captures(line) else {
            issues.push(format!(
                "malformed GOAL entry: {}",
                line.chars().take(120).collect::<String>()
            ));
            continue;
        };
        let key = m.get(1).unwrap().as_str();
        let Some(original) = expected.get(key) else {
            continue;
        };
        if criterion(&m[2]) != *original {
            issues.push(format!("criterion [{key}] was changed in the report"));
        } else if matches!(&m[3], "FAIL" | "❌") {
            verdicts.insert(key, "fail");
            issues.push(format!("criterion [{key}] not accepted"));
        } else {
            verdicts.entry(key).or_insert("pass");
        }
    }
    if sections.get("OUTSTANDING").map(Vec::as_slice) != Some(&["none"][..]) {
        issues.push("OUTSTANDING is not exactly 'none'".into());
    }
    let verdict = if execution_ok && issues.is_empty() {
        "pass"
    } else {
        "fail"
    };
    let mut seen = HashSet::new();
    issues.retain(|item| seen.insert(item.clone()));
    let reason = if issues.is_empty() {
        "all integration criteria accepted".into()
    } else {
        issues.join("; ")
    };
    let result = expected
        .into_keys()
        .map(|k| {
            let status = verdicts.get(k.as_str()).copied().unwrap_or("fail");
            (k, status.to_owned())
        })
        .collect();
    (verdict, result, reason)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn criterion_text_and_performed_checks_are_required() {
        let criteria = vec![("1.1".into(), "Works.".into())];
        let report = "CHECKED\nlocal test\nGOAL\n- [1.1] Works - ✅\nOUTSTANDING\nnone";
        assert!(assess_integration_review(report, &criteria, 1).0);
        assert!(!assess_integration_review(report, &criteria, 0).0);
        let (v, by_id, reason) =
            assess_verification(&report.replace("Works", "Changed"), &criteria, 1, true);
        assert_eq!(
            (v, by_id["1.1"].as_str(), reason.as_str()),
            ("fail", "fail", "criterion [1.1] was changed in the report")
        );
        assert_eq!(assess_verification(report, &criteria, 1, false).0, "fail");
    }
}
