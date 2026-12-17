use super::base::{duration, normalize_proxy_url};
use crate::core::{model_mapper::value_text, ports::settings::SettingsPort};
use reqwest::{
    multipart::{Form, Part},
    Client, Proxy,
};
use serde_json::Value;

pub async fn transcribe_audio(
    settings: &dyn SettingsPort,
    api_key: &str,
    filename: &str,
    audio: &[u8],
) -> Result<String, String> {
    transcribe_at(
        settings,
        api_key,
        filename,
        audio,
        "https://api.groq.com/openai/v1/audio/transcriptions",
    )
    .await
}
/// Loopback-only seam for transport-level integration fixtures.
#[doc(hidden)]
pub async fn transcribe_audio_for_loopback(
    settings: &dyn SettingsPort,
    api_key: &str,
    filename: &str,
    audio: &[u8],
    addr: std::net::SocketAddr,
) -> Result<String, String> {
    if !addr.ip().is_loopback() {
        return Err("Expected a loopback test endpoint".into());
    }
    transcribe_at(
        settings,
        api_key,
        filename,
        audio,
        &format!("http://{addr}/openai/v1/audio/transcriptions"),
    )
    .await
}
async fn transcribe_at(
    settings: &dyn SettingsPort,
    api_key: &str,
    filename: &str,
    audio: &[u8],
    url: &str,
) -> Result<String, String> {
    let proxy = normalize_proxy_url(&value_text(&settings.get("proxy", "".into())))?;
    let mut builder = Client::builder()
        .no_proxy()
        .timeout(duration(60.))
        .redirect(reqwest::redirect::Policy::none());
    if !proxy.is_empty() {
        builder = builder.proxy(Proxy::all(proxy).map_err(|e| e.to_string())?);
    }
    let client = builder.build().map_err(|e| e.to_string())?;
    let mime = match filename
        .rsplit('.')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase()
        .as_str()
    {
        "wav" => "audio/x-wav",
        "mp3" => "audio/mpeg",
        "ogg" | "oga" => "audio/ogg",
        "webm" => "video/webm",
        "m4a" => "audio/mp4",
        "flac" => "audio/flac",
        _ => "application/octet-stream",
    };
    let part = Part::bytes(audio.to_vec())
        .file_name(filename.to_owned())
        .mime_str(mime)
        .map_err(|e| e.to_string())?;
    let form = Form::new()
        .text("model", "whisper-large-v3-turbo")
        .text("response_format", "json")
        .part("file", part);
    let response = client
        .post(url)
        .bearer_auth(api_key)
        .multipart(form)
        .send()
        .await
        .and_then(reqwest::Response::error_for_status)
        .map_err(|e| e.to_string())?;
    let payload: Value = response.json().await.map_err(|e| e.to_string())?;
    payload["text"]
        .as_str()
        .map(|v| v.trim().to_owned())
        .ok_or_else(|| "Groq returned no transcript text".into())
}
