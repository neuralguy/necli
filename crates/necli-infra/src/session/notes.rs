use crate::core::{
    models::session::Message,
    ports::session_notes::{SessionNotesRepository, SessionNotesSource},
};
use crate::infrastructure::persistence::session_db;
use regex::Regex;
use rusqlite::{params, OptionalExtension};
use std::{collections::HashSet, path::Path, sync::LazyLock};

const MAX_NOTE_CHARS: usize = 12000;

fn _trim(text: &str, limit: usize) -> String {
    let normalized = text
        .split(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    let len = normalized.chars().count();
    if len <= limit {
        return normalized;
    }
    let mid = limit / 2;
    let start: String = normalized.chars().take(mid).collect();
    let end: String = normalized
        .chars()
        .skip(if mid > 0 { len - mid } else { 0 })
        .collect();
    format!("{} … {}", start.trim_end(), end.trim_start())
}

fn _extract_file_mentions(text: &str) -> Vec<String> {
    static FILES: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\b(?:src|tests|docs|scripts)/[A-Za-z0-9_./-]+\.[A-Za-z0-9_]+").unwrap()
    });
    let mut seen = HashSet::new();
    FILES
        .find_iter(text)
        .map(|m| m.as_str())
        .filter(|p| seen.insert(*p))
        .map(str::to_owned)
        .collect()
}

fn tail<T>(items: &[T], len: usize) -> &[T] {
    &items[items.len().saturating_sub(len)..]
}
fn fallback(s: String, alternative: &str) -> String {
    if s.is_empty() {
        alternative.into()
    } else {
        s
    }
}

fn _collect_errors(messages: &[Message]) -> Result<String, String> {
    let mut rows = Vec::new();
    for message in tail(messages, 20) {
        let content = message.content()?;
        let lower = content.to_lowercase();
        if ["error", "failed", "traceback"]
            .iter()
            .any(|needle| lower.contains(needle))
        {
            rows.push(format!("- {}", _trim(&content, 700)));
        }
    }
    Ok(fallback(rows.join("\n"), "(none captured yet)"))
}

fn _task_spec(messages: &[&Message]) -> Result<String, String> {
    if messages.is_empty() {
        return Ok(String::new());
    }
    let initial = _trim(&messages[0].content()?, 1200);
    let latest = _trim(&messages.last().unwrap().content()?, 1200);
    if latest.is_empty() || latest == initial {
        return Ok(initial);
    }
    Ok(format!("{initial}\n\nLatest user update: {latest}"))
}

fn _truncate_notes(text: &str) -> String {
    let len = text.chars().count();
    if len <= MAX_NOTE_CHARS {
        return text.to_owned();
    }
    let marker = "\n\n[... session notes truncated ...]\n\n";
    let tail = MAX_NOTE_CHARS - 6000 - marker.chars().count();
    let start: String = text.chars().take(6000).collect();
    let end: String = text.chars().skip(len - tail).collect();
    format!("{}{marker}{}", start.trim_end(), end.trim_start())
}

pub fn format_session_notes_block(dir: Option<&Path>) -> Result<String, String> {
    let Some(dir) = dir else {
        return Ok(String::new());
    };
    let (root, session) = session_db::split(dir).map_err(|e| e.to_string())?;
    if !root.join(session_db::FILE).is_file() && !dir.join("session_notes.md").is_file() {
        return Ok(String::new());
    }
    let body: Option<String> = session_db::open(root)?
        .query_row(
            "SELECT body FROM documents WHERE session = ?1 AND kind = 'notes'",
            [session],
            |row| row.get(0),
        )
        .optional()
        .map_err(|e| e.to_string())?;
    let Some(body) = body else {
        return Ok(String::new());
    };
    let text = body.replace("\r\n", "\n").replace('\r', "\n");
    if text.trim().is_empty() {
        return Ok(String::new());
    }
    Ok(format!("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\nSESSION NOTES (continuity for long tasks)\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n{}",_truncate_notes(text.trim())))
}

#[derive(Default)]
pub struct FileSessionNotesRepository;
impl SessionNotesRepository for FileSessionNotesRepository {
    fn read(&self, dir: &Path) -> Result<String, String> {
        format_session_notes_block(Some(dir))
    }
}

pub fn save_session_notes(
    session: &dyn SessionNotesSource,
    directory: &Path,
) -> Result<(), String> {
    let (root, id) = session_db::split(directory).map_err(|e| e.to_string())?;
    let body = render_notes(session)?;
    session_db::open(root)?
        .execute(
            "INSERT INTO documents (session, kind, body) VALUES (?1, 'notes', ?2)
             ON CONFLICT(session, kind) DO UPDATE SET body = excluded.body",
            params![id, body],
        )
        .map_err(|e| e.to_string())?;
    Ok(())
}

