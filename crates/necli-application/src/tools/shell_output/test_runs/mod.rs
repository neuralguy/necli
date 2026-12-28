use std::borrow::Cow;

macro_rules! re {
    ($pattern:literal) => {{
        static PATTERN: std::sync::LazyLock<regex::Regex> =
            std::sync::LazyLock::new(|| regex::Regex::new($pattern).unwrap());
        &*PATTERN
    }};
}

mod native;
mod python;
mod reporters;
mod structured;
mod tap;

#[derive(Default)]
struct Report {
    passed: u64,
    failed: u64,
    skipped: u64,
    failures: Vec<String>,
}

impl Report {
    fn add(&mut self, passed: u64, failed: u64, skipped: u64) {
        self.passed += passed;
        self.failed += failed;
        self.skipped += skipped;
    }

    fn total(&mut self, total: u64, failed: u64, skipped: u64) -> Option<()> {
        self.add(total.checked_sub(failed + skipped)?, failed, skipped);
        Some(())
    }

    fn reason(&mut self, line: &str) {
        if let Some(name) = self.failures.last_mut() {
            if !name.contains(" - ") {
                name.push_str(" - ");
                name.push_str(line);
            }
        }
    }

    fn render(self, exit_code: i64) -> Option<String> {
        if self.failed == 0 && exit_code != 0 {
            return None;
        }
        let mut text = format!(
            "{} passed, {} failed, {} skipped",
            self.passed, self.failed, self.skipped
        );
        for failure in self.failures {
            let line = failure.split_whitespace().collect::<Vec<_>>().join(" ");
            let line = line
                .char_indices()
                .nth(320)
                .map_or(line.as_str(), |(end, _)| &line[..end]);
            if text.len() + line.len() + "\nFAILED ".len() > crate::agent::messages::DEFAULT_MAX_LEN
            {
                break;
            }
            text.push_str("\nFAILED ");
            text.push_str(line);
        }
        Some(text)
    }
}

fn number(text: &str) -> Option<u64> {
    text.parse::<u32>().ok().map(u64::from)
}

fn named_counts(text: &str) -> Option<Report> {
    let mut report = Report::default();
    for field in text.split([',', '|']) {
        let (count, label) = field.trim().split_once(' ')?;
        let count = number(count)?;
        match label {
            "passed" | "passing" => report.passed += count,
            "failed" | "failing" | "error" | "errors" => report.failed += count,
            "skipped" | "pending" | "todo" | "ignored" | "xfailed" => report.skipped += count,
            "total" => {
                if count != report.passed + report.failed + report.skipped {
                    return None;
                }
            }
            "deselected" | "warning" | "warnings" => {}
            _ => return None,
        }
    }
    Some(report)
}

pub(super) fn summarize(raw: &str, exit_code: i64) -> Option<String> {
    if !re!(r"(?i)\b(?:tests?|testcase|passed|passing|failed|failures?|skipped|examples?|runs?|tap|action|numTotalTests)\b|(?:^|\n)(?:1\.\.[0-9]|(?:ok|fail)\s+\S+\s+)").is_match(raw) && !raw.contains("=== RUN   ") {
        return None;
    }
    let text = if raw.contains("[stderr] ") {
        Cow::Owned(raw.replace("[stderr] ", ""))
    } else {
        Cow::Borrowed(raw)
    };
    if re!(r"(?m)^(?:\[hook\] |error: could not compile|error\[E\d+\]|fatal:)").is_match(&text) {
        return None;
    }
    let trimmed = text.trim();
    if trimmed.starts_with('<') && trimmed.contains("<testcase") {
        return structured::junit(trimmed)?.render(exit_code);
    }
    if trimmed.starts_with('{')
        && (text.contains("\"numTotalTests\"") || text.contains("\"Action\":"))
    {
        return structured::json(trimmed)?.render(exit_code);
    }
    let parse: fn(&str) -> Option<Report> = if text.contains("test result: ") {
        native::libtest
    } else if text.contains("TAP version ") || re!(r"(?m)^1\.\.\d+\s*(?:#.*)?$").is_match(&text) {
        tap::parse
    } else if text.contains("[  PASSED  ]") || text.contains("[  FAILED  ]") {
        native::gtest
    } else if text.contains("tests passed, ") && text.contains("tests failed out of") {
        native::ctest
    } else if text.contains("test cases:") {
        native::catch
    } else if text.contains("=== RUN   ") {
        native::go
    } else if re!(r"(?m)^(?:ok|FAIL)\s+\S+\s+(?:[\d.]+s|\(cached\))$").is_match(&text) {
        return Some(format!(
            "Packages: {}",
            native::go_packages(&text)?.render(exit_code)?
        ));
    } else if text.contains("Summary [") && text.contains(" run:") {
        native::nextest
    } else if re!(r"(?m)^Ran \d+ tests? in ").is_match(&text) {
        python::unittest
    } else if text.contains("test session starts")
        || re!(r"(?m)\d+ (?:passed|failed|skipped|warnings?|errors?|xfailed|deselected) in [\d.]+s")
            .is_match(&text)
    {
        python::pytest
    } else {
        reporters::detect(&text)?
    };
    parse(&text)?.render(exit_code)
}
