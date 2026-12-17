use crate::{
    core::ports::{
        diagnostics::DiagnosticSink, frontend_settings::DisplaySettings, settings::SettingsPort,
    },
    interfaces::cli::ui::{
        dependencies::{
            AudioRecorder, AudioTranscriber, ClipboardImageReader, LatexConverter, UiDependencies,
        },
        shell::{Shell, Submission},
    },
};
use std::{path::PathBuf, sync::Arc};
use tokio::sync::mpsc;

pub type ShellFactory =
    Arc<dyn Fn(PathBuf) -> (Shell, mpsc::UnboundedReceiver<Submission>) + Send + Sync>;

/// Optional platform adapters stay outside the shell's prompt and layout state.
#[derive(Clone, Default)]
pub struct ShellPlatformAdapters {
    pub clipboard_image_reader: Option<ClipboardImageReader>,
    pub latex_converter: Option<LatexConverter>,
    pub record_audio: Option<AudioRecorder>,
    pub transcribe_audio: Option<AudioTranscriber>,
}

pub fn bind_terminal_shell(
    settings: Arc<dyn SettingsPort>,
    display: Arc<dyn DisplaySettings>,
    slash_commands: Vec<(String, String)>,
    history_path: PathBuf,
    platform: ShellPlatformAdapters,
    diagnostics: Arc<dyn DiagnosticSink>,
) -> ShellFactory {
    let ui = UiDependencies {
        settings,
        display,
        clipboard_image_reader: platform.clipboard_image_reader,
        latex_converter: platform.latex_converter,
        record_audio: platform.record_audio,
        transcribe_audio: platform.transcribe_audio,
    };
    Arc::new(move |working_directory| {
        Shell::new(
            working_directory,
            ui.clone(),
            slash_commands.clone(),
            history_path.clone(),
            diagnostics.clone(),
        )
    })
}

/// Route shared runtime mode changes into the owning terminal prompt only.
pub fn bind_terminal_mode(
    updates: mpsc::UnboundedSender<crate::interfaces::cli::ui::shell::ShellUpdate>,
) -> crate::application::frontend::contracts::ModeChangedCallback {
    Arc::new(move |mode| {
        let _ = updates.send(crate::interfaces::cli::ui::shell::ShellUpdate::Mode(
            mode.into(),
        ));
    })
}
