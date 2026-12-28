use super::{named_counts, number, Report};

type Parser = fn(&str) -> Option<Report>;

pub(super) fn detect(text: &str) -> Option<Parser> {
    if re!(r"(?m)^\s*Tests:\s+\d+ .+ total\s*$|^\s*Tests\s+\d+ .+ \(\d+\)\s*$").is_match(text) {
        Some(jest)
    } else if text.contains("ℹ tests ") {
        Some(node)
    } else if re!(r"(?m)^\s*(?:\d+ passing \(|Running \d+ tests? using \d+ workers?)").is_match(text) {
        Some(browser)
    } else if text.contains("] Tests run: ") {
        Some(surefire)
    } else if re!(r"(?m)^\s*(?:(?:Passed!|Failed!)\s*- Failed:|\d+ tests? completed|\d+ examples?, \d+ failures?|\d+ (?:runs?|tests?), \d+ assertions?|OK \(\d+ tests?, \d+ assertions?|Tests: \d+, Assertions: )").is_match(text) {
        Some(totals)
    } else {
        None
    }
}

fn jest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    let mut file = "";
    for line in text.lines().map(str::trim) {
        let run = if let Some(fields) = line
            .strip_prefix("Tests:")
            .filter(|s| s.ends_with(" total"))
        {
            named_counts(fields)?
        } else if let Some(c) = re!(r"^Tests\s+(\d+ .+) \((\d+)\)$").captures(line) {
            let run = named_counts(&c[1])?;
            if number(&c[2])? != run.passed + run.failed + run.skipped {
                return None;
            }
            run
        } else {
            if let Some(name) = line.strip_prefix("FAIL ").map(str::trim) {
                if name.contains(" > ") {
                    report.failures.push(name.to_owned());
                } else {
                    file = name;
                }
            } else if let Some(name) = line.strip_prefix("● ") {
                report.failures.push(if file.is_empty() {
                    name.to_owned()
                } else {
                    format!("{file}: {name}")
                });
            } else if line.contains("Error:") || line.starts_with("Expected:") {
                report.reason(line);
            }
            continue;
        };
        report.add(run.passed, run.failed, run.skipped);
        found = true;
    }
    if report.failed > 0 && report.failures.is_empty() && !file.is_empty() {
        report.failures.push(file.to_owned());
    }
    found.then_some(report)
}

fn node(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut total = None;
    let mut location = None;
    for line in text.lines().map(str::trim) {
        if let Some(count) = line.strip_prefix("ℹ tests ") {
            total = Some(number(count)?);
        } else if let Some(c) = re!(r"^ℹ (pass|fail|skipped|todo|cancelled) (\d+)$").captures(line)
        {
            match &c[1] {
                "pass" => report.passed += number(&c[2])?,
                "fail" => report.failed += number(&c[2])?,
                "cancelled" if number(&c[2])? > 0 => return None,
                _ => report.skipped += number(&c[2])?,
            }
        } else if line == "✖ failing tests:" {
            report.failures.clear();
        } else if let Some(path) = line.strip_prefix("test at ") {
            location = Some(path);
        } else if let Some(name) = line.strip_prefix("✖ ") {
            let name = re!(r" \([\d.]+ms\)$").replace(name, "");
            report.failures.push(match location.take() {
                Some(path) => format!("{name} at {path}"),
                None => name.into_owned(),
            });
        } else if line.contains("Error:") || line.starts_with("AssertionError ") {
            report.reason(line);
        }
    }
    (total? == report.passed + report.failed + report.skipped).then_some(report)
}

