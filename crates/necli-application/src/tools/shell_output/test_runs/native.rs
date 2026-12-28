use super::{number, Report};

pub(super) fn libtest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    let mut failures: Vec<String> = Vec::new();
    let mut details = std::collections::HashMap::new();
    let mut listing = false;
    let mut scope = None;
    let mut running = false;
    let mut captured = None;
    let mut reason = false;
    for raw in text.lines() {
        let line = raw.trim();
        if let Some(name) = line.strip_prefix("---- ").and_then(|s| s.strip_suffix(" stdout ----")) {
            captured = Some(name);
            listing = false;
            reason = false;
        } else if let Some(name) = captured.filter(|_| line != "failures:" && !line.starts_with("test result: ")) {
            let detail = details.entry(name).or_insert_with(String::new);
            if let Some((_, location)) = line.split_once("panicked at ") {
                detail.push_str(&format!(" at {}", location.trim_end_matches(':')));
                reason = line.ends_with(':');
            } else if (reason || line.starts_with("Error: ")) && !line.is_empty() && line != "stack backtrace:" {
                detail.push_str(&format!(" - {line}"));
                reason = false;
            } else if line.starts_with("left: ") || line.starts_with("right: ") {
                detail.push_str(&format!(" {line}"));
            }
        } else if re!(r"^running \d+ tests?$").is_match(line) {
            if running {
                return None;
            }
            running = true;
        } else if let Some(c) = re!(r"^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored; \d+ measured; \d+ filtered out; finished in [\d.]+s$").captures(line) {
            let failed = number(&c[3])?;
            if failed != failures.len() as u64 || (failed > 0) != (&c[1] == "FAILED") {
                return None;
            }
            report.add(number(&c[2])?, failed, number(&c[4])?);
            for mut failure in failures.drain(..) {
                if let Some(detail) = details.remove(failure.as_str()) {
                    failure.push_str(&detail);
                }
                report.failures.push(match scope {
                    Some(target) => format!("{target}: {failure}"),
                    None => failure,
                });
            }
            details.clear();
            found = true;
            listing = false;
            scope = None;
            captured = None;
            running = false;
        } else if let Some(name) = line.strip_prefix("test ").and_then(|s| s.strip_suffix(" ... FAILED")) {
            failures.push(name.to_owned());
        } else if line == "failures:" {
            captured = None;
            listing = true;
        } else if listing && raw.starts_with("    ") && !line.is_empty() {
            if !failures.iter().any(|name| name == line) {
                failures.push(line.to_owned());
            }
        } else if let Some(target) = line.strip_prefix("Running ").filter(|s| s.ends_with(')')) {
            scope = target.split(" (").next();
        } else if let Some(target) = line.strip_prefix("Doc-tests ") {
            scope = Some(target);
        } else {
            if !line.is_empty() {
                listing = false;
            }
        }
    }
    (found && !running && failures.is_empty()).then_some(report)
}

pub(super) fn nextest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for line in text.lines() {
        if let Some(c) = re!(r"^FAIL\s+\[[^]]+\] (.+)$").captures(line.trim()) {
            if !report.failures.iter().any(|name| name == &c[1]) {
                report.failures.push(c[1].to_owned());
            }
        } else if let Some(c) = re!(r"^Summary \[[^]]+\] (\d+) tests? run: (\d+) passed(?: \([^)]*\))?(?:, (\d+) failed)?, (\d+) skipped$").captures(line.trim()) {
            let passed = number(&c[2])?;
            let failed = number(c.get(3).map_or("0", |m| m.as_str()))?;
            if passed + failed != number(&c[1])? {
                return None;
            }
            report.add(passed, failed, number(&c[4])?);
            found = true;
        }
    }
    found.then_some(report)
}

pub(super) fn go_packages(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut cases = Vec::new();
    for line in text.lines() {
        if let Some(c) = re!(r"^(ok|FAIL)\s+(\S+)\s+(?:[\d.]+s|\(cached\))$").captures(line) {
            if &c[1] == "ok" {
                report.passed += 1;
            } else {
                report.failed += 1;
                if cases.is_empty() {
                    report.failures.push(c[2].to_owned());
                } else {
                    report
                        .failures
                        .extend(cases.drain(..).map(|name| format!("{}: {name}", &c[2])));
                }
            }
        } else if let Some(name) = line.trim().strip_prefix("--- FAIL: ") {
            cases.push(name.split_whitespace().next()?);
        }
    }
    Some(report)
}

