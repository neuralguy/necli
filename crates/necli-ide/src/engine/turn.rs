use super::*;
use base64::{engine::general_purpose::STANDARD, Engine as _};
use necli_presentation::commands::{
    definitions::contracts::CommandUi, mentor_review::mentor_feedback,
};
use std::{
    io::Write,
    path::{Path, PathBuf},
};

pub(super) fn remote_text(msg: &IncomingMessage) -> String {
    if !msg.text.trim().is_empty() {
        return msg.text.clone();
    }
    msg.attachments
        .iter()
        .map(|file| file.name.as_str())
        .collect::<Vec<_>>()
        .join(", ")
}

pub(super) fn pasted_image(session: &Path, data: &str, lang: Language) -> Result<PathBuf> {
    let (kind, payload) = data
        .split_once(";base64,")
        .ok_or(lang.tr("Некорректное изображение", "Invalid image"))?;
    let too_large = lang.tr("Изображение больше 32 МБ", "Image exceeds 32 MB");
    if payload.len() > 45 * 1024 * 1024 {
        return Err(too_large.into());
    }
    let bytes = STANDARD.decode(payload).map_err(error)?;
    if bytes.len() > 32 * 1024 * 1024 {
        return Err(too_large.into());
    }
    let extension = match kind {
        "png" if bytes.starts_with(b"\x89PNG\r\n\x1a\n") => "png",
        "jpeg" if bytes.starts_with(&[255, 216, 255]) => "jpg",
        "webp" if bytes.starts_with(b"RIFF") && bytes.get(8..12) == Some(b"WEBP") => "webp",
        _ => {
            return Err(lang
                .tr(
                    "Поддерживаются PNG, JPEG и WebP",
                    "Supported formats: PNG, JPEG and WebP",
                )
                .into())
        }
    };
    let directory = session.join("clipboard_images");
    std::fs::create_dir_all(&directory).map_err(error)?;
    if !directory.symlink_metadata().map_err(error)?.is_dir()
        || directory.canonicalize().map_err(error)?.parent()
            != Some(session.canonicalize().map_err(error)?.as_path())
    {
        return Err(lang
            .tr(
                "Недопустимый каталог изображений",
                "Invalid image directory",
            )
            .into());
    }
    let path = directory.join(format!("clip_{}.{extension}", uuid::Uuid::new_v4()));
    std::fs::File::create_new(&path)
        .map_err(error)?
        .write_all(&bytes)
        .map_err(error)?;
    Ok(path)
}

impl Engine {
    pub(super) async fn review(
        self: &Arc<Self>,
        text: &str,
        dialogue: Arc<Dialogue>,
        result: &mut Value,
    ) -> Result<()> {
        let lang = dialogue.lang;
        let live = self
            .live
            .get()
            .ok_or(lang.tr("Нет активного хода", "No active turn"))?;
        let Some(model) = live.prepare_review(&self.composition, text)? else {
            return Ok(());
        };
        let session = live
            .run
            .session()
            .ok_or(lang.tr("Нет сессии", "No session"))?;
        let latest = Arc::new(Mutex::new(None));
        let store = latest.clone();
        let owner = self.clone();
        let output = dialogue.clone();
        let task = text.to_owned();
        live.review
            .evaluate_completed_mentor(
                &session,
                live.services.settings.as_ref(),
                live.services.diagnostics.as_ref(),
                dialogue.as_ref(),
                &|| dialogue.stopped.load(Ordering::Acquire),
                &|| None,
                &|status| dialogue.dynamic_line("mentor", Some(format!("Mentor · {status}"))),
                &|verdict| dialogue.notice(format!("Mentor · {verdict}")),
                &|| {},
                &move |evaluation| {
                    let engine = owner.clone();
                    let output = output.clone();
                    let store = store.clone();
                    let task = task.clone();
                    let model = model.clone();
                    Box::pin(async move {
                        let live = engine
                            .live
                            .get()
                            .ok_or(lang.tr("Нет активного хода", "No active turn"))?;
                        let notice = mentor_feedback(&task, &evaluation.report)?;
                        output.notice(evaluation.report);
                        let session = live
                            .run
                            .session()
                            .ok_or(lang.tr("Нет сессии", "No session"))?;
                        session.lock().add_runtime_event(&notice, &model)?;
                        let next = AgentRunRequest {
                            request: UserRequest {
                                text: notice,
                                images: vec![],
                            },
                            is_continuation: true,
                            user_initiated: false,
                            ..Default::default()
                        };
                        let response = engine.execute(live.run.as_ref(), &output, next).await?;
                        let completed = response["state"] == "COMPLETED";
                        *store.lock() = Some(response);
                        Ok(completed)
                    })
                },
            )
            .await?;
        if let Some(value) = latest.lock().take() {
            *result = value;
        }
        Ok(())
    }
}
