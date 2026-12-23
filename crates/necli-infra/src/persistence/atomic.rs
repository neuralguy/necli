//! Stable process locks and crash-safe file replacement.
use crate::core::model_mapper::float_text;
use serde::Serialize;
use serde_json::ser::{Formatter, PrettyFormatter};
use std::{
    ffi::OsString,
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::Path,
};

fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

/// Keep the returned file alive until the protected operation is finished.
/// Dropping it releases the advisory lock, including on an error path.
#[cfg_attr(windows, allow(unsafe_code))]
pub fn lock_file(path: impl AsRef<Path>) -> io::Result<File> {
    let path = path.as_ref();
    fs::create_dir_all(parent(path))?;
    let stream = OpenOptions::new()
        .read(true)
        .append(true)
        .create(true)
        .open(path)?;
    #[cfg(not(windows))]
    fs2::FileExt::lock_exclusive(&stream)?;
    #[cfg(windows)]
    {
        use std::{ffi::c_void, os::windows::io::AsRawHandle};
        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn LockFile(
                handle: *mut c_void,
                offset_lo: u32,
                offset_hi: u32,
                bytes_lo: u32,
                bytes_hi: u32,
            ) -> i32;
        }
        // msvcrt.LK_LOCK retries a one-byte lock at position 0 once a second.
        for attempt in 0..=10 {
            // SAFETY: stream owns a valid file handle for the duration of this call.
            if unsafe { LockFile(stream.as_raw_handle(), 0, 0, 1, 0) } != 0 {
                break;
            }
            let error = io::Error::last_os_error();
            if error.raw_os_error() != Some(33) || attempt == 10 {
                return Err(error);
            }
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
    }
    Ok(stream)
}

pub fn sync_directory(directory: &Path) -> io::Result<()> {
    #[cfg(windows)]
    {
        let _ = directory;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        File::open(if directory.as_os_str().is_empty() {
            Path::new(".")
        } else {
            directory
        })?
        .sync_all()
    }
}

pub fn atomic_write_bytes(path: impl AsRef<Path>, data: &[u8]) -> io::Result<()> {
    atomic_write_bytes_with(
        path,
        data,
        cfg!(windows),
        |from, to| fs::rename(from, to),
        std::thread::sleep,
    )
}
pub fn atomic_write_bytes_with(
    path: impl AsRef<Path>,
    data: &[u8],
    windows: bool,
    mut replace: impl FnMut(&Path, &Path) -> io::Result<()>,
    sleep: impl Fn(std::time::Duration),
) -> io::Result<()> {
    let target = path.as_ref();
    let dir = parent(target);
    fs::create_dir_all(dir)?;
    let permissions = fs::metadata(target).ok().map(|m| m.permissions());
    let mut prefix = OsString::from(".");
    prefix.push(target.file_name().unwrap_or_default());
    prefix.push(".");
    let mut tmp = tempfile::Builder::new()
        .prefix(&prefix)
        .suffix(".tmp")
        .tempfile_in(dir)?;
    if let Some(perms) = permissions {
        tmp.as_file().set_permissions(perms)?;
    }
    tmp.write_all(data)?;
    tmp.flush()?;
    tmp.as_file().sync_all()?;
    let tmp = tmp.into_temp_path();
    if windows {
        for delay_ms in [20, 40, 80, 160] {
            match replace(tmp.as_ref(), target) {
                Ok(()) => return Ok(()),
                Err(e) if matches!(e.raw_os_error(), Some(5 | 32 | 33)) => {
                    sleep(std::time::Duration::from_millis(delay_ms))
                }
                Err(e) => return Err(e),
            }
        }
    }
    replace(tmp.as_ref(), target)
}

pub fn atomic_write_text(path: impl AsRef<Path>, text: &str) -> io::Result<()> {
    atomic_write_bytes(path, text.as_bytes())
}

/// Write text using the supplied encoding.
pub fn atomic_write_text_encoded(
    path: impl AsRef<Path>,
    text: &str,
    encoding: &str,
) -> io::Result<()> {
    let key = encoding.trim().to_ascii_lowercase().replace('_', "-");
    let invalid = || {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("Cannot encode text with {encoding}"),
        )
    };
    let data: Vec<u8> = match key.as_str() {
        "utf-8" | "utf8" | "utf" => return atomic_write_text(path, text),
        "utf-8-sig" => [b"\xef\xbb\xbf" as &[u8], text.as_bytes()].concat(),
        "utf-16" | "utf-16-le" | "utf-16-be" | "utf16" | "utf-16le" | "utf-16be" => {
            let native = matches!(key.as_str(), "utf-16" | "utf16");
            let be = key.ends_with("be") || native && cfg!(target_endian = "big");
            native
                .then_some(0xfeff)
                .into_iter()
                .chain(text.encode_utf16())
                .flat_map(|u| if be { u.to_be_bytes() } else { u.to_le_bytes() })
                .collect()
        }
        "utf-32" | "utf-32-le" | "utf-32-be" | "utf32" | "utf-32le" | "utf-32be" => {
            let native = matches!(key.as_str(), "utf-32" | "utf32");
            let be = key.ends_with("be") || native && cfg!(target_endian = "big");
            native
                .then_some(0xfeff)
                .into_iter()
                .chain(text.chars().map(u32::from))
                .flat_map(|u| if be { u.to_be_bytes() } else { u.to_le_bytes() })
                .collect()
        }
        "us-ascii" | "ascii" => {
            if !text.is_ascii() {
                return Err(invalid());
            }
            return atomic_write_text(path, text);
        }
        "latin1" | "latin-1" | "iso-8859-1" | "iso8859-1" => text
            .chars()
            .map(|c| u8::try_from(u32::from(c)).map_err(|_| invalid()))
            .collect::<io::Result<_>>()?,
        _ => {
            let codec = encoding_rs::Encoding::for_label(key.as_bytes()).ok_or_else(invalid)?;
            let (encoded, _, errors) = codec.encode(text);
            if errors {
                return Err(invalid());
            }
            encoded.into_owned()
        }
    };
    atomic_write_bytes(path, &data)
}

