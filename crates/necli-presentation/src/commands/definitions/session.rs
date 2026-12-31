use super::contracts::{CommandContext, SlashResult};
use crate::session_export::build_export_markdown;
use futures::future::BoxFuture;
use serde_json::json;

type ResultFuture<'a> = BoxFuture<'a, Result<SlashResult, String>>;

pub fn new(_: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        Ok(SlashResult {
            do_new: true,
            ..Default::default()
        })
    })
}
pub fn branch(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        Ok(SlashResult {
            do_branch: context.session.lock().message_count() > 0,
            ..Default::default()
        })
    })
}
pub fn reflect(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        Ok(SlashResult {
            do_reflect: context.session.lock().message_count() > 0,
            ..Default::default()
        })
    })
}
pub fn compress(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        Ok(SlashResult {
            do_compress: context.session.lock().message_count() > 0,
            ..Default::default()
        })
    })
}
pub fn sessions(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let preview = context.ui.local_view_only();
        let sessions = context.sessions.clone();
        let saved = tokio::task::spawn_blocking(move || {
            if preview {
                sessions.session_service.saved_session_summaries()
            } else {
                sessions.list_sessions(0, true)
            }
        })
        .await
        .map_err(|e| e.to_string())??;
        if saved.is_empty() && !preview {
            return Ok(SlashResult::default());
        }
        use crate::commands::sessions::{
            select_session_menu, SavedSessionStore, SessionMenuOptions, SessionRequest,
        };
        let (current, workdir) = {
            let session = context.session.lock();
            (session.id.clone(), session.working_dir.clone())
        };
        let mut options = SessionMenuOptions {
            current_id: current.clone(),
            working_dir: workdir.into(),
            pinned: context.pinned.clone(),
            ..Default::default()
        };
        if preview {
            let _ = context
                .ui
                .choose_sessions(SessionRequest {
                    settings: context.settings.clone(),
                    sessions: saved,
                    options,
                    navigation: None,
                    browse_only: true,
                })
                .await;
            return Ok(SlashResult::default());
        }
        options.service = Some(std::sync::Arc::new(SavedSessionStore {
            service: context.sessions.clone(),
            current: Some(context.session.clone()),
        }));
        let choice = select_session_menu(
            saved.clone(),
            options,
            context.settings.clone(),
            context.ui.as_ref(),
        )
        .await?;
        if choice == Some(-1) {
            return Ok(SlashResult {
                do_new: true,
                delete_current: true,
                ..Default::default()
            });
        }
        let id = choice
            .and_then(|i| saved.get(i as usize)?.get("id")?.as_str())
            .filter(|id| *id != current);
        Ok(SlashResult {
            switch_session: id.map(str::to_owned),
            ..Default::default()
        })
    })
}
pub fn export(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let text = {
            let session = context.session.lock();
            if session.message_count() == 0 {
                return Ok(SlashResult::default());
            }
            build_export_markdown(&session, &context.localization().get_lang())?
        };
        let notice = match context.ui.clipboard(&text) {
            Some(error) => {
                let symbol = context
                    .setting("symbols.error", "✕")
                    .as_str()
                    .unwrap_or("✕")
                    .to_owned();
                let translated = context
                    .localization()
                    .t("export.failed", json!({"err":error}).as_object().unwrap())?;
                format!("{symbol} {translated}")
            }
            None => {
                let symbol = context
                    .setting("symbols.done", "✓")
                    .as_str()
                    .unwrap_or("✓")
                    .to_owned();
                format!("{symbol} {}", context.tr("export.saved"))
            }
        };
        context.ui.notice(notice);
        Ok(SlashResult::default())
    })
}
pub fn copy(context: &CommandContext) -> ResultFuture<'_> {
    Box::pin(async {
        let rest = context.rest.trim();
        let count = if !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit()) {
            rest.parse::<usize>().unwrap_or(usize::MAX).max(1)
        } else {
            1
        };
        let values = {
            let session = context.session.lock();
            session
                .messages
                .iter()
                .rev()
                .filter(|m| m.role == "assistant")
                .take(count)
                .map(|m| m.content())
                .collect::<Result<Vec<_>, _>>()?
        };
        if !values.is_empty() {
            let selected = values
                .into_iter()
                .rev()
                .collect::<Vec<_>>()
                .join("\n\n---\n\n");
            let _ = context.ui.clipboard(&selected);
        }
        Ok(SlashResult::default())
    })
}
