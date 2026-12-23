use super::{atomic::atomic_write_text, session_db};
use crate::core::{
    model_mapper::string_repr,
    models::planning::{Plan, PlanStep, StepStatus},
    ports::plans::PlanRepository,
};
use regex::Regex;
use rusqlite::{params, OptionalExtension};
use std::{
    fs, io,
    path::{Path, PathBuf},
    sync::{Arc, LazyLock},
};

pub struct MarkdownPlanRepository {
    pub directory: PathBuf,
}

impl MarkdownPlanRepository {
    pub fn new(directory: impl Into<PathBuf>) -> Self {
        Self {
            directory: directory.into(),
        }
    }

    pub fn for_location(&self, directory: &Path) -> Self {
        Self::new(directory)
    }

    fn session_location(&self) -> Option<(&Path, &str)> {
        let root = self.directory.parent()?;
        let session = self.directory.file_name()?.to_str()?;
        (root.ends_with("sessions") || root.join(session_db::FILE).is_file())
            .then_some((root, session))
    }

    pub fn load(&self) -> Result<Option<Plan>, String> {
        static STEP: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"^\s*\p{Nd}+\.\s+(\S+)\s+(\S.*)$").unwrap());
        let text: String = if let Some((root, session)) = self.session_location() {
            let body = session_db::open(root)?
                .query_row(
                    "SELECT body FROM documents WHERE session = ?1 AND kind = 'plan'",
                    [session],
                    |row| row.get(0),
                )
                .optional()
                .map_err(|e| e.to_string())?;
            let Some(body) = body else { return Ok(None) };
            body
        } else {
            let path = self.directory.join(".plan.md");
            if path.is_symlink() || !path.is_file() {
                return Ok(None);
            }
            fs::read_to_string(path).map_err(|e| e.to_string())?
        };
        let mut goal = String::new();
        let mut steps = Vec::new();
        for line in text.trim().split([
            '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ]) {
            if let Some(value) = line.strip_prefix("# Plan: ") {
                goal = value.trim().to_owned();
                continue;
            }
            let Some(parts) = STEP.captures(line) else {
                continue;
            };
            let status = match &parts[1] {
                "⧖" => StepStatus::Pending,
                "↻" => StepStatus::InProgress,
                "✓" => StepStatus::Done,
                "»" => StepStatus::Skipped,
                icon => {
                    return Err(format!(
                        "Persisted plan contains unsupported status icon {}",
                        string_repr(icon)
                    ))
                }
            };
            steps.push(PlanStep {
                title: parts[2].trim().to_owned(),
                status,
            });
        }
        Ok((!goal.is_empty() && !steps.is_empty()).then_some(Plan { goal, steps }))
    }

    pub fn save(&self, plan: &Plan) -> Result<(), String> {
        let mut text = format!(
            "# Plan: {}\n\nProgress: {}/{}\n\n",
            plan.goal,
            plan.done_count(),
            plan.total()
        );
        for (n, step) in plan.steps.iter().enumerate() {
            let icon = match step.status {
                StepStatus::Pending => "⧖",
                StepStatus::InProgress => "↻",
                StepStatus::Done => "✓",
                StepStatus::Skipped => "»",
            };
            text.push_str(&format!("{}. {icon} {}\n", n + 1, step.title));
        }
        if let Some((root, session)) = self.session_location() {
            session_db::open(root)?
                .execute(
                    "INSERT INTO documents (session, kind, body) VALUES (?1, 'plan', ?2)
                     ON CONFLICT(session, kind) DO UPDATE SET body = excluded.body",
                    params![session, text],
                )
                .map_err(|e| e.to_string())?;
            return Ok(());
        }
        fs::create_dir_all(&self.directory).map_err(|e| e.to_string())?;
        atomic_write_text(self.directory.join(".plan.md"), &text).map_err(|e| e.to_string())
    }

    pub fn delete(&self) -> Result<(), String> {
        if let Some((root, session)) = self.session_location() {
            session_db::open(root)?
                .execute(
                    "DELETE FROM documents WHERE session = ?1 AND kind = 'plan'",
                    [session],
                )
                .map_err(|e| e.to_string())?;
            return Ok(());
        }
        match fs::remove_file(self.directory.join(".plan.md")) {
            Ok(()) => Ok(()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(e.to_string()),
        }
    }
}

impl PlanRepository for MarkdownPlanRepository {
    fn for_location(&self, directory: &Path) -> Arc<dyn PlanRepository> {
        Arc::new(Self::for_location(self, directory))
    }
    fn load(&self) -> Result<Option<Plan>, String> {
        Self::load(self)
    }
    fn save(&self, plan: &Plan) -> Result<(), String> {
        Self::save(self, plan)
    }
    fn delete(&self) -> Result<(), String> {
        Self::delete(self)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_markdown_and_round_trip() {
        let d = tempfile::tempdir().unwrap();
        let repo = MarkdownPlanRepository::new(d.path());
        let plan = Plan {
            goal: "Перенос".into(),
            steps: [
                StepStatus::Pending,
                StepStatus::InProgress,
                StepStatus::Done,
                StepStatus::Skipped,
            ]
            .into_iter()
            .map(|status| PlanStep {
                title: "два  слова".into(),
                status,
            })
            .collect(),
        };
        repo.save(&plan).unwrap();
        let p = d.path().join(".plan.md");
        assert_eq!(fs::read_to_string(&p).unwrap(),"# Plan: Перенос\n\nProgress: 2/4\n\n1. ⧖ два  слова\n2. ↻ два  слова\n3. ✓ два  слова\n4. » два  слова\n");
        assert_eq!(repo.load().unwrap(), Some(plan));
        fs::write(&p, "# Plan: Title\n2. ? Unknown").unwrap();
        assert_eq!(
            repo.load().unwrap_err(),
            "Persisted plan contains unsupported status icon '?'"
        );
        repo.delete().unwrap();
        repo.delete().unwrap();
        assert_eq!(repo.load().unwrap(), None);
    }
}
