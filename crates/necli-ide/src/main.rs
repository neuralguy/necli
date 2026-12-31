#![deny(unsafe_code)]
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod desktop;
mod engine;
mod events;
mod process;
mod workspace;

use necli_core::ports::settings::SettingsPort;
use necli_infra::configuration::settings::SettingsAdapter;
use necli_presentation::localization::Localization;
use std::{path::PathBuf, sync::Arc};
use tauri::{Emitter, Manager};

type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Copy)]
enum Language {
    Russian,
    English,
}

impl Language {
    fn from_settings(settings: &dyn SettingsPort) -> Self {
        if Localization::new(settings).get_lang() == "ru" {
            Self::Russian
        } else {
            Self::English
        }
    }

    fn tr(self, ru: &'static str, en: &'static str) -> &'static str {
        match self {
            Self::Russian => ru,
            Self::English => en,
        }
    }
}

fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}

async fn blocking<T: Send + 'static>(
    work: impl FnOnce() -> Result<T> + Send + 'static,
) -> Result<T> {
    tokio::task::spawn_blocking(work).await.map_err(error)?
}

#[tauri::command]
async fn check_update() -> Result<Option<String>> {
    blocking(necli_infra::update::newer_release).await
}

#[tauri::command]
fn quit(window: tauri::Window) -> Result<()> {
    window.destroy().map_err(error)
}

#[derive(Default, serde::Serialize)]
struct Startup {
    api: Option<String>,
    model: Option<String>,
    resume: Option<String>,
}

fn parse_startup(
    args: impl IntoIterator<Item = String>,
    lang: Language,
) -> Result<(PathBuf, Startup)> {
    let mut args = args.into_iter();
    let mut root = None;
    let mut opts = Startup::default();
    while let Some(arg) = args.next() {
        let (key, inline) = arg
            .split_once('=')
            .map_or((arg.as_str(), None), |(k, v)| (k, Some(v.to_owned())));
        let value = || {
            inline
                .or_else(|| args.next())
                .filter(|s| !s.is_empty() && !s.starts_with("--"))
                .ok_or_else(|| {
                    format!(
                        "{} {key}",
                        lang.tr("Укажите значение", "Provide a value for")
                    )
                })
        };
        match key {
            "--api" | "-A" => opts.api = Some(value()?),
            "--model" | "-m" => opts.model = Some(value()?),
            "--resume" | "-r" => opts.resume = Some(value()?),
            "--workdir" | "-w" if root.is_none() => root = Some(PathBuf::from(value()?)),
            _ if !arg.starts_with('-') && root.is_none() => root = Some(PathBuf::from(arg)),
            _ => {
                return Err(format!(
                    "{}: {arg}",
                    lang.tr("Неизвестный аргумент", "Unknown argument")
                ))
            }
        }
    }
    Ok((root.unwrap_or_else(|| PathBuf::from(".")), opts))
}

#[cfg(target_os = "linux")]
fn microphone(app: &mut tauri::App) -> std::result::Result<(), Box<dyn std::error::Error>> {
    use webkit2gtk::{
        glib::{self, prelude::Cast},
        PermissionRequestExt, SettingsExt, UserMediaPermissionRequest,
        UserMediaPermissionRequestExt, WebViewExt,
    };

    let project = app.state::<Arc<workspace::Project>>().inner().clone();
    let window = app
        .get_webview_window("main")
        .ok_or("Missing main window")?;
    window.with_webview(move |webview| {
        let view = webview.inner();
        if let Some(settings) = view.settings() {
            settings.set_enable_media_stream(true);
        }
        let granted = std::rc::Rc::new(std::cell::Cell::new(false));
        view.connect_permission_request(move |view, request| {
            let Some(media) = request.downcast_ref::<UserMediaPermissionRequest>() else {
                return false;
            };
            if !media.is_for_audio_device()
                || media.is_for_video_device()
                || !matches!(view.uri().as_deref(), Some("tauri://localhost" | "tauri://localhost/"))
                || project.require_trust().is_err()
            {
                request.deny();
                return true;
            }
            if granted.get() {
                request.allow();
                return true;
            }
            let request = request.clone();
            let granted = granted.clone();
            let lang = project.lang();
            glib::MainContext::default().spawn_local(async move {
                let answer = rfd::AsyncMessageDialog::new()
                    .set_title(lang.tr("Доступ к микрофону", "Microphone access"))
                    .set_description(lang.tr(
                        "Разрешить диктовку в этом окне? Записи отправляются в Groq для распознавания.",
                        "Allow dictation in this window? Recordings are sent to Groq for transcription.",
                    ))
                    .set_buttons(rfd::MessageButtons::OkCancel)
                    .show()
                    .await;
                if answer == rfd::MessageDialogResult::Ok {
                    granted.set(true);
                    request.allow();
                } else {
                    request.deny();
                }
            });
            true
        });
    })?;
    Ok(())
}

fn launch() -> Result<()> {
    let settings = Arc::new(SettingsAdapter::for_invocation(None));
    let (root, startup) = parse_startup(
        std::env::args().skip(1),
        Language::from_settings(settings.as_ref()),
    )?;
    let project = Arc::new(workspace::Project::new(&root, settings.clone())?);
    let _bundle = necli_runtime::resources::prepare_bundle().map_err(error)?;
    let _process = necli_runtime::process::initialize_process(None);
    let engine = Arc::new(tauri::async_runtime::block_on(async {
        engine::Engine::new(startup, settings)
    })?);
    let builder = tauri::Builder::default();
    #[cfg(target_os = "linux")]
    let builder = builder.setup(microphone);
    builder
        .manage(project)
        .manage(engine)
        .manage(process::Processes::default())
        .invoke_handler(tauri::generate_handler![
            workspace::project,
            workspace::trust,
            workspace::choose_folder,
            workspace::list_files,
            workspace::read_file,
            workspace::save_file,
            workspace::edit_tree,
            workspace::save_copy,
            workspace::snapshot,
            workspace::search,
            workspace::repository,
            process::run_check,
            process::check_output,
            process::open_terminal,
            process::terminal,
            check_update,
            engine::models,
            engine::add_provider,
            engine::sessions,
            engine::history,
            engine::archived_run,
            engine::job_output,
            engine::cancel_job,
            events::links::open_response_link,
            engine::supplement,
            engine::telegram_inbox,
            engine::activate,
            engine::session_action,
            engine::transcribe,
            engine::commands::profile_action,
            engine::worker_file,
            engine::integrations,
            engine::configure,
            engine::diagnostics,
            engine::submit,
            engine::respond,
            engine::stop,
            engine::cancel_worker,
            quit
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.emit("request-close", ()).is_ok() {
                    api.prevent_close();
                }
            }
        })
        .build(tauri::generate_context!())
        .map_err(error)?
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                app.state::<process::Processes>().close();
                if let Err(e) =
                    tauri::async_runtime::block_on(app.state::<Arc<engine::Engine>>().close())
                {
                    eprintln!("{e}");
                }
            }
        });
    Ok(())
}

fn main() {
    let result = launch();
    if let Err(e) = result {
        eprintln!("NeCLI IDE: {e}");
        std::process::exit(1);
    }
}