pub(super) fn go(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut runs = 0;
    let mut failures = Vec::new();
    let mut packages = 0;
    for line in text.lines().map(str::trim) {
        if line.starts_with("=== RUN   ") {
            runs += 1;
        } else if let Some(c) = re!(r"^--- (PASS|SKIP|FAIL): (\S+) \([\d.]+s\)$").captures(line) {
            match &c[1] {
                "PASS" => report.passed += 1,
                "SKIP" => report.skipped += 1,
                _ => {
                    report.failed += 1;
                    failures.push(c[2].to_owned());
                }
            }
        } else if let Some(c) =
            re!(r"^(?:ok|FAIL)\s+(\S+)\s+(?:[\d.]+s|\(cached\))$").captures(line)
        {
            packages += 1;
            report
                .failures
                .extend(failures.drain(..).map(|name| format!("{}: {name}", &c[1])));
        }
    }
    (packages > 0
        && runs > 0
        && runs == report.passed + report.failed + report.skipped
        && failures.is_empty())
    .then_some(report)
}

pub(super) fn gtest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) =
            re!(r"^\[  (PASSED|FAILED)  \] (\d+) tests?\b|^\[  (SKIPPED) \] (\d+) tests?\b")
                .captures(line)
        {
            if c.get(3).is_some() {
                report.skipped += number(&c[4])?;
            } else if &c[1] == "PASSED" {
                report.passed += number(&c[2])?;
                found = true;
            } else {
                report.failed += number(&c[2])?;
            }
        } else if let Some(name) = line.strip_prefix("[  FAILED  ] ") {
            if !name.ends_with(" ms)") {
                report.failures.push(name.to_owned());
            }
        }
    }
    (found && report.failed == report.failures.len() as u64).then_some(report)
}

pub(super) fn ctest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) = re!(r"^\d+% tests passed, (\d+) tests failed out of (\d+)$").captures(line)
        {
            if found {
                return None;
            }
            report.failed = number(&c[1])?;
            report.passed = number(&c[2])?.checked_sub(report.failed)?;
            found = true;
        } else if re!(r"^\d+/\d+ Test\s+#\d+: .+ (?:Passed|\*+Skipped)\s+[\d.]+ sec$")
            .is_match(line)
        {
            report.skipped += u64::from(line.contains("***Skipped"));
        } else if let Some(c) = re!(r"^\d+/\d+ Test\s+#\d+: (.+?)\s+\.+\s*\*+(Failed|Timeout|Exception.*?)(?:\s+[\d.]+ sec)?$").captures(line) {
            report.failures.push(format!("{} - {}", &c[1], &c[2]));
        }
    }
    if report.failures.is_empty() && report.failed > 0 {
        for line in text.lines() {
            if let Some(c) = re!(r"^\s*\d+ - (.+) \((?:Failed|Timeout|SEGFAULT)\)$").captures(line)
            {
                report.failures.push(c[1].to_owned());
            }
        }
    }
    report.passed = report.passed.checked_sub(report.skipped)?;
    found.then_some(report)
}

pub(super) fn catch(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for raw in text.lines() {
        let line = raw.trim().trim_start_matches("[doctest] ");
        if let Some(fields) = line.strip_prefix("test cases:") {
            let mut fields = fields.split('|');
            let total = number(fields.next()?.trim())?;
            let mut run = Report::default();
            for field in fields {
                let (n, label) = field.trim().split_once(' ')?;
                match label.trim() {
                    "passed" => run.passed = number(n)?,
                    "failed" => run.failed = number(n)?,
                    "skipped" => run.skipped = number(n)?,
                    _ => return None,
                }
            }
            if total != run.passed + run.failed && total != run.passed + run.failed + run.skipped {
                return None;
            }
            report.add(run.passed, run.failed, run.skipped);
            found = true;
        } else if let Some(name) = line
            .strip_suffix(": FAILED")
            .or_else(|| line.strip_prefix("TEST CASE: "))
        {
            report.failures.push(name.trim().to_owned());
        }
    }
    found.then_some(report)
}
