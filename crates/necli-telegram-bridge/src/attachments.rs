use super::rich_input::{array, field, file_ref, largest_photo, rich_files, FileRef};
use crate::core::models::telegram::IncomingAttachment;
use futures::future::BoxFuture;
use regex::Regex;
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
    sync::LazyLock,
};
use uuid::Uuid;

pub fn message_files(message: &Value) -> Vec<FileRef> {
    let mut files = vec![];
    for kind in [
        "animation",
        "audio",
        "document",
        "live_photo",
        "sticker",
        "video",
        "video_note",
    ] {
        if kind == "document" && !message["animation"].is_null() {
            continue;
        }
        files.extend(file_ref(kind, &message[kind]));
    }
    files.extend(largest_photo(&message["photo"]));
    files.extend(largest_photo(&message["live_photo"]["photo"]));
    for item in array(&message["paid_media"]["paid_media"]) {
        match field(item, "type") {
            "photo" => files.extend(largest_photo(&item["photo"])),
            "video" => files.extend(file_ref("video", &item["video"])),
            _ => (),
        }
    }
    files.extend(rich_files(array(&message["rich_message"]["blocks"])));
    files
}
pub trait AttachmentBot: Send + Sync {
    fn get_file<'a>(&'a self, id: &'a str) -> BoxFuture<'a, Result<Option<String>, String>>;
    fn download_file<'a>(
        &'a self,
        path: &'a str,
        destination: &'a Path,
    ) -> BoxFuture<'a, Result<(), String>>;
}
struct Pending {
    temporary: PathBuf,
    directory: PathBuf,
    published: bool,
}
impl Drop for Pending {
    fn drop(&mut self) {
        if !self.published {
            let _ = fs::remove_file(&self.temporary);
            let _ = fs::remove_dir(&self.directory);
        }
    }
}
pub async fn download_attachment(
    bot: &dyn AttachmentBot,
    directory: &Path,
    kind: &str,
    file_id: &str,
    filename: Option<&str>,
) -> Result<IncomingAttachment, String> {
    static NONPRINT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}&&[^ ]]").unwrap());
    let file = bot
        .get_file(file_id)
        .await?
        .ok_or("Telegram did not provide a download path")?;
    let basename = filename
        .unwrap_or_default()
        .rsplit(['\\', '/'])
        .next()
        .unwrap_or_default();
    let mut name = NONPRINT.replace_all(basename, "").into_owned();
    if matches!(name.as_str(), "" | "." | "..") {
        let suffix = Path::new(&file)
            .extension()
            .and_then(|v| v.to_str())
            .filter(|s| !s.is_empty())
            .map(|s| format!(".{s}"))
            .unwrap_or_else(|| {
                if kind == "photo" {
                    ".jpg".into()
                } else {
                    String::new()
                }
            });
        name = format!("{kind}{suffix}");
    }
    if Path::new(&name).file_name() != Some(std::ffi::OsStr::new(&name)) {
        return Err("Invalid Telegram attachment name".into());
    }
    let upload = directory.join(Uuid::new_v4().simple().to_string());
    fs::create_dir_all(directory).map_err(|e| e.to_string())?;
    fs::create_dir(&upload).map_err(|e| e.to_string())?;
    let path = upload.join(&name);
    let mut guard = Pending {
        temporary: upload.join(format!("{}.part", Uuid::new_v4().simple())),
        directory: upload,
        published: false,
    };
    bot.download_file(&file, &guard.temporary).await?;
    fs::rename(&guard.temporary, &path).map_err(|e| e.to_string())?;
    guard.published = true;
    Ok(IncomingAttachment {
        path,
        name,
        is_image: kind == "photo",
    })
}
