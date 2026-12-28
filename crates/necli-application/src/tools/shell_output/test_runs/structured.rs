use super::{number, Report};
use roxmltree::Document;
use serde_json::Value;

pub(super) fn junit(text: &str) -> Option<Report> {
    let doc = Document::parse(text).ok()?;
    let root = doc.root_element();
    if !matches!(root.tag_name().name(), "testsuite" | "testsuites") {
        return None;
    }
    let mut report = Report::default();
    for case in root.descendants().filter(|n| n.has_tag_name("testcase")) {
        if let Some(error) = case
            .children()
            .find(|n| n.has_tag_name("failure") || n.has_tag_name("error"))
        {
            report.failed += 1;
            let mut name = case.attribute("name")?.to_owned();
            if let Some(class) = case.attribute("classname") {
                name = format!("{class}::{name}");
            }
            if let Some(file) = case.attribute("file") {
                name.push_str(&format!(" {file}"));
                if let Some(line) = case.attribute("line") {
                    name.push_str(&format!(":{line}"));
                }
            }
            if let Some(message) = error
                .attribute("message")
                .or_else(|| error.text())
                .and_then(|s| s.trim().lines().next())
            {
                name.push_str(&format!(" - {message}"));
            }
            report.failures.push(name);
        } else if case.children().any(|n| n.has_tag_name("skipped")) {
            report.skipped += 1;
        } else {
            report.passed += 1;
        }
    }
    let total = report.passed + report.failed + report.skipped;
    if total == 0
        || root
            .attribute("tests")
            .is_some_and(|s| number(s) != Some(total))
    {
        return None;
    }
    if let Some(failed) = root.attribute("failures") {
        if number(failed)? + number(root.attribute("errors").unwrap_or("0"))? != report.failed {
            return None;
        }
    }
    Some(report)
}

pub(super) fn json(text: &str) -> Option<Report> {
    if text.contains("\"numTotalTests\"") {
        let value: Value = serde_json::from_str(text).ok()?;
        let mut report = Report::default();
        let passed = value["numPassedTests"].as_u64()?;
        let failed = value["numFailedTests"].as_u64()?;
        let skipped = value["numTotalTests"]
            .as_u64()?
            .checked_sub(passed)?
            .checked_sub(failed)?;
        report.add(passed, failed, skipped);
        for file in value["testResults"].as_array()? {
            let before = report.failures.len();
            for test in file["assertionResults"].as_array()? {
                if test["status"] == "failed" {
                    let mut name =
                        format!("{}: {}", file["name"].as_str()?, test["fullName"].as_str()?);
                    if let Some(reason) = test["failureMessages"][0]
                        .as_str()
                        .and_then(|s| s.lines().next())
                    {
                        name.push_str(&format!(" - {reason}"));
                    }
                    report.failures.push(name);
                }
            }
            if file["status"] == "failed" && report.failures.len() == before {
                return None;
            }
        }
        if report.failures.len() as u64 != failed {
            return None;
        }
        return Some(report);
    }
    if !text.contains("\"Action\":") || !text.contains("\"Package\":") {
        return None;
    }
    let mut report = Report::default();
    let mut finished = false;
    for line in text.lines() {
        let event: Value = serde_json::from_str(line).ok()?;
        let action = event["Action"].as_str()?;
        let package = event["Package"].as_str()?;
        match (action, event["Test"].as_str()) {
            ("pass", Some(_)) => report.passed += 1,
            ("skip", Some(_)) => report.skipped += 1,
            ("fail", Some(name)) => {
                report.failed += 1;
                report.failures.push(format!("{package}: {name}"));
            }
            ("pass" | "fail" | "skip", None) => finished = true,
            ("output" | "start" | "run" | "pause" | "cont" | "bench", _) => {}
            _ => return None,
        }
    }
    (finished && report.passed + report.failed + report.skipped > 0).then_some(report)
}
