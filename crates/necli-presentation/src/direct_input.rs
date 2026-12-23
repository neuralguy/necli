use std::{
    io,
    path::{Path, PathBuf},
};

/// Find a regular file when the entire direct input names a path.
pub fn direct_file(text: &str, working_directory: &Path) -> io::Result<Option<PathBuf>> {
    let mut value = super::formatting::trim_whitespace(text);
    if value.len() >= 2
        && matches!(value.as_bytes()[0], b'\'' | b'"')
        && value.as_bytes()[value.len() - 1] == value.as_bytes()[0]
    {
        value = &value[1..value.len() - 1];
    }
    if value.is_empty() || value.contains('\0') {
        return Ok(None);
    }
    let path = working_directory.join(value);
    match std::fs::metadata(&path) {
        Ok(meta) if meta.is_file() => Ok(Some(path)),
        Ok(_) => Ok(None),
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
            ) || e.raw_os_error() == Some(libc::ENAMETOOLONG)
                || (cfg!(unix) && e.raw_os_error() == Some(libc::ELOOP)) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn accepts_whole_quoted_path_only() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("two words.txt");
        std::fs::write(&file, "").unwrap();
        assert_eq!(
            direct_file(" \u{1d} 'two words.txt' \u{1f}", dir.path()).unwrap(),
            Some(file)
        );
        assert_eq!(direct_file("two words.txt more", dir.path()).unwrap(), None);
        assert_eq!(direct_file("a\0b", dir.path()).unwrap(), None);
    }
}
