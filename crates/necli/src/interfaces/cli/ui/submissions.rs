/// The UI serializes borrowed fields, the session receives owned values.
/// Keep both sides of the existing wire format on one schema.
#[derive(serde::Serialize, serde::Deserialize)]
pub(crate) struct AttachedDraft<T = String, P = std::path::PathBuf> {
    pub text: T,
    pub paths: Vec<P>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub clipboard_markers: Vec<crate::interfaces::shared::clipboard_images::ClipboardMarker>,
}

pub const SUBMIT_USER: &str = "user";

pub const SUBMIT_SLASH: &str = "slash";

pub const SUBMIT_EOF: &str = "eof";

pub const SUBMIT_INTERRUPT: &str = "interrupt";

pub const SUBMIT_BG_RESUME: &str = "bg_resume";

pub const SUBMIT_TG: &str = "tg";

pub const SUBMIT_ATTACHED: &str = "attached";
pub const SUBMIT_MODE: &str = "mode";
pub const SUBMIT_REPLAY: &str = "replay";

pub const SUBMIT_MAINTENANCE: &str = "maintenance";