pub fn atomic_write_json<T: Serialize + ?Sized>(
    path: impl AsRef<Path>,
    data: &T,
) -> io::Result<()> {
    atomic_write_json_indented(path, data, 2)
}

// Keep serde's streaming and indentation behavior, changing only the
// numeric representation. With arbitrary_precision, a Value sends even its
// floats as write_number_str; integer strings must never pass through f64.
pub(super) struct JsonNumbers<F>(pub F);

macro_rules! structural_methods {
    ($( $name:ident $(($first:ident))? ),* $(,)?) => {
        $(
            fn $name<W: ?Sized + Write>(&mut self, writer: &mut W $(, $first: bool)?) -> io::Result<()> {
                self.0.$name(writer $(, $first)?)
            }
        )*
    };
}

impl<F: Formatter> Formatter for JsonNumbers<F> {
    structural_methods!(
        begin_array,
        end_array,
        begin_array_value(first),
        end_array_value,
        begin_object,
        end_object,
        begin_object_key(first),
        end_object_key,
        begin_object_value,
        end_object_value,
    );

    fn write_f64<W: ?Sized + Write>(&mut self, writer: &mut W, value: f64) -> io::Result<()> {
        writer.write_all(float_text(value).as_bytes())
    }

    fn write_number_str<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        value: &str,
    ) -> io::Result<()> {
        if value.contains(['.', 'e', 'E']) {
            if let Some(float) = value.parse::<f64>().ok().filter(|n| n.is_finite()) {
                return self.write_f64(writer, float);
            }
        }
        self.0.write_number_str(writer, value)
    }
}

pub fn atomic_write_json_indented<T: Serialize + ?Sized>(
    path: impl AsRef<Path>,
    data: &T,
    indent: usize,
) -> io::Result<()> {
    atomic_write_bytes(path, &json_bytes(data, indent)?)
}

pub(super) fn json_bytes<T: Serialize + ?Sized>(data: &T, indent: usize) -> io::Result<Vec<u8>> {
    let mut buf = Vec::new();
    let spaces = vec![b' '; indent];
    let formatter = JsonNumbers(PrettyFormatter::with_indent(&spaces));
    data.serialize(&mut serde_json::Serializer::with_formatter(
        &mut buf, formatter,
    ))
    .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    Ok(buf)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saved_json_preserves_float_exponents_signed_zero_and_arbitrary_integers() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let p = d.path().join("summary.json");
        let data: serde_json::Value = serde_json::from_str(
            r#"{"cost":0.00001000,"values":[1e-6,1e16,-0.0,123456789012345678901234567890],"text":"1e-5"}"#,
        )?;
        atomic_write_json(&p, &data)?;
        assert_eq!(
            fs::read_to_string(&p)?,
            "{\n  \"cost\": 1e-05,\n  \"values\": [\n    1e-06,\n    1e+16,\n    -0.0,\n    123456789012345678901234567890\n  ],\n  \"text\": \"1e-5\"\n}"
        );
        atomic_write_json_indented(&p, &[1e-5_f64], 0)?;
        assert_eq!(fs::read_to_string(&p)?, "[\n1e-05\n]");
        Ok(())
    }
    #[test]
    fn unicode_json_modes_and_temp_cleanup() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let p = d.path().join("child/config.json");
        atomic_write_json(&p, &serde_json::json!({"xyz":"Я", "a": []}))?;
        assert_eq!(
            fs::read_to_string(&p)?,
            "{\n  \"xyz\": \"Я\",\n  \"a\": []\n}"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&p, fs::Permissions::from_mode(0o640))?;
            atomic_write_bytes(&p, b"new")?;
            assert_eq!(fs::metadata(&p)?.permissions().mode() & 0o777, 0o640);
        }
        atomic_write_text_encoded(&p, "élève", "latin-1")?;
        assert_eq!(fs::read(&p)?, b"\xe9l\xe8ve");
        assert!(atomic_write_text_encoded(&p, "Я", "ascii").is_err());
        assert_eq!(fs::read(&p)?, b"\xe9l\xe8ve");
        assert_eq!(fs::read_dir(parent(&p))?.count(), 1);
        Ok(())
    }

    #[test]
    fn locking_keeps_a_stable_file() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let p = d.path().join("lock");
        let g = lock_file(&p)?;
        assert!(p.is_file());
        #[cfg(unix)]
        assert!(fs2::FileExt::try_lock_exclusive(&File::open(&p)?).is_err());
        drop(g);
        drop(lock_file(&p)?);
        Ok(())
    }
}
