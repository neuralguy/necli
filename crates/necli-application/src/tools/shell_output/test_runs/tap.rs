use super::{number, Report};

pub(super) fn parse(text: &str) -> Option<Report> {
    let mut report = Report::default();
    let mut plan = None;
    let mut diagnostic = false;
    let mut last_failure = false;
    let mut node = [None; 6];
    for raw in text.lines() {
        let line = raw.trim();
        if line.starts_with("Bail out!") {
            return None;
        }
        if diagnostic {
            if line == "..." {
                diagnostic = false;
            } else if last_failure {
                if let Some((key, value)) = line.split_once(": ") {
                    if matches!(
                        key,
                        "location" | "file" | "line" | "error" | "message" | "expected" | "actual"
                    ) {
                        let name = report.failures.last_mut()?;
                        name.push_str(&format!(" {key}: {value}"));
                    }
                }
            }
        } else if line == "---" && raw.starts_with(' ') {
            diagnostic = true;
        } else if let Some(c) = re!(r"^1\.\.(\d+)(?:\s+#.*)?$").captures(raw) {
            if plan.replace(number(&c[1])?).is_some() {
                return None;
            }
        } else if let Some(c) = re!(r"^(not ok|ok)(?: (\d+))?(?:\s+-?\s*(.*))?$").captures(line) {
            let name = c.get(3).map_or("", |m| m.as_str());
            let skip = re!(r"(?i)#\s*(?:SKIP|TODO)\b").is_match(name);
            last_failure = !skip && &c[1] == "not ok";
            if !raw.starts_with(' ') {
                if let Some(n) = c.get(2) {
                    if number(n.as_str())? != report.passed + report.failed + report.skipped + 1 {
                        return None;
                    }
                }
                if skip {
                    report.skipped += 1;
                } else if last_failure {
                    report.failed += 1;
                } else {
                    report.passed += 1;
                }
            }
            if last_failure {
                report
                    .failures
                    .push(if name.is_empty() { line } else { name }.to_owned());
            }
        } else if let Some(c) =
            re!(r"^# (tests|pass|fail|skipped|todo|cancelled) (\d+)$").captures(raw)
        {
            let index = ["tests", "pass", "fail", "skipped", "todo", "cancelled"]
                .iter()
                .position(|key| *key == &c[1])?;
            node[index] = Some(number(&c[2])?);
        }
    }
    if diagnostic || plan? != report.passed + report.failed + report.skipped {
        return None;
    }
    if let [Some(total), Some(passed), Some(failed), Some(skipped), Some(todo), Some(cancelled)] =
        node
    {
        if cancelled > 0
            || total != passed + failed + skipped + todo
            || (failed == 0) != report.failures.is_empty()
        {
            return None;
        }
        report.passed = passed;
        report.failed = failed;
        report.skipped = skipped + todo;
    }
    Some(report)
}