pub(crate) fn render_notes(session: &dyn SessionNotesSource) -> Result<String, String> {
    let mut messages = session.active_messages();
    if let Some(compression) = session.latest_compression() {
        messages.insert(0, Message::new("assistant", compression.summary));
    }
    let users: Vec<_> = messages.iter().filter(|m| m.role == "user").collect();
    let assistants: Vec<_> = messages.iter().filter(|m| m.role == "assistant").collect();
    let tools: Vec<_> = messages
        .iter()
        .filter(|m| m.role == "tool_result")
        .collect();
    let mut title = session.title().to_owned();
    if title.is_empty() {
        title = if let Some(user) = users.first() {
            user.content()?.chars().take(80).collect()
        } else {
            "Untitled session".into()
        };
    }
    let title = _trim(&title, 180);
    let current = if let Some(last) = assistants.last() {
        _trim(&last.content()?, 1200)
    } else {
        String::new()
    };
    let mut worklog = Vec::new();
    for message in tail(&messages, 12) {
        if !matches!(message.role.as_str(), "user" | "assistant" | "tool_result") {
            continue;
        }
        let content = _trim(&message.content()?, 500);
        if !content.is_empty() {
            worklog.push(format!("- {}: {content}", message.role));
        }
    }
    let mut verification = Vec::new();
    for message in tail(&tools, 6) {
        let content = message.content()?;
        let upper = content.to_uppercase();
        if ["VERDICT:", "PYTEST", "LSP_DIAGNOSTICS", "ERROR"]
            .iter()
            .any(|s| upper.contains(s))
        {
            verification.push(format!("- {}", _trim(&content, 700)));
        }
    }
    let recent = tail(&messages, 20)
        .iter()
        .map(Message::content)
        .collect::<Result<Vec<_>, _>>()?
        .join("\n");
    let file_rows = fallback(
        _extract_file_mentions(&recent)
            .into_iter()
            .take(40)
            .map(|p| format!("- \x60{p}\x60"))
            .collect::<Vec<_>>()
            .join("\n"),
        "(none captured yet)",
    );
    let verification_rows = fallback(verification.join("\n"), "(no verification captured yet)");
    let worklog_rows = fallback(worklog.join("\n"), "(empty)");
    let task_spec = fallback(_task_spec(&users)?, "(no user request recorded yet)");
    let current = fallback(current, "(no assistant work recorded yet)");
    let errors = _collect_errors(&messages)?;
    let text = format!(
        r#"# Session Title
_A short and distinctive 5-10 word descriptive title for the session_
{title}

# Current State
_What is actively being worked on right now? Pending tasks and immediate next steps_
{current}

# Task specification
_What did the user ask to build or investigate? Important constraints and decisions_
{task_spec}

# Files and Functions
_Important files/functions touched or discovered, and why they matter_
{file_rows}

# Workflow
_Commands/checks usually run and how to interpret them_
Use the project's documented commands to check new behavior and run the relevant tests before reporting results

# Errors & Corrections
_Errors encountered, user corrections, failed approaches to avoid_
{errors}

# Verification
_Checks run, verifier verdicts, remaining gaps_
{verification_rows}

# Worklog
_Step-by-step terse worklog_
{worklog_rows}
"#
    );
    Ok(_truncate_notes(&text))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unicode_truncation_and_file_references() {
        let text = _truncate_notes(&"я".repeat(15000));
        assert_eq!(text.chars().count(), 12000);
        assert!(text.contains("session notes truncated"));
        assert_eq!(_trim("αβγδεζηθ", 6), "αβγ … ζηθ");
        assert_eq!(
            _extract_file_mentions("src/a.py docs/test.md src/a.py other/q.py"),
            ["src/a.py", "docs/test.md"]
        );
    }
    #[test]
    fn continuity_uses_first_latest_and_recent_errors() {
        struct Notes;
        impl SessionNotesSource for Notes {
            fn title(&self) -> &str {
                ""
            }
            fn active_messages(&self) -> Vec<Message> {
                vec![
                    Message::new("user", "task"),
                    Message::new("tool_result", "ERROR: src/a.py"),
                    Message::new("user", "correction"),
                ]
            }
            fn latest_compression(
                &self,
            ) -> Option<crate::core::models::session::CompressionBoundary> {
                None
            }
        }
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("sessions");
        let dir = root.join("example");
        std::fs::create_dir_all(&dir).unwrap();
        assert!(format_session_notes_block(Some(&dir)).unwrap().is_empty());
        save_session_notes(&Notes, &dir).unwrap();
        assert!(!dir.join("session_notes.md").exists());
        let stored: String = session_db::open(&root)
            .unwrap()
            .query_row(
                "SELECT body FROM documents WHERE session = 'example' AND kind = 'notes'",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(stored, render_notes(&Notes).unwrap());
        let notes = format_session_notes_block(Some(&dir)).unwrap();
        assert!(notes.contains("task\n\nLatest user update: correction"));
        assert!(notes.contains("- \x60src/a.py\x60"));
        assert_eq!(notes.matches("ERROR: src/a.py").count(), 3);
    }
}
