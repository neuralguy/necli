use super::{named_counts, number, Report};

pub(super) fn pytest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut found = false;
    for raw in text.lines() {
        let line = raw.trim().trim_matches('=').trim();
        if let Some(c) =
            re!(r"^(\d+ [a-z]+(?:, \d+ [a-z]+)*) in [\d.]+s(?: \([\d:]+\))?$").captures(line)
        {
            let run = named_counts(&c[1])?;
            if run.passed + run.failed + run.skipped == 0 {
                return None;
            }
            report.add(run.passed, run.failed, run.skipped);
            found = true;
        } else if let Some(name) = line
            .strip_prefix("FAILED ")
            .or_else(|| line.strip_prefix("ERROR "))
        {
            if !name.contains(".py") {
                continue;
            }
            report.failures.push(name.to_owned());
        }
    }
    if report.failed != report.failures.len() as u64 {
        return None;
    }
    found.then_some(report)
}

pub(super) fn unittest(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut total = None;
    let mut found = false;
    for line in text.lines().map(str::trim) {
        if let Some(c) = re!(r"^Ran (\d+) tests? in [\d.]+s$").captures(line) {
            total = Some(number(&c[1])?);
        } else if let Some(c) = re!(r"^(OK|FAILED)(?: \((.+)\))?$").captures(line) {
            let mut failed = 0;
            let mut skipped = 0;
            if let Some(fields) = c.get(2) {
                for field in fields.as_str().split(", ") {
                    let (key, value) = field.split_once('=')?;
                    match key {
                        "failures" | "errors" | "unexpected successes" => failed += number(value)?,
                        "skipped" | "expected failures" => skipped += number(value)?,
                        _ => return None,
                    }
                }
            }
            if (&c[1] == "FAILED") != (failed > 0) {
                return None;
            }
            report.total(total.take()?, failed, skipped)?;
            found = true;
        } else if let Some(c) = re!(r"^(?:FAIL|ERROR|UNEXPECTED SUCCESS): (.+)$").captures(line) {
            report.failures.push(c[1].to_owned());
        } else if line.contains("Error:") || line.contains("Exception:") {
            report.reason(line);
        }
    }
    (found && total.is_none() && report.failed == report.failures.len() as u64).then_some(report)
}