fn browser(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    let mut total = None;
    let mut listing = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) = re!(r"^Running (\d+) tests? using \d+ workers?$").captures(line) {
            total = Some(number(&c[1])?);
        } else if let Some(c) = re!(r"^(\d+) (passing|passed|failed|skipped|flaky|pending|failing)(?: \([\d.]+(?:ms|s|m)\))?$").captures(line) {
            listing = matches!(&c[2], "failed" | "failing");
            match &c[2] {
                "passed" | "passing" | "flaky" => report.passed += number(&c[1])?,
                "failed" | "failing" => report.failed += number(&c[1])?,
                _ => report.skipped += number(&c[1])?,
            }
            found = true;
        } else if listing && total.is_some() && line.contains('›') {
            report.failures.push(line.to_owned());
        } else if listing && total.is_none() {
            if let Some(c) = re!(r"^\d+\) (.+)$").captures(line) {
                report.failures.push(c[1].to_owned());
            } else if line.contains("Error") {
                report.reason(line);
            }
        }
    }
    (found && total.is_none_or(|n| n == report.passed + report.failed + report.skipped))
        .then_some(report)
}

fn surefire(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) = re!(r"^\[(?:INFO|ERROR|WARNING)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)$").captures(line) {
            report.total(number(&c[1])?, number(&c[2])? + number(&c[3])?, number(&c[4])?)?;
            found = true;
        } else if let Some(c) = re!(r"^\[ERROR\]\s+([\w.$]+:\d+.*)$").captures(line) {
            report.failures.push(c[1].to_owned());
        }
    }
    found.then_some(report)
}

fn totals(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) = re!(r"^(?:Passed!|Failed!)\s*- Failed:\s*(\d+), Passed:\s*(\d+), Skipped:\s*(\d+), Total:\s*(\d+)(?:,.*)?$").captures(line) {
            let (failed, passed, skipped) = (number(&c[1])?, number(&c[2])?, number(&c[3])?);
            if failed + passed + skipped != number(&c[4])? {
                return None;
            }
            report.add(passed, failed, skipped);
        } else if let Some(c) = re!(r"^(\d+) tests? completed(?:, (\d+) failed)?(?:, (\d+) skipped)?$").captures(line) {
            report.total(number(&c[1])?, number(c.get(2).map_or("0", |m| m.as_str()))?, number(c.get(3).map_or("0", |m| m.as_str()))?)?;
        } else if let Some(c) = re!(r"^(\d+) examples?, (\d+) failures?(?:, (\d+) pending)?$").captures(line) {
            report.total(number(&c[1])?, number(&c[2])?, number(c.get(3).map_or("0", |m| m.as_str()))?)?;
        } else if let Some(c) = re!(r"^(\d+) (?:runs?|tests?), \d+ assertions?, (\d+) failures?, (\d+) errors?, (\d+) skips?$").captures(line) {
            report.total(number(&c[1])?, number(&c[2])? + number(&c[3])?, number(&c[4])?)?;
        } else if let Some(c) = re!(r"^OK \((\d+) tests?, \d+ assertions?\)$").captures(line) {
            report.passed += number(&c[1])?;
        } else if let Some(c) = re!(r"^Tests: (\d+), Assertions: \d+((?:, (?:Errors|Failures|Skipped|Incomplete): \d+)+)\.$").captures(line) {
            let mut failed = 0;
            let mut skipped = 0;
            for field in c[2].split(", ").skip(1) {
                let (key, n) = field.split_once(": ")?;
                match key {
                    "Failures" | "Errors" => failed += number(n)?,
                    _ => skipped += number(n)?,
                }
            }
            report.total(number(&c[1])?, failed, skipped)?;
        } else {
            if let Some(name) = line.strip_suffix(" FAILED").or_else(|| line.strip_prefix("rspec ")) {
                report.failures.push(name.to_owned());
            } else if let Some(c) = re!(r"^(?:Failed (.+?) \[[^]]+\]|\d+\) (.+::.+)|([\w:]+#\S+ .+))$").captures(line) {
                report.failures.push(c.iter().skip(1).flatten().next()?.as_str().to_owned());
            } else if line.starts_with("Expected:") || line.contains("Error:") || line.starts_with("Failed asserting") {
                report.reason(line);
            }
            continue;
        }
        found = true;
    }
    found.then_some(report)
}
