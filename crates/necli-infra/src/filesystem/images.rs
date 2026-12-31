use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use std::{fs, path::PathBuf, sync::LazyLock};

/// Read approved images; initialize the native SVG renderer only for SVG input.
pub fn read_images(image_paths: &[PathBuf]) -> Result<Vec<Value>, String> {
    let mut result = Vec::with_capacity(image_paths.len());
    for path in image_paths {
        let suffix = path
            .extension()
            .and_then(|ext| ext.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        let mime = match suffix.as_str() {
            "png" => "image/png",
            "jpeg" | "jpg" | "jpe" | "jfif" => "image/jpeg",
            "gif" => "image/gif",
            "webp" => "image/webp",
            "svg" | "svgz" => "image/svg+xml",
            _ => return Err(format!("Unsupported image: {}", path.display())),
        };
        let mut data = match fs::read(path) {
            Ok(data) => data,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                let tag = crate::application::model_images::IMAGE_DELETED;
                result.push(json!({"type":"text","text":tag}));
                continue;
            }
            Err(error) => return Err(error.to_string()),
        };
        let mime = if mime == "image/svg+xml" {
            data = render_svg_png(&data)?;
            "image/png"
        } else {
            mime
        };
        result.push(json!({"type":"image_url","image_url":{"url":format!("data:{mime};base64,{}",STANDARD.encode(data))}}));
    }
    Ok(result)
}

fn render_svg_png(data: &[u8]) -> Result<Vec<u8>, String> {
    static FONTS: LazyLock<std::sync::Arc<resvg::usvg::fontdb::Database>> = LazyLock::new(|| {
        let mut db = resvg::usvg::fontdb::Database::new();
        db.load_system_fonts();
        std::sync::Arc::new(db)
    });
    let options = resvg::usvg::Options {
        fontdb: FONTS.clone(),
        ..Default::default()
    };
    let tree = resvg::usvg::Tree::from_data(data, &options).map_err(|e| e.to_string())?;
    let size = tree.size().to_int_size();
    let mut pixmap = resvg::tiny_skia::Pixmap::new(size.width(), size.height())
        .ok_or("Unable to allocate SVG raster")?;
    resvg::render(
        &tree,
        resvg::tiny_skia::Transform::identity(),
        &mut pixmap.as_mut(),
    );
    pixmap.encode_png().map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raster_bytes_pass_through_and_svg_becomes_png() {
        let dir = tempfile::tempdir().unwrap();
        let png = dir.path().join("example.PNG");
        fs::write(&png, b"example").unwrap();
        let svg = dir.path().join("example.svg");
        fs::write(&svg,br#"<svg xmlns="http://www.w3.org/2000/svg" width="3" height="2"><rect width="1" height="1" fill="red"/></svg>"#).unwrap();
        let parts = read_images(&[png, svg]).unwrap();
        assert_eq!(
            parts[0]["image_url"]["url"],
            "data:image/png;base64,ZXhhbXBsZQ=="
        );
        let s = parts[1]["image_url"]["url"]
            .as_str()
            .unwrap()
            .strip_prefix("data:image/png;base64,")
            .unwrap();
        let bytes = STANDARD.decode(s).unwrap();
        assert_eq!(&bytes[..8], b"\x89PNG\r\n\x1a\n");
    }
}
