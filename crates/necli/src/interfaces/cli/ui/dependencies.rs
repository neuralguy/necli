use crate::{
    core::ports::{frontend_settings::DisplaySettings, settings::SettingsPort},
    interfaces::shared::localization::Localization,
};
use futures::future::BoxFuture;
use std::{
    path::{Path, PathBuf},
    sync::Arc,
};

pub type ClipboardImageReader = Arc<dyn Fn(&Path) -> Result<Option<PathBuf>, String> + Send + Sync>;
pub type LatexConverter = Arc<dyn Fn(&str) -> Result<String, String> + Send + Sync>;
pub type AudioRecorder = Arc<
    dyn Fn(tokio::sync::watch::Receiver<bool>) -> BoxFuture<'static, Result<Vec<u8>, String>>
        + Send
        + Sync,
>;
pub type AudioTranscriber =
    Arc<dyn Fn(String, Vec<u8>) -> BoxFuture<'static, Result<String, String>> + Send + Sync>;

/// Carry appearance and localization without pulling in runtime services.
#[derive(Clone)]
pub struct UiDependencies {
    pub settings: Arc<dyn SettingsPort>,
    pub display: Arc<dyn DisplaySettings>,
    pub clipboard_image_reader: Option<ClipboardImageReader>,
    pub latex_converter: Option<LatexConverter>,
    pub record_audio: Option<AudioRecorder>,
    pub transcribe_audio: Option<AudioTranscriber>,
}
impl UiDependencies {
    pub fn localization(&self) -> Localization<'_> {
        Localization::new(self.settings.as_ref())
    }
}
