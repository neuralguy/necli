use super::{registry::is_immediate, slash::split_command};
use crate::interfaces::cli::ui::{
    shell::Submission,
    submissions::{
        AttachedDraft, SUBMIT_ATTACHED, SUBMIT_BG_RESUME, SUBMIT_EOF, SUBMIT_INTERRUPT,
        SUBMIT_MAINTENANCE, SUBMIT_MODE, SUBMIT_REPLAY, SUBMIT_SLASH, SUBMIT_TG, SUBMIT_USER,
    },
};
use std::path::PathBuf;

pub enum Input {
    Exit,
    Interrupt,
    Replay,
    Mode(String),
    Shell(String),
    Immediate(String),
    Slash { text: String, interrupts_wait: bool },
    BackgroundResume,
    Maintenance,
    User { text: String, paths: Vec<PathBuf> },
    Ignore,
}
pub type RefreshAppearance = std::sync::Arc<dyn Fn() -> Result<(), String> + Send + Sync>;

/// A human submission refreshes the UI snapshot before it enters the queue.
pub fn route_submission_with_appearance(
    submission: Submission,
    refresh: &dyn Fn() -> Result<(), String>,
) -> Result<Input, String> {
    if matches!(
        submission.0,
        SUBMIT_USER | SUBMIT_TG | SUBMIT_SLASH | SUBMIT_ATTACHED
    ) {
        refresh()?;
    }
    route_submission(submission)
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum LocalView {
    Copy,
    Browse,
}

// Existing registry flags apply to both terminal and Telegram input. These
// shortcuts only grant the local terminal access to the desktop or a preview.
pub(crate) fn local_view_for(kind: &str, text: &str) -> Option<LocalView> {
    if kind != SUBMIT_SLASH {
        return None;
    }
    match split_command(text)?.0 {
        "/copy" => Some(LocalView::Copy),
        "/sessions" | "/insights" => Some(LocalView::Browse),
        _ => None,
    }
}

pub fn route_submission((kind, text): Submission) -> Result<Input, String> {
    Ok(match kind {
        SUBMIT_EOF => Input::Exit,
        SUBMIT_INTERRUPT => Input::Interrupt,
        SUBMIT_MODE => Input::Mode(text),
        SUBMIT_REPLAY => Input::Replay,
        SUBMIT_BG_RESUME => Input::BackgroundResume,
        SUBMIT_MAINTENANCE => Input::Maintenance,
        SUBMIT_SLASH | SUBMIT_TG if text.starts_with('/') => {
            let Some((head, _)) = split_command(&text) else {
                return Ok(Input::Ignore);
            };
            let command = head.to_ascii_lowercase();
            if matches!(command.as_str(), "/exit" | "/quit") {
                Input::Exit
            } else if is_immediate(&command) || local_view_for(kind, &text) == Some(LocalView::Copy)
            {
                Input::Immediate(text)
            } else {
                Input::Slash {
                    interrupts_wait: matches!(command.as_str(), "/new" | "/branch"),
                    text,
                }
            }
        }
        SUBMIT_USER if text.starts_with('!') => {
            let command = text.strip_prefix('!').unwrap_or_default();
            if command.trim().is_empty() {
                Input::Ignore
            } else {
                Input::Shell(command.into())
            }
        }
        SUBMIT_USER | SUBMIT_TG if !text.trim().is_empty() => Input::User {
            text,
            paths: vec![],
        },
        SUBMIT_ATTACHED => {
            let draft: AttachedDraft = serde_json::from_str(&text).map_err(|e| e.to_string())?;
            Input::User {
                text: draft.text,
                paths: draft.paths,
            }
        }
        _ => Input::Ignore,
    })
}

/// Keep the public routing shape stable; only the terminal's private queue
/// carries the provenance of a clipboard marker from a human editor.
pub(crate) fn route_terminal_submission(
    submission: Submission,
    refresh: &dyn Fn() -> Result<(), String>,
) -> Result<
    (
        Input,
        Vec<crate::interfaces::shared::clipboard_images::ClipboardMarker>,
    ),
    String,
> {
    if submission.0 == SUBMIT_ATTACHED {
        refresh()?;
        let draft: AttachedDraft =
            serde_json::from_str(&submission.1).map_err(|e| e.to_string())?;
        Ok((
            Input::User {
                text: draft.text,
                paths: draft.paths,
            },
            draft.clipboard_markers,
        ))
    } else {
        route_submission_with_appearance(submission, refresh).map(|input| (input, Vec::new()))
    }
}
