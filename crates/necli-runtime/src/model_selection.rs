use crate::core::{model_mapper::value_text, ports::settings::SettingsPort};

/// Return the environment-selected model or configured fallback.
pub fn default_model(settings: &dyn SettingsPort) -> String {
    if let Some(model) = std::env::var_os("NECLI_MODEL") {
        return model.to_string_lossy().into_owned();
    }
    value_text(&settings.get("model", "Claude Opus 5".into()))
}
