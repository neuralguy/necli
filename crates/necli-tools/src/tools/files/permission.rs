use crate::{
    application::workspace_context::{get_working_dir, resolve_non_strict, resolve_path},
    core::models::permission::RiskAssessment,
};
use std::path::Path;
use unicode_casefold::UnicodeCaseFold;

pub fn assess_write_paths(paths: &[&str], facts: &[&str]) -> RiskAssessment {
    let result = |level: &str| RiskAssessment {
        level: level.into(),
        facts: facts.iter().map(|s| (*s).into()).collect(),
    };
    let cwd = get_working_dir();
    let working_directory = resolve_non_strict(&cwd).unwrap_or(cwd);
    for path in paths {
        let win = path.replace('/', "\\");
        let parts = win
            .split('\\')
            .filter(|s| !s.is_empty())
            .map(|s| s.case_fold().collect::<String>())
            .collect::<Vec<_>>();
        let parts = if parts.first().is_some_and(|s| s.ends_with(':')) {
            &parts[1..]
        } else {
            &parts
        };
        if parts.last().is_some_and(|s| s == ".env") || parts.iter().any(|s| s == ".ssh") {
            return result("destructive");
        }
        if parts.first().is_some_and(|s| {
            matches!(
                s.as_str(),
                "windows"
                    | "program files"
                    | "program files (x86)"
                    | "programdata"
                    | "system volume information"
            )
        }) {
            return result("destructive");
        }
        let resolved = match resolve_path(path, None)
            .ok()
            .and_then(|p| resolve_non_strict(&p).ok())
        {
            Some(resolved) => resolved,
            None => return result("destructive"),
        };
        if [
            "/etc", "/usr", "/bin", "/sbin", "/boot", "/lib", "/var/lib", "/System", "/Library",
            "/Windows",
        ]
        .iter()
        .any(|prefix| resolved.starts_with(Path::new(prefix)))
        {
            return result("destructive");
        }
        if !resolved.starts_with(&working_directory) {
            return result("destructive");
        }
        let sep = std::path::MAIN_SEPARATOR;
        if resolved
            .to_string_lossy()
            .contains(&format!("{sep}.ssh{sep}"))
            || resolved.to_string_lossy().ends_with("/.env")
        {
            return result("destructive");
        }
    }
    result("tool")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::workspace_context::use_working_dir;
    #[test]
    fn distinguishes_workspace_paths_and_sensitive_system_targets() {
        let dir = tempfile::tempdir().unwrap();
        use_working_dir(dir.path(), || {
            assert_eq!(
                assess_write_paths(&["text.txt"], &["Writes file content"]).level,
                "tool"
            );
            for path in [
                "../other",
                ".env",
                ".ssh/key",
                "C:\\Windows\\system.ini",
                "/usr/bin/example",
            ] {
                assert_eq!(assess_write_paths(&[path], &[]).level, "destructive");
            }
        });
    }
}
