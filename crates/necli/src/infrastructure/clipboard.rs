//! Clipboard access is lazy: opening the CLI never queries a desktop service.
use std::path::{Path, PathBuf};
pub fn read_windows_clipboard_text() -> String {
    #[cfg(windows)]
    {
        arboard::Clipboard::new()
            .and_then(|mut c| c.get_text())
            .unwrap_or_default()
    }
    #[cfg(not(windows))]
    {
        String::new()
    }
}
/// Save PNG bytes or copy a clipboard image file.
pub fn read_pillow_clipboard_image(dest: &Path) -> Option<PathBuf> {
    read_clipboard_image_with(dest, || {
        let mut clipboard = match arboard::Clipboard::new() {
            Ok(c) => c,
            Err(_) => return Ok(None),
        };
        if let Ok(image) = clipboard.get_image() {
            return Ok(Some(ClipboardImage::Pixels(image)));
        }
        match clipboard.get().file_list() {
            Ok(files) => Ok(Some(ClipboardImage::Files(files))),
            Err(arboard::Error::ContentNotAvailable | arboard::Error::ClipboardNotSupported) => {
                Ok(None)
            }
            Err(error) => Err(error.to_string()),
        }
    })
}

pub enum ClipboardImage {
    Pixels(arboard::ImageData<'static>),
    Files(Vec<PathBuf>),
}

/// Save to the caller's owned capture destination. An absent backend leaves
/// it alone, while an unsuccessful capture discards an incomplete image.
#[doc(hidden)]
pub fn read_clipboard_image_with(
    dest: &Path,
    read: impl FnOnce() -> Result<Option<ClipboardImage>, String>,
) -> Option<PathBuf> {
    let materialize = || -> Result<Option<PathBuf>, String> {
        match read()? {
            None => Ok(None),
            Some(ClipboardImage::Pixels(data)) => {
                let (width, height) = (
                    u32::try_from(data.width).map_err(|e| e.to_string())?,
                    u32::try_from(data.height).map_err(|e| e.to_string())?,
                );
                let rgba = image::RgbaImage::from_raw(width, height, data.bytes.into_owned())
                    .ok_or("Invalid clipboard image dimensions")?;
                let mut bytes = std::io::Cursor::new(Vec::new());
                rgba.write_to(&mut bytes, image::ImageFormat::Png)
                    .map_err(|e| e.to_string())?;
                let bytes = bytes.into_inner();
                if bytes.len() <= 100 {
                    return Err("Clipboard image too small".into());
                }
                super::persistence::atomic::atomic_write_bytes(dest, &bytes)
                    .map_err(|e| e.to_string())?;
                Ok(Some(dest.to_path_buf()))
            }
            Some(ClipboardImage::Files(files)) => {
                for path in files {
                    let ext = path
                        .extension()
                        .and_then(|e| e.to_str())
                        .unwrap_or("")
                        .to_lowercase();
                    if !matches!(
                        ext.as_str(),
                        "png" | "jpg" | "jpeg" | "bmp" | "gif" | "webp"
                    ) {
                        continue;
                    }
                    if path != dest {
                        let bytes = std::fs::read(&path).map_err(|e| e.to_string())?;
                        super::persistence::atomic::atomic_write_bytes(dest, &bytes)
                            .map_err(|e| e.to_string())?;
                        if let Ok(meta) = std::fs::metadata(&path) {
                            let _ = std::fs::set_permissions(dest, meta.permissions());
                        }
                    }
                    return Ok(Some(dest.to_path_buf()));
                }
                Ok(None)
            }
        }
    };
    match materialize() {
        Ok(path) => path,
        Err(_) => {
            let _ = std::fs::remove_file(dest);
            None
        }
    }
}
